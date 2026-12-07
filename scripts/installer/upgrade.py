"""Explicit, fail-closed in-place upgrade of an existing managed installation.

The backup is local and sensitive. No automatic restore or database switch.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import zipfile
from urllib.parse import urlsplit, parse_qsl, unquote
from pathlib import Path
from uuid import uuid4

from manager_core import InstallError, STATE, WINDOWS, atomic_json, file_hash, linked, read_json


def files_under(root):
    """Enumerate regular files only; never follow links or junctions."""
    if linked(root) or not root.is_dir():
        raise InstallError("Dossier de sauvegarde non sûr.")
    for base, dirs, files in os.walk(root, followlinks=False):
        for name in sorted(dirs + files):
            path = Path(base) / name
            if linked(path) or not (path.is_dir() or stat.S_ISREG(path.stat().st_mode)):
                raise InstallError("Lien ou objet non régulier dans les données : sauvegarde refusée.")
            if path.is_file():
                yield path


def protect(path):
    if not WINDOWS:
        path.chmod(0o600)
    with path.open("rb+") as stream:
        os.fsync(stream.fileno())


def snapshot_files(root):
    return {p.relative_to(root).as_posix(): file_hash(p)
            for p in files_under(root) if p != root / "manifest.json"}


def validate_backup(root, expected_hash):
    manifest = root / "manifest.json"
    if linked(manifest) or not manifest.is_file() or file_hash(manifest) != expected_hash:
        raise InstallError("Reçu de sauvegarde absent ou modifié.")
    record = read_json(manifest)
    if record.get("version") != 1 or snapshot_files(root) != record.get("files"):
        raise InstallError("Sauvegarde incomplète ou modifiée : aucune migration.")
    with (root / "database.dump").open("rb") as stream:
        if stream.read(5) != b"PGDMP":
            raise InstallError("Archive PostgreSQL invalide.")
    return record


def check_history(m, bundle):
    """Refuse removed or edited historical SQL before replacing the runtime."""
    old = m.path("project") / "db" / "migrations"
    paths = sorted(old.glob("*.sql"))
    if not paths or any(linked(p) or not p.is_file() for p in paths):
        raise InstallError("Ancien catalogue SQL indisponible : réparer avec l'ancien paquet.")
    with zipfile.ZipFile(bundle) as archive:
        for path in paths:
            name = "db/migrations/" + path.name
            try:
                new = archive.read(name).decode("utf-8").replace("\r\n", "\n")
            except (KeyError, UnicodeError) as exc:
                raise InstallError("Le paquet retire une migration historique.") from exc
            if path.read_text(encoding="utf-8") != new:
                raise InstallError("Migration historique modifiée : " + path.name)


def libpq_env(dsn, base):
    """Expand the accepted URI into libpq settings, without putting secrets in argv."""
    parsed = urlsplit(dsn)
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname:
        raise InstallError("URI PostgreSQL invalide pour la sauvegarde.")
    env = dict(base)
    env.update(PGHOST=unquote(parsed.hostname), PGDATABASE=unquote(parsed.path[1:]),
               PGPORT=str(parsed.port or 5432), PGCONNECT_TIMEOUT="10")
    if parsed.username is not None:
        env["PGUSER"] = unquote(parsed.username)
    if parsed.password is not None:
        env["PGPASSWORD"] = unquote(parsed.password)
    allowed = {"sslmode": "PGSSLMODE", "sslrootcert": "PGSSLROOTCERT",
               "connect_timeout": "PGCONNECT_TIMEOUT", "application_name": "PGAPPNAME",
               "gssencmode": "PGGSSENCMODE"}
    for key, value in parse_qsl(parsed.query, strict_parsing=True):
        if key not in allowed or (key=="gssencmode" and
                                  (value!="disable" or parsed.hostname!="127.0.0.1")):
            raise InstallError("Paramètre PostgreSQL non autorisé pour la sauvegarde.")
        env[allowed[key]] = value
    return env


def dump_database(m, dsn, target):
    """pg_dump custom format and pg_restore TOC check, credentials only in env."""
    mode = m.state["db_mode"]
    if mode == "docker":
        name, _ = m.db_names()
        remote = "/tmp/dm-backup-" + uuid4().hex + ".dump"
        try:
            m.docker("exec", name, "pg_dump", "--no-password", "-U", "double_miroir",
                     "-d", "double_miroir", "-Fc", "-f", remote, timeout=1800, sensitive=True)
            m.docker("exec", name, "pg_restore", "--list", remote, timeout=120, sensitive=True)
            m.docker("cp", name + ":" + remote, target, timeout=1800, sensitive=True)
        finally:
            m.docker("exec", name, "rm", "-f", remote, sensitive=True)
    else:
        if mode == "native":
            from native_db import NativeDatabase
            native = NativeDatabase(m)
            dump, restore = native.exe("pg_dump"), native.exe("pg_restore")
            env = native.env()
        else:
            dump, restore = shutil.which("pg_dump"), shutil.which("pg_restore")
            if not dump or not restore:
                raise InstallError("Base externe : installer pg_dump et pg_restore compatibles dans PATH.")
            env = m.env()
        m.command([dump, "--no-password", "-Fc", "-f", target], env=libpq_env(dsn, env), timeout=1800, sensitive=True)
        m.command([restore, "--list", target], env=env, timeout=120, sensitive=True)
    if linked(target) or not target.is_file():
        raise InstallError("Sauvegarde PostgreSQL absente.")
    protect(target)
    with target.open("rb") as stream:
        if stream.read(5) != b"PGDMP":
            raise InstallError("Archive PostgreSQL invalide.")


def database_identity(m, dsn):
    """Fingerprint the logical database and verify the original key in the old/new runtime."""
    # Do not depend on a new managed_server action being present in old releases.
    script = """
