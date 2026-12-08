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



def test_backend_switch_before_persistence_only(tmp_path):
    m=make(tmp_path,"docker")
    original=m.state["id"]
    assert m.can_switch_backend()
    m.select_database("native")
    assert m.state["id"]==original and m.state["db_mode"]=="native"
    assert m.state["db_secret"]
    s=m.state;s["native_cluster_expected"]=True;m.save(s)
    assert not m.can_switch_backend()
    with pytest.raises(InstallError,match="changement interdit"):
        m.select_database("external","postgresql://test:fixture@localhost/test")
    assert m.state["db_mode"]=="native"


def test_external_backend_locked_and_ambiguous_dsn_rejected(tmp_path):
    m=Manager(tmp_path/"install")
    with m.lock(create=True):
        for dsn in ("postgresql://u:p@remote/db?sslmode=verify-full&sslmode=disable",
                    "postgresql://u:p@localhost/db?host=remote",
                    "postgresql://u:p@remote/db?sslmode=prefer"):
            with pytest.raises(InstallError):
                m.initialize("127.0.0.1",8443,"external",dsn)
        m.initialize("127.0.0.1",8443,"external","postgresql://u:p@localhost/db")
    s=m.state;s["db_backend_locked"]=True;m.save(s)
    with pytest.raises(InstallError,match="changement interdit"):
        m.select_database("external","postgresql://u:p@localhost/another")
    assert m.state["external_dsn"].endswith("/db")


def test_docker_no_install_without_consent(tmp_path,monkeypatch):
    from prerequisites import ensure_docker
    import prerequisites
    m=make(tmp_path,"docker")
    monkeypatch.setattr(m,"docker_ready",lambda:m.fail("Docker absent"))
    monkeypatch.setattr(prerequisites,"docker_executable",
                        lambda:pytest.fail("Unexpected install detection"))
    with pytest.raises(InstallError,match="Docker absent"):
        ensure_docker(m,allow_install=False)


def test_docker_remote_context_not_modified(tmp_path,monkeypatch):
    import prerequisites
    m=make(tmp_path,"docker")
    monkeypatch.setattr(m,"docker_ready",lambda:m.fail("remote"))
    monkeypatch.setattr(prerequisites,"docker_executable",lambda:"docker")
    def docker(*args,**kwargs):
        assert args[0]=="context"
        return '"tcp://remote.example:2376"'
    monkeypatch.setattr(m,"docker",docker)
    with pytest.raises(InstallError,match="distant"):
        prerequisites.ensure_docker(m,allow_install=True)


def test_linux_docker_package_plan_uses_no_shell(tmp_path,monkeypatch):
    import prerequisites
    monkeypatch.setattr(prerequisites.Path,"is_file",lambda self:self.as_posix()=="/usr/bin/apt-get")
    plan=prerequisites.linux_docker_plan()
    assert plan==[["/usr/bin/apt-get","update"],
                  ["/usr/bin/apt-get","install","-y","--no-remove","docker.io"]]


def test_docker_image_failure_does_not_claim_volume(tmp_path,monkeypatch):
    m=make(tmp_path,"docker")
    monkeypatch.setattr(m,"docker_ready",lambda:True)
    monkeypatch.setattr(m,"volume_exists",lambda:False)
    monkeypatch.setattr(m,"container_info",lambda:None)
    calls=[]
    def docker(*args,**kwargs):
        calls.append(args[0])
        m.fail("image unavailable")
    monkeypatch.setattr(m,"docker",docker)
    with pytest.raises(InstallError,match="image unavailable"):
        m.database(start=True)
    assert calls==["image","pull"]
    assert m.can_switch_backend()


def test_native_fallback_only_authorized_pre_volume(tmp_path,monkeypatch):
    import prerequisites
    m=make(tmp_path,"docker")
    monkeypatch.setattr(m,"provision",lambda **kw:None)
    monkeypatch.setattr(prerequisites,"ensure_docker",lambda *a,**kw:m.fail("Docker absent"))
    seen=[]
    def database(*,start):
        seen.append(m.state["db_mode"])
        return "postgresql://dummy@localhost/test"
    monkeypatch.setattr(m,"database",database)
    monkeypatch.setattr(m,"wait_database",lambda dsn:m.fail("stop at boundary"))
    with pytest.raises(InstallError,match="Docker absent"):
        m.install(allow_native_fallback=False)
    assert m.state["db_mode"]=="docker" and not seen
    with pytest.raises(InstallError,match="stop at boundary"):
        m.install(allow_native_fallback=True)
    assert m.state["db_mode"]=="native" and seen==["native"]


