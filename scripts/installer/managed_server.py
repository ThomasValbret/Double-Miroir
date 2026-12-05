"""Private child entrypoint: DB diagnostics, first admin, managed HTTPS."""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from pathlib import Path


def database_check():
    import psycopg
    from double_miroir.adapters.persistence.postgres import Postgres, migration_status
    pg = Postgres(os.environ["DATABASE_URL"])
    try:
        status = migration_status(pg)
    finally:
        pg.close()
    with psycopg.connect(os.environ["DATABASE_URL"],connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*), count(*) FILTER(WHERE is_admin) FROM accounts")
            accounts,admins=cur.fetchone()
            cur.execute("SELECT api_key_sealed FROM provider_connections WHERE api_key_sealed <> ''")
            tokens = [row[0] for row in cur.fetchall()]
            encrypted = len(tokens)
            if tokens:
                from double_miroir.app.connections.service import SecretBox
                key = Path(os.environ["DM_DATA_ROOT"]) / "fernet.key"
                if key.is_symlink() or key.is_junction() or not key.is_file():
                    raise RuntimeError("Original encryption key required")
                box = SecretBox(key=key.read_bytes().strip())
                for token in tokens:
                    box.open(token)  # verify original key; never print plaintext
            cur.execute("SELECT EXISTS(SELECT 1 FROM pg_extension WHERE extname='vector')")
            vector=cur.fetchone()[0]
    return {**status,
            "account_count":accounts,"admin_count":admins,"encrypted_connections":encrypted,"vector":vector}


def serve(token):
    import uvicorn
    from double_miroir.adapters.http import create_app
    root=Path(os.environ["DM_MANAGER_ROOT"])
    control=root/"stop.json"
    os.environ["DM_ALLOW_PLAIN_PASSWORD"]="0"
    config=uvicorn.Config(create_app(),host=os.environ["DM_MANAGER_HOST"],
        port=int(os.environ["DM_MANAGER_PORT"]),ssl_certfile=str(root/"data/cert.pem"),
        ssl_keyfile=str(root/"data/key.pem"),access_log=False,timeout_graceful_shutdown=10)
    server=uvicorn.Server(config)
    ended=threading.Event()
    def monitor():
        while not ended.wait(0.2):
            try:
                if json.loads(control.read_text(encoding="utf-8")).get("token")==token:
                    server.should_exit=True
                    return
            except (OSError,ValueError,AttributeError):
                continue
    thread=threading.Thread(target=monitor,daemon=True)
    thread.start()
    try:
        server.run()
    finally:
        ended.set()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=["serve","db-ping","native-ping","db-check","migrate","seed","key-init"])
    parser.add_argument("--token",default="")
    args=parser.parse_args()
    global CURRENT_ACTION
    CURRENT_ACTION=args.action
    if not os.environ.get("DATABASE_URL"):
        raise RuntimeError("Durable DATABASE_URL required")
    if args.action=="serve":
        if not args.token:
            raise RuntimeError("Missing manager token")
        serve(args.token)
        return
    if args.action=="db-ping":
        import psycopg
        with psycopg.connect(os.environ["DATABASE_URL"],connect_timeout=5) as conn:
            conn.execute("SELECT 1")
        result={"ok":True}
    elif args.action=="native-ping":
        import psycopg
        with psycopg.connect(os.environ["DATABASE_URL"],connect_timeout=5) as conn:
            row=conn.execute("SELECT system_identifier::text, current_setting('port')::int, current_setting('listen_addresses') FROM pg_control_system()").fetchone()
        result={"system_id":row[0],"port":row[1],"listen":row[2]}
    elif args.action=="migrate":
        from double_miroir.adapters.persistence.postgres import apply_migrations
        result={"applied":apply_migrations()}
    elif args.action=="db-check":
        result=database_check()
    elif args.action=="key-init":
        from double_miroir.app.auth.crypto import ensure_fernet_key
        report=database_check()
        if report["encrypted_connections"] and not (Path(os.environ["DM_DATA_ROOT"])/"fernet.key").is_file():
            raise RuntimeError("Original encryption key required")
        ensure_fernet_key()
        result={"ok":True}
    elif args.action=="seed":
        # No password argument, log or persisted installer state. Never reuse
        # bootstrap during repair; never reset existing identities.
        value=json.load(sys.stdin)
        import psycopg
        with psycopg.connect(os.environ["DATABASE_URL"],autocommit=True) as conn:
            conn.execute("SELECT pg_advisory_lock(473672839192714)")
            if database_check()["account_count"]:
                raise RuntimeError("Refusing to overwrite an existing account")
            from double_miroir.app.compose import compose_service
            svc=compose_service()
            svc.auth.seed_admin(email=value["email"],password=value["password"])
        result={"ok":True}
    print(json.dumps(result))


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        # Never print a DB URL, password, provider key or traceback from these
        # privileged local setup actions. The manager reports the failed step.
        info={"stage":globals().get("CURRENT_ACTION","bootstrap"),"error_type":type(exc).__name__}
        sqlstate=getattr(exc,"sqlstate",None)
        if sqlstate:info["sqlstate"]=sqlstate
        message=str(exc).lower()
        for code,needles in {
            "DB_AUTH":("password authentication failed","no password supplied"),
            "DB_REFUSED":("connection refused",),
            "DB_TIMEOUT":("timeout expired","connection timed out"),
            "DB_DNS":("could not translate host name",),
            "DB_TLS":("certificate verify failed","ssl error","root certificate file"),
            "DB_MISSING":("database","does not exist"),
            "DB_PERMISSION":("permission denied",),
        }.items():
            matches=all(n in message for n in needles) if code=="DB_MISSING" else any(n in message for n in needles)
            if matches:
                info["code"]=code;break
        print("DM_DIAGNOSTIC "+json.dumps(info),file=sys.stderr)
        raise SystemExit(1)
