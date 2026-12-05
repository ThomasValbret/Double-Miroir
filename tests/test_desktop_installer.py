"""Manager safety invariants; packaging and real database journey in separate CI."""
import subprocess
import sys
import os
import zipfile
from pathlib import Path
from uuid import uuid4

import pytest

pytest.importorskip("psutil")
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"/"installer"))
from manager_core import Manager, InstallError, address, browser_url, safe_extract, atomic_json, clean_env


def make(tmp_path,mode="external"):
    m=Manager(tmp_path/"install")
    with m.lock(create=True):
        m.initialize("127.0.0.1",8443,mode,"postgresql://test:fixture@localhost/test")
    return m


def test_endpoint_validation_and_opt_in(tmp_path):
    assert address("localhost","8443")==("127.0.0.1",8443)
    assert browser_url("::",8443)=="https://[::1]:8443"
    for host,port in (("x;rm",8443),("127.0.0.1",0),("127.0.0.1","80;echo")):
        with pytest.raises(InstallError):
            address(host,port)
    m=make(tmp_path)
    with pytest.raises(InstallError):
        m.configure("0.0.0.0",8443)
    assert m.state["host"]=="127.0.0.1"
    m.configure("127.0.0.1",12345)
    assert m.certificate_ok() and m.state["port"]==12345


def test_no_adoption_or_symlink_deletion(tmp_path):
    foreign=tmp_path/"foreign";foreign.mkdir();(foreign/"personal.txt").write_text("KEEP")
    m=Manager(foreign)
    with pytest.raises(InstallError,match="non vide"):
        with m.lock(create=True):
            m.initialize("127.0.0.1",8443)
    assert (foreign/"personal.txt").read_text()=="KEEP"
    m=make(tmp_path)
    target=tmp_path/"unrelated";target.mkdir();(target/"keep.txt").write_text("KEEP")
    try:
        m.path("venv").symlink_to(target,target_is_directory=True)
    except OSError:
        pytest.skip("symlink privilege unavailable")
    with pytest.raises(InstallError):
        m.remove_dir("venv")
    assert (target/"keep.txt").read_text()=="KEEP"


@pytest.mark.parametrize("name",["../escape","/absolute","C:/device","src/CON.txt","src/file:stream"])
def test_zip_traversal_refused(tmp_path,name):
    z=tmp_path/"bad.zip"
    with zipfile.ZipFile(z,"w") as archive:archive.writestr(name,"no")
    with pytest.raises(InstallError):
        safe_extract(z,tmp_path/"extracted")
    assert not (tmp_path/"escape").exists()


def test_stale_pid_never_kills_other_process(tmp_path):
    import psutil
    m=make(tmp_path)
    proc=subprocess.Popen([sys.executable,"-c","import time;time.sleep(30)"])
    try:
        atomic_json(m.path("server.json"),{"instance":m.state["id"],"pid":proc.pid,
            "created":psutil.Process(proc.pid).create_time(),"token":uuid4().hex})
        m.stop(force=True)
        assert proc.poll() is None
        assert not m.path("server.json").exists()
    finally:
        proc.kill();proc.wait()


def test_non_destructive_and_purge_external(tmp_path):
    m=make(tmp_path)
    for name in ("project","venv","python","uv-cache","data","logs"):
        m.path(name).mkdir()
        (m.path(name)/"fixture").write_text(name)
    (m.root/"foreign.txt").write_text("KEEP")
    with m.lock():m.uninstall()
    assert m.exists and (m.path("data")/"fixture").is_file()
    assert not m.path("project").exists() and not m.path("python").exists()
    with m.lock():m.uninstall(purge=True)
    assert not m.exists and not m.path("data").exists()
    assert (m.root/"foreign.txt").read_text()=="KEEP"


def test_external_db_no_accidental_plaintext_remote(tmp_path):
    m=Manager(tmp_path/"install")
    with m.lock(create=True):
        with pytest.raises(InstallError):
            m.initialize("127.0.0.1",8443,"external","postgresql://test:fixture@remote.example/db")
        assert not m.exists


def test_inherited_credentials_not_passed(monkeypatch):
    for k in ("DATABASE_URL","OPENAI_API_KEY","DM_FERNET_KEY","PYTHONPATH","UV_INDEX_URL","DOCKER_HOST"):
        monkeypatch.setenv(k,"PRIVATE")
    env=clean_env()
    assert not any(env.get(k)=="PRIVATE" for k in ("DATABASE_URL","OPENAI_API_KEY","DM_FERNET_KEY","PYTHONPATH","UV_INDEX_URL","DOCKER_HOST"))


def test_docker_volume_owned_and_missing_volume_not_recreated(tmp_path,monkeypatch):
    m=make(tmp_path,"docker")
    state=m.state;state["db_volume_expected"]=True;m.save(state)
    monkeypatch.setattr(m,"docker_ready",lambda:True)
    monkeypatch.setattr(m,"volume_exists",lambda:False)
    monkeypatch.setattr(m,"container_info",lambda:None)
    monkeypatch.setattr(m,"docker",lambda *a,**k:pytest.fail("Docker mutation after lost volume"))
    with pytest.raises(InstallError,match="introuvable"):
        m.database(start=True)


def test_docker_unavailable_cleanup_keeps_marker_and_data(tmp_path,monkeypatch):
    m=make(tmp_path,"docker")
    m.path("venv").mkdir();m.path("data").mkdir()
    monkeypatch.setattr(m,"docker_ready",lambda:m.fail("Docker absent"))
    with pytest.raises(InstallError,match="non confirmé"):
        m.uninstall(purge=True)
    assert m.exists and m.path("data").exists() and not m.path("venv").exists()


def test_windows_native_import_and_explicit_refusal(tmp_path):
    from double_miroir.adapters.http import create_app
    from double_miroir.app.conversation.service import ConversationService
    from double_miroir.app.exec.workspace import RunWorkspace, WorkspaceExecError
    from double_miroir.sandboxd.executor import SandboxExecutor, SandboxExecutionError
    from double_miroir.sandboxd.isolation import generated_code_execution_status
    assert create_app(ConversationService()) is not None
    w=RunWorkspace(root=tmp_path,profile_id=uuid4())
    w.write("a/b.txt","OK")
    assert w.read("a/b.txt")["text"]=="OK"
    for raw in ("C:/outside","a:stream","CON.txt","../outside","a\\..\\outside"):
        with pytest.raises(WorkspaceExecError):w.write(raw,"NO")
    if os.name=="nt":
        assert generated_code_execution_status()["status"]=="unavailable"
        with pytest.raises(SandboxExecutionError):
            SandboxExecutor().execute_python("print(1)")