def test_no_fallback_after_volume_intent(tmp_path,monkeypatch):
    import prerequisites
    m=make(tmp_path,"docker")
    s=m.state;s["db_volume_expected"]=True;m.save(s)
    monkeypatch.setattr(m,"provision",lambda **kw:None)
    monkeypatch.setattr(prerequisites,"ensure_docker",lambda *a,**kw:m.fail("Docker absent"))
    with pytest.raises(InstallError,match="Docker absent"):
        m.install(allow_native_fallback=True)
    assert m.state["db_mode"]=="docker"


def test_native_cluster_identity_and_no_reinitialization(tmp_path,monkeypatch):
    from native_db import NativeDatabase
    m=make(tmp_path,"native")
    n=NativeDatabase(m)
    s=m.state;s["native_cluster_expected"]=True;m.save(s)
    monkeypatch.setattr(n,"runtime_ok",lambda:pytest.fail("runtime should not run"))
    with pytest.raises(InstallError,match="incomplète"):
        n.initialize()
    s=m.state;s.update(native_system_id="123",native_port=54500);m.save(s)
    monkeypatch.setattr(n,"system_id",lambda:"456")
    with pytest.raises(InstallError,match="Identité"):
        n.verify()


def test_native_uninstall_preserves_cluster_and_removes_private_deps(tmp_path):
    m=make(tmp_path,"native")
    for name in ("pg-runtime","pg-cache","pg-home","pg-data","data","venv"):
        m.path(name).mkdir()
        (m.path(name)/"sentinel").write_text("KEEP")
    s=m.state;s.update(native_cluster_expected=True,native_system_id="123",native_port=54500);m.save(s)
    m.uninstall()
    assert (m.path("pg-data")/"sentinel").read_text()=="KEEP"
    assert not m.path("pg-runtime").exists() and not m.path("pg-cache").exists()
    assert not m.can_switch_backend()
    m.uninstall(purge=True)
    assert not m.exists and not m.path("pg-data").exists()


def test_native_sql_identity_mismatch_fails_before_migrations(tmp_path,monkeypatch):
    m=make(tmp_path,"native")
    s=m.state;s.update(native_system_id="111",native_port=54500);m.save(s)
    monkeypatch.setattr(m,"helper",lambda *a,**kw:{"system_id":"222","port":54500,"listen":"127.0.0.1"})
    with pytest.raises(InstallError,match="ne correspond pas"):
        m.wait_database("postgresql://localhost/test")



def test_diagnostic_receipts_never_store_command_secrets(tmp_path):
    m=make(tmp_path)
    private="SENSITIVE_FIXTURE_27"
    with pytest.raises(InstallError):
        with m.operation("fixture"),m.stage("db.test"):
            m.command([sys.executable,"-c",
              "import sys;sys.stderr.write('DM_DIAGNOSTIC {\"stage\":\"db-ping\",\"error_type\":\"OperationalError\",\"code\":\"DB_AUTH\",\"sqlstate\":\"28P01\"}\\n'+sys.argv[1]);sys.exit(9)",
              private],sensitive=True)
    records=m.diagnostic_tail()
    failed=next(r for r in records if r["status"]=="command_failed")
    assert failed["returncode"]==9 and failed["helper"]["sqlstate"]=="28P01"
    assert failed["stage"]=="db.test" and failed["operation"]
    assert private not in (m.path("logs")/"diagnostics.jsonl").read_text()


def test_windows_private_acl_grants_only_current_sid(tmp_path, monkeypatch):
    import manager_core
    monkeypatch.setattr(manager_core, "WINDOWS", True)
    calls=[]
    def command(args, **kwargs):
        calls.append([str(x) for x in args])
        return '"HOST\\user","S-1-5-21-123-456-789-1001"' if len(calls)==1 else ""
    manager_core.grant_windows_current_user(tmp_path, command)
    assert Path(calls[0][0]).name=="whoami.exe"
    assert Path(calls[1][0]).name=="icacls.exe"
    assert calls[1][1:]==[str(tmp_path),"/grant","*S-1-5-21-123-456-789-1001:(OI)(CI)F","/Q"]
    calls.clear()
    with pytest.raises(InstallError, match="SID"):
        manager_core.grant_windows_current_user(tmp_path, lambda *a, **k:"unknown")
    with pytest.raises(InstallError, match="absent"):
        manager_core.grant_windows_current_user(tmp_path/"missing", command)
    assert not calls


def test_windows_native_non_ascii_root_refused_before_provision(tmp_path, monkeypatch):
    import native_db
    monkeypatch.setattr(native_db, "WINDOWS", True)
    m=Manager(tmp_path/"install ü")
    with m.lock(create=True):
        m.initialize("127.0.0.1",8443,"native")
        monkeypatch.setattr(m,"provision",lambda **kw:pytest.fail("runtime provisioned"))
        with pytest.raises(InstallError,match="ASCII"):
            m.install()
        assert not m.state.get("native_cluster_expected")
        assert not m.path("pg-data").exists()
        assert not m.path("pg-runtime").exists()
    monkeypatch.setattr(native_db,"WINDOWS",False)
    native_db.validate_native_root(m.root)