import hashlib, json, os
from pathlib import Path
import psycopg
from cryptography.fernet import Fernet
with psycopg.connect(os.environ['DATABASE_URL'], connect_timeout=10) as conn:
    database = conn.execute("SELECT current_database(), oid::text FROM pg_database WHERE datname=current_database()").fetchone()
    accounts = conn.execute("SELECT id::text, is_admin FROM accounts ORDER BY id").fetchall()
    tokens = conn.execute("SELECT api_key_sealed FROM provider_connections WHERE api_key_sealed <> ''").fetchall()
    if tokens:
        key = Path(os.environ['DM_DATA_ROOT']) / 'fernet.key'
        if key.is_symlink() or key.is_junction() or not key.is_file():
            raise RuntimeError('Original key required')
        box = Fernet(key.read_bytes().strip())
        for (token,) in tokens:
            box.decrypt(token.encode('ascii'))
print(hashlib.sha256(json.dumps([database, accounts], separators=(',', ':')).encode()).hexdigest())
"""
    result = m.command([m.python, "-I", "-c", script], env=m.server_env(dsn), timeout=60, sensitive=True)
    if len(result) != 64 or any(ch not in "0123456789abcdef" for ch in result):
        raise InstallError("Identité logique PostgreSQL non vérifiable.")
    return result


def create_backup(m, dsn, target_release, identity):
    old = m.state
    root = m.path("backup-" + uuid4().hex)
    root.mkdir(mode=0o700)
    # A partial directory is retained for diagnosis, but is never a valid backup.
    data = m.path("data")
    for path in files_under(data):
        destination = root / "data" / path.relative_to(data)
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copyfile(path, destination)
        protect(destination)
    atomic_json(root / "install-state.json", old)
    protect(root / "install-state.json")
    dump_database(m, dsn, root / "database.dump")
    manifest = {"version": 1, "instance": old["id"], "source_release": old["release"],
                "target_release": target_release, "database_identity": identity, "files": snapshot_files(root)}
    atomic_json(root / "manifest.json", manifest)
    protect(root / "manifest.json")
    # Verify read-back; backup is not claimed to have undergone a test restore.
    if not WINDOWS:
        for directory, _, _ in os.walk(root, topdown=False):
            fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    digest = file_hash(root / "manifest.json")
    validate_backup(root, digest)
    return root.name, digest


def upgrade(m):
    """Caller holds the existing per-installation manager lock."""
    if not m.exists or not m.bundle or not m.bundle.is_file():
        raise InstallError("Installation existante et nouveau paquet requis.")
    if m.process():
        raise InstallError("Arrêter le serveur avant la mise à niveau.")
    state = m.state
    target = file_hash(m.bundle)
    marker = state.get("upgrade")
    if marker:
        if marker.get("target") != target or state.get("release") != target:
            raise InstallError("Reprendre avec exactement le paquet de mise à niveau initial.")
        name = marker.get("backup", "")
        if not isinstance(name, str) or not name.startswith("backup-"):
            raise InstallError("Reçu de mise à niveau invalide.")
        root = m.path(name)
        receipt = validate_backup(root, marker["manifest_sha256"])
        prior = read_json(root / "install-state.json")
        for key in ("id", "db_mode", "db_secret", "external_dsn", "native_system_id", "native_port"):
            if state.get(key) != prior.get(key):
                raise InstallError("Identité de l'installation modifiée depuis la sauvegarde.")
        if (receipt["instance"] != state["id"] or receipt["target_release"] != target
                or receipt.get("database_identity") != marker.get("database_identity")):
            raise InstallError("Sauvegarde d'une autre installation ou version.")
    else:
        if not state.get("installed") or not state.get("release"):
            raise InstallError("Réparer d'abord l'installation avec son paquet d'origine.")
        if target == state["release"]:
            raise InstallError("Même paquet : utiliser Réparer.")
        # Validate candidate structure without touching the old runtime.
        from manager_core import safe_extract
        stage = m.path("upgrade-check-" + uuid4().hex)
        try:
            safe_extract(m.bundle, stage)
            check_history(m, m.bundle)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
        with m.stage("upgrade.backup"):
            dsn = m.database(start=True)
            m.wait_database(dsn)
            report = m.helper("db-check", dsn)
            m.verify_key(report)
            if (report.get("missing") or report.get("unknown") or report.get("drift")
                    or report.get("nonprefix") or not report.get("admin_count")):
                raise InstallError("Ancien schéma incomplet ou incompatible : aucune mise à niveau.")
            identity = database_identity(m, dsn)
            name, digest = create_backup(m, dsn, target, identity)
            if database_identity(m, dsn) != identity:
                raise InstallError("Identité de la base modifiée durant la sauvegarde.")
            state = m.state
            state.update(installed=False, release=target, project_digest=None,
                         upgrade={"target": target, "backup": name, "manifest_sha256": digest,
                                  "database_identity": identity})
            m.save(state)  # Durable barrier before any runtime/schema mutation.
            m.log("Sauvegarde locale vérifiée : " + str(m.path(name)))
    # On a failed or interrupted update, do not start an old or partial runtime.
    # Retry only the same candidate, with the original backup and DB identity.
    with m.stage("upgrade.install"):
        m.install(rebuild=True, _upgrade=True)
        state = m.state
        state["last_upgrade"] = state.pop("upgrade")
        state["installed"] = True
        m.save(state)
    return m.state["last_upgrade"]["backup"]
