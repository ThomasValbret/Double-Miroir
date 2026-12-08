"""Real, non-billable product journey on the installed native runtime."""
import argparse
import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path
from uuid import uuid4

from manager_core import Manager, InstallError, browser_url, grant_windows_current_user
from prepare_bundle import prepare


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        return sock.getsockname()[1]


def api(m,path,body=None,token=None):
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=str(m.cert))))
    headers={"Content-Type":"application/json"}
    if token:headers["Authorization"]="Bearer "+token
    req=urllib.request.Request(browser_url(m.state["host"],m.state["port"])+path,
        data=json.dumps(body).encode() if body is not None else None,headers=headers)
    with opener.open(req,timeout=60) as r:
        return json.loads(r.read())


def login(m,email,password):
    from cryptography.hazmat.primitives import hashes,serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    import base64
    pub=serialization.load_pem_public_key(api(m,"/auth/pubkey")["public_key_pem"].encode())
    encrypted=pub.encrypt(password.encode(),padding.OAEP(
        mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None))
    return api(m,"/auth/login",{"email":email,"password_cipher":base64.urlsafe_b64encode(encrypted).decode()})["token"]


def assert_thread(m,email,password,cid):
    token=login(m,email,password)
    messages=api(m,f"/conversations/{cid}/messages",token=token)["messages"]
    assert sum(x["role"]=="user" for x in messages)==1,messages
    assert sum(x["role"]=="assistant" for x in messages)==1,messages
    assert any("Installation réelle" in x["content"] for x in messages if x["role"]=="user")
    return token


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--mode",choices=["docker","native","external"],default="docker")
    parser.add_argument("--dsn",default="")
    args=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="dm-accept-") as work:
        root=Path(work)
        if args.mode=="native" and os.name=="nt":
            # TemporaryDirectory uses a private DACL on recent CPython.
            # The test owns this parent; production never modifies ancestors.
            def command(argv, timeout):
                result=subprocess.run([str(x) for x in argv], check=True,
                                      capture_output=True, text=True, timeout=timeout)
                return result.stdout
            grant_windows_current_user(root, command)
        bundle=prepare(root/"payload")
        uv=bundle/("uv.exe" if os.name=="nt" else "uv")
        pixi=bundle/("pixi.exe" if os.name=="nt" else "pixi")
        if args.mode=="native" and os.name=="nt":
            # Keep the Unicode-path regression as an explicit refusal witness,
            # before any runtime or database provisioning. The positive
            # lifecycle still exercises a directory containing spaces.
            invalid=Manager(root/"installation espace ü",bundle=bundle/"project.zip",uv=uv,pixi=pixi)
            with invalid.lock(create=True):
                invalid.initialize("127.0.0.1",free_port(),"native")
                try:
                    invalid.install()
                except InstallError as exc:
                    assert "ASCII" in str(exc),str(exc)
                else:
                    raise AssertionError("Unsupported Windows PostgreSQL path was accepted")
                assert not invalid.state.get("native_cluster_expected")
                assert not invalid.path("pg-data").exists()
                assert not invalid.path("pg-runtime").exists()
                assert not invalid.path("venv").exists()
            print("PASS Windows native Unicode path rejected before provisioning")
        home=root/("installation espace ASCII" if args.mode=="native" and os.name=="nt" else "installation espace ü")
        m=Manager(home,bundle=bundle/"project.zip",uv=uv,pixi=pixi,log=lambda s:print(s,flush=True))
        email=f"fixture-{uuid4().hex}@localhost"
        password="Install-fixture-"+uuid4().hex
        with m.lock(create=True):
            m.initialize("127.0.0.1",free_port(),args.mode,args.dsn)
        try:
            with m.lock():
                m.install(email=email,password=password)
                m.start()
            assert m.health()["auth"]["durable"]
            token=login(m,email,password)
            cid=api(m,"/conversations",{"title":"Installation"},token=token)["id"]
            run=api(m,f"/conversations/{cid}/messages",
                    {"content":"Installation réelle","provider":"mock-alpha","max_output_tokens":256,
                     "idempotency_key":"installer-"+uuid4().hex},token=token)["run"]["id"]
            deadline=time.monotonic()+60
            while time.monotonic()<deadline:
                state=api(m,f"/runs/{run}",token=token)
                if state["state"]=="COMPLETE" and state.get("assistant_message_id"):
                    break
                if state["state"] in {"FAILED","CANCELLED","REFUSED","OUTPUT_LIMITED","BUDGET_EXCEEDED"}:
                    raise AssertionError(state["state"])
                time.sleep(0.3)
            else:
                raise AssertionError("Native chat did not complete")
            assert_thread(m,email,password,cid)
            key=(m.path("data")/"fernet.key").read_bytes()
            m2=Manager(home,bundle=bundle/"project.zip",uv=uv,pixi=pixi,log=m.log)
            assert m2.process() and m2.process().pid==m.process().pid
            doctor=m2.doctor()
            assert not [r for r in doctor if r[1]=="ERREUR"],doctor
            with m2.lock():
                m2.stop()
                assert not m2.process()
                m2.configure("127.0.0.1",free_port())
                m2.start()
            assert_thread(m2,email,password,cid)
            with m2.lock():
                m2.stop(force=True)
                assert not m2.process()
                m2.path("project").joinpath("src/double_miroir/cli.py").write_text("BROKEN",encoding="utf-8")
            assert any(r[0]=="Archive / intégrité source" and r[1]=="ERREUR" for r in m2.doctor())
            with m2.lock():
                m2.install(rebuild=True)
                m2.start()
            assert_thread(m2,email,password,cid)
            assert (m2.path("data")/"fernet.key").read_bytes()==key
            # Second candidate adds a real migration without editing the checkout.
            candidate = root / "upgrade.zip"
            with zipfile.ZipFile(bundle / "project.zip") as original, zipfile.ZipFile(candidate, "w") as new:
                for item in original.infolist():
                    new.writestr(item, original.read(item))
                count = sum(i.filename.startswith("db/migrations/") and i.filename.endswith(".sql")
                            for i in original.infolist())
                new.writestr(f"db/migrations/{count+1:03d}_upgrade_witness.sql",
                             "CREATE TABLE dm_upgrade_witness (value text NOT NULL); "
                             "INSERT INTO dm_upgrade_witness VALUES ('preserved');")
            m2 = Manager(home, bundle=candidate, uv=uv, pixi=pixi, log=m.log)
            with m2.lock():
                m2.stop()
                backup = m2.upgrade()
                m2.start()
            assert_thread(m2,email,password,cid)
            assert (m2.path("data")/"fernet.key").read_bytes()==key
            assert (m2.path(backup)/"data"/"fernet.key").read_bytes()==key
            assert (m2.path(backup)/"database.dump").is_file()
            report = m2.helper("db-check", m2.database())
            assert not report["missing"] and not report["drift"] and not report["unknown"]
            assert not m2.state.get("upgrade")
            with m2.lock():
                m2.uninstall()
            assert not m2.python.exists() and not m2.path("project").exists()
            assert not m2.path("python").exists() and not m2.path("uv-cache").exists()
            assert not m2.state["installed"]
            assert (m2.path("data")/"fernet.key").read_bytes()==key
            if args.mode=="docker":
                assert m2.volume_exists() and m2.container_info() is None
            if args.mode=="native":
                assert (m2.path("pg-data")/"PG_VERSION").is_file()
                assert not m2.path("pg-runtime").exists() and not m2.path("pg-cache").exists()
                assert not (m2.path("pg-data")/"postmaster.pid").exists()
                system_id=m2.state["native_system_id"]
            with m2.lock():
                m2.install()
                m2.start()
            assert_thread(m2,email,password,cid)
            assert (m2.path("data")/"fernet.key").read_bytes()==key
            if args.mode=="native":
                assert m2.state["native_system_id"]==system_id
            with m2.lock():
                m2.uninstall(purge=True)
            if args.mode=="native":
                assert not m2.path("pg-data").exists() and not m2.path("pg-runtime").exists()
            assert not m2.exists and not m2.path("data").exists()
            assert (m2.path(backup)/"database.dump").is_file()  # backups retained even after purge
            print("PASS install / TLS / native mock chat / doctor / reopen / stop / rebind / kill / repair / backed-up upgrade / uninstall / reinstall / purge")
        finally:
            if m.exists:
                try:
                    with m.lock():
                        m.stop(force=True)
                        m.uninstall(purge=True)
                except Exception as exc:
                    print("Cleanup incomplete:",type(exc).__name__,file=sys.stderr)


if __name__=="__main__":
    main()