def test_daemon_launcher_does_not_wait_for_inherited_output_eof(tmp_path):
    """The child keeps inherited stdout/stderr open until the caller returns."""
    m=make(tmp_path)
    release=tmp_path/"release"
    ready=tmp_path/"ready"
    child=("import pathlib,sys,time; "
           "ready=pathlib.Path(sys.argv[1]); release=pathlib.Path(sys.argv[2]); "
           "ready.touch(); "
           "deadline=time.monotonic()+15; "
           "exec('while not release.exists() and time.monotonic()<deadline:\\n time.sleep(.05)')")
    launcher=("import subprocess,sys; "
              "subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2],sys.argv[3]],"
              "stdin=subprocess.DEVNULL); print('launcher exited',flush=True)")
    try:
        assert m.command([sys.executable,"-c",launcher,child,ready,release],
                         timeout=5,spawns_daemon=True)=="launcher exited"
    finally:
        release.touch()


def test_daemon_launcher_timeout_is_reported(tmp_path):
    m=make(tmp_path)
    with pytest.raises(InstallError,match="TimeoutExpired"):
        m.command([sys.executable,"-c","import time; time.sleep(20)"],
                  timeout=1,spawns_daemon=True)
    failed=[r for r in m.diagnostic_tail() if r["status"]=="command_failed"]
    # Outside an operation the journal may be disabled; exception is mandatory.
    if failed:
        assert failed[-1]["error_type"]=="TimeoutExpired"


def test_pg_ctl_start_uses_daemon_launcher_only(tmp_path,monkeypatch):
    from native_db import NativeDatabase
    m=make(tmp_path,"native")
    n=NativeDatabase(m)
    monkeypatch.setattr(n,"exe",lambda name:name)
    calls=[]
    monkeypatch.setattr(m,"command",lambda args,**kw:calls.append((args,kw)) or "")
    n.run("pg_ctl","start","-D",n.cluster,timeout=80)
    n.run("pg_ctl","stop","-D",n.cluster)
    n.run("pg_ctl","--version")
    assert calls[0][1]["spawns_daemon"] is True
    assert calls[0][1]["timeout"]==80
    assert all("spawns_daemon" not in kw for _,kw in calls[1:])


def test_native_private_dsn_and_tool_environment_disable_gss(tmp_path,monkeypatch):
    from native_db import NativeDatabase
    from urllib.parse import urlsplit, parse_qs
    from upgrade import libpq_env
    monkeypatch.setenv("PGGSSENCMODE","require")
    m=make(tmp_path,"native")
    n=NativeDatabase(m)
    s=m.state;s.update(native_system_id="123",native_port=54500);m.save(s)
    monkeypatch.setattr(n,"verify",lambda:m.state)
    monkeypatch.setattr(n,"process",lambda:object())
    dsn=n.dsn()
    assert urlsplit(dsn).hostname=="127.0.0.1"
    assert parse_qs(urlsplit(dsn).query)=={"gssencmode":["disable"]}
    assert n.env()["PGGSSENCMODE"]=="disable"
    assert libpq_env(dsn,n.env())["PGGSSENCMODE"]=="disable"
    assert m.server_env(dsn)["DATABASE_URL"]==dsn
    assert "PGGSSENCMODE" not in m.env()


def test_windows_private_runtime_removal_retries_and_fails_closed(tmp_path,monkeypatch):
    import manager_core
    m=make(tmp_path,"native")
    target=m.path("pg-runtime");target.mkdir()
    original=manager_core.shutil.rmtree
    calls=[]
    def transient(path):
        calls.append(path)
        if len(calls)==1:
            raise PermissionError("locked fixture")
        original(path)
    monkeypatch.setattr(manager_core,"WINDOWS",True)
    monkeypatch.setattr(manager_core.time,"sleep",lambda _:None)
    monkeypatch.setattr(manager_core.shutil,"rmtree",transient)
    m.remove_dir("pg-runtime")
    assert calls==[target,target] and not target.exists()
    target.mkdir();calls.clear()
    def locked(path):
        calls.append(path)
        raise PermissionError("locked fixture")
    monkeypatch.setattr(manager_core.shutil,"rmtree",locked)
    with pytest.raises(InstallError,match="verrouillé"):
        m.remove_dir("pg-runtime")
    assert len(calls)==8 and target.exists() and m.exists
