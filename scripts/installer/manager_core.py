"""Per-user native install manager. No global pip or Docker prune; OS provisioning is explicit."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from uuid import uuid4

import psutil

WINDOWS = os.name == "nt"
SCHEMA = 1
IMAGE = "pgvector/pgvector:pg16"
LABEL = "io.double-miroir.install"
COMPONENT = "io.double-miroir.component"
RUNTIME_DIRS = ("project", "venv", "python", "uv-cache", "uv-bin", "uv-tools", "uv-config")
STATE = ".dm-install.json"


class InstallError(RuntimeError):
    pass


def default_root():
    if WINDOWS:
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Double-Miroir"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "double-miroir"


def address(host, port):
    host = host.strip()
    if host.lower() == "localhost":
        host = "127.0.0.1"
    try:
        ip = ipaddress.ip_address(host)
        if "%" in host or ip.is_multicast:
            raise ValueError()
        if isinstance(port, bool) or not str(port).isdigit() or not 1 <= int(port) <= 65535:
            raise ValueError()
    except ValueError as exc:
        raise InstallError("Adresse IPv4/IPv6 (ou localhost) et port 1–65535 requis.") from exc
    return str(ip), int(port)


def browser_url(host, port):
    ip = ipaddress.ip_address(host)
    if ip.is_unspecified:
        ip = ipaddress.ip_address("127.0.0.1" if ip.version == 4 else "::1")
    return f"https://{'[' + str(ip) + ']' if ip.version == 6 else ip}:{port}"


def linked(path):
    return path.is_symlink() or path.is_junction()


def grant_windows_current_user(path, command):
    """Keep private files accessible after PostgreSQL drops admin privileges.

    Add only the current account SID, not Administrators, Users or Everyone.
    The caller must pass an owned, dedicated directory (never a shared parent).
    Do not reset the DACL or recursively follow reparse points.
    """
    if not WINDOWS:
        return
    path = Path(path)
    if not path.is_dir() or linked(path):
        raise InstallError("Dossier privé Windows absent ou lié.")
    system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    identity = command([system32 / "whoami.exe", "/user", "/fo", "csv", "/nh"],
                       timeout=20)
    match = re.search(r'\bS-1-\d+(?:-\d+)+\b', identity)
    if not match:
        raise InstallError("SID utilisateur Windows non vérifiable.")
    command([system32 / "icacls.exe", path, "/grant",
             "*"+match.group(0)+":(OI)(CI)F", "/Q"], timeout=30)


def atomic_json(path, value):
    tmp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
                       "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        tmp.unlink(missing_ok=True)


def read_json(path):
    if linked(path):
        raise InstallError("Fichier de contrôle lié : opération refusée.")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise InstallError(f"Fichier de contrôle illisible : {path.name}") from exc


def file_hash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def safe_extract(archive, target):
    """Only trusted source bundle entries; no traversal or linked files."""
    with zipfile.ZipFile(archive) as z:
        entries = z.infolist()
        if len(entries) > 20000 or sum(i.file_size for i in entries) > 250 * 1024**2:
            raise InstallError("Archive source hors limites.")
        seen = set()
        for i in entries:
            p = PurePosixPath(i.filename)
            w = PureWindowsPath(i.filename)
            kind = stat.S_IFMT(i.external_attr >> 16)
            if (not p.parts or p.is_absolute() or w.drive or "\\" in i.filename or
                    ".." in p.parts or any(":" in x or PureWindowsPath(x).is_reserved() for x in p.parts)
                    or any(x.endswith((".", " ")) or any(ord(ch) < 32 for ch in x) for x in p.parts)
                    or kind not in {0, stat.S_IFDIR, stat.S_IFREG}):
                raise InstallError("Archive source non sûre.")
            key = p.as_posix().casefold()
            if key in seen:
                raise InstallError("Collision dans l'archive source.")
            seen.add(key)
        target.mkdir(mode=0o700)
        z.extractall(target)
    for name in ("pyproject.toml", "README.md", "src/double_miroir/cli.py",
                 "db/migrations/001_init.sql", "scripts/installer/managed_server.py"):
        if not (target / name).is_file():
            raise InstallError("Archive source incomplète.")


def clean_env():
    # Keep ordinary OS and proxy settings, not inherited project secrets or
    # alternate Python/uv/PG configuration. Credentials are set explicitly.
    prefixes = ("DM_", "UV_", "PYTHON", "PIP_", "PG", "OPENAI", "ANTHROPIC",
                "GEMINI", "GOOGLE_", "MISTRAL", "OLLAMA", "AZURE_OPENAI",
                "NOTION_", "GROQ", "DEEPSEEK", "COHERE", "DOCKER_",
                "PIXI_", "CONDA", "RATTLER_", "MAMBA_")
    result = {k:v for k,v in os.environ.items()
              if not k.upper().startswith(prefixes) and k.upper() not in {"DATABASE_URL","VIRTUAL_ENV"}}
    # PyInstaller's library path is for its own bundled interpreter only.
    if getattr(sys, "frozen", False) and not WINDOWS:
        if "LD_LIBRARY_PATH_ORIG" in os.environ:
            result["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH_ORIG"]
        else:
            result.pop("LD_LIBRARY_PATH", None)
    return result


@contextmanager
def external_dlls():
    """Don't leak the frozen manager's DLL search path into native children."""
    if WINDOWS and getattr(sys,"frozen",False):
        import ctypes
        ctypes.windll.kernel32.SetDllDirectoryW(None)
        try:
            yield
        finally:
            ctypes.windll.kernel32.SetDllDirectoryW(str(sys._MEIPASS))
    else:
        yield


class Manager:
    def __init__(self, root, *, bundle=None, uv=None, pixi=None, log=lambda s: None):
        chosen = Path(root).expanduser().absolute()
        if any(linked(p) for p in (chosen, *chosen.parents)):
            raise InstallError("Le dossier d'installation ne peut pas traverser un lien/jonction.")
        self.root = chosen.resolve()
        if self.root in {Path.home().resolve(), Path(self.root.anchor)}:
            raise InstallError("Choisir un dossier dédié, pas le dossier personnel ou la racine.")
        self.bundle = Path(bundle) if bundle else None
        self.uv = str(uv or shutil.which("uv") or "")
        self.pixi = str(pixi or shutil.which("pixi") or "")
        self.log = log
        self.operation_id=None
        self.current_stage="idle"
        self.interactive_system=False

    def path(self, name):
        p = self.root / name
        if p.parent != self.root or linked(p):
            raise InstallError("Chemin de gestion non sûr : " + name)
        return p

    @property
    def state(self):
        value = read_json(self.path(STATE))
        if (not isinstance(value, dict) or value.get("schema") != SCHEMA or
                not re.fullmatch(r"[a-f0-9]{32}", str(value.get("id",""))) or
                value.get("db_mode") not in {"docker","native","external"}):
            raise InstallError("Marqueur d'installation invalide.")
        address(value["host"], value["port"])
        return value

    @property
    def exists(self):
        return self.path(STATE).is_file()

    @property
    def python(self):
        return self.path("venv") / ("Scripts/python.exe" if WINDOWS else "bin/python")

    @property
    def server_script(self):
        return self.path("project") / "scripts" / "installer" / "managed_server.py"

    @property
    def cert(self):
        return self.path("data") / "cert.pem"

    @property
    def key(self):
        return self.path("data") / "key.pem"

    @contextmanager
    def lock(self, create=False):
        if not self.root.exists() and not create:
            raise InstallError("Installation absente.")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.exists and any(p.name != ".manager.lock" for p in self.root.iterdir()):
            raise InstallError("Dossier non vide sans marqueur Double-Miroir. Choisir un dossier dédié.")
        with self.path(".manager.lock").open("a+b") as f:
            f.seek(0, 2)
            if f.tell() == 0:
                f.write(b"0"); f.flush()
            f.seek(0)
            try:
                if WINDOWS:
                    import msvcrt
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise InstallError("Une autre opération est en cours.") from exc
            try:
                yield
            finally:
                f.seek(0)
                if WINDOWS:
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(f, fcntl.LOCK_UN)

    def save(self, state):
        atomic_json(self.path(STATE), state)

    def can_switch_backend(self):
        """Switch only before ANY persistent database may have been modified."""
        if not self.exists:
            return True
        s=self.state
        if (s.get("installed") or s.get("db_volume_expected") or s.get("native_cluster_expected")
                or s.get("db_backend_locked") or self.path("pg-data").exists()
                or (self.path("data")/"fernet.key").exists()):
            return False
        # Older external installations have no recorded mutation boundary.
        if s["db_mode"]=="external" and "db_backend_locked" not in s:
            return False
        return True

    @staticmethod
    def validate_backend(mode,dsn):
        if mode not in {"docker","native","external"}:
            raise InstallError("Mode de base inconnu.")
        if mode!="external":
            return
        try:
            parsed=urllib.parse.urlsplit(dsn)
            params=urllib.parse.parse_qsl(parsed.query,strict_parsing=True)
            keys=[k for k,_ in params]
            if (parsed.scheme not in {"postgres","postgresql"} or not parsed.hostname
                    or not parsed.path.strip("/") or parsed.fragment
                    or len(keys)!=len(set(keys))
                    or set(keys)-{"sslmode","sslrootcert","connect_timeout","application_name"}):
                raise ValueError()
            if parsed.hostname not in {"localhost","127.0.0.1","::1"} and dict(params).get("sslmode")!="verify-full":
                raise InstallError("Base distante : sslmode=verify-full requis.")
        except ValueError as exc:
            raise InstallError("URI PostgreSQL dédiée valide requise ; paramètres de connexion ambigus refusés.") from exc

    def select_database(self,mode,dsn=""):
        s=self.state
        if mode==s["db_mode"] and (mode!="external" or not dsn or dsn==s["external_dsn"]):
            return s
        if not self.can_switch_backend():
            raise InstallError("Base déjà utilisée ou initialisation incertaine : changement interdit sans migration explicite.")
        self.validate_backend(mode,dsn)
        s.update(db_mode=mode,db_secret=secrets.token_urlsafe(32) if mode!="external" else "",
                 external_dsn=dsn if mode=="external" else "",db_backend_locked=False)
        self.save(s)
        return s

    def initialize(self, host, port, db_mode="docker", dsn="", *, allow_network=False):
        """Must hold lock. Preserve original DB identity on repeated install."""
        host, port = address(host,port)
        if not ipaddress.ip_address(host).is_loopback and not allow_network:
            raise InstallError("Confirmer explicitement l'exposition réseau.")
        if self.exists:
            return self.select_database(db_mode,dsn)
        self.validate_backend(db_mode,dsn)
        state={"schema":SCHEMA,"id":uuid4().hex,"host":host,"port":port,
               "db_mode":db_mode,"db_secret":secrets.token_urlsafe(32) if db_mode!="external" else "",
               "external_dsn":dsn if db_mode=="external" else "",
               "release":None,"installed":False,"db_volume_expected":False,
               "db_backend_locked":False}
        self.save(state)
        return state

    def env(self):
        env = clean_env()
        for key, name in (("UV_CACHE_DIR","uv-cache"),("UV_PYTHON_CACHE_DIR","uv-cache"),
                          ("UV_PYTHON_INSTALL_DIR","python"),("UV_PYTHON_BIN_DIR","uv-bin"),
                          ("UV_TOOL_DIR","uv-tools"),("UV_TOOL_BIN_DIR","uv-bin"),
                          ("XDG_CONFIG_HOME","uv-config")):
            env[key] = str(self.path(name))
        env.update(UV_PYTHON_INSTALL_BIN="0",UV_NO_CONFIG="1",UV_NO_PROGRESS="1",
                   UV_LINK_MODE="copy",PYTHONNOUSERSITE="1",PYTHONUTF8="1",
                   PYTHONDONTWRITEBYTECODE="1")
        return env

    def redact(self, text):
        s = self.state if self.exists else {}
        for secret in (s.get("db_secret"),s.get("external_dsn")):
            if secret:
                text = text.replace(secret,"[secret]")
        return re.sub(r"(?i)(postgres(?:ql)?://)[^\s]+",r"\1[secret]",text)

    def checkpoint(self,stage,status,**details):
        """Bounded diagnostic receipts; never raw args, output or secrets."""
        if status=="begin":
            self.current_stage=stage
        if not self.exists:
            return
        record={"at":datetime.now(timezone.utc).isoformat(),"operation":self.operation_id,
                "stage":stage,"status":status,**details}
        logs=self.path("logs");logs.mkdir(mode=0o700,exist_ok=True)
        path=logs/"diagnostics.jsonl"
        if linked(path):
            raise InstallError("Journal diagnostic lié : refus.")
        if path.exists() and path.stat().st_size>2*1024*1024:
            old=logs/"diagnostics.previous.jsonl"
            if linked(old):
                raise InstallError("Journal diagnostic précédent lié.")
            os.replace(path,old)
        with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_APPEND,0o600),"a",encoding="utf-8") as out:
            out.write(json.dumps(record,ensure_ascii=False)+"\n")
            out.flush();os.fsync(out.fileno())

    @contextmanager
    def operation(self,name):
        previous=self.operation_id
        self.operation_id=uuid4().hex
        self.checkpoint(name,"begin")
        try:
            yield
        except BaseException as exc:
            self.checkpoint(self.current_stage,"failed",error_type=type(exc).__name__)
            self.checkpoint(name,"failed",error_type=type(exc).__name__)
            raise
        else:
            self.checkpoint(name,"ok")
        finally:
            self.operation_id=previous

    @contextmanager
    def stage(self,name):
        self.checkpoint(name,"begin")
        self.log("["+name+"]")
        try:
            yield
        except BaseException as exc:
            self.checkpoint(name,"failed",error_type=type(exc).__name__)
            raise
        else:
            self.checkpoint(name,"ok")

    def diagnostic_tail(self):
        path=self.path("logs")/"diagnostics.jsonl"
        if not path.is_file() or linked(path):
            return []
        rows=[]
        with path.open("rb") as f:
            f.seek(max(0,path.stat().st_size-131072))
            data=f.read().decode("utf-8",errors="replace")
        for line in data.splitlines():
            try:rows.append(json.loads(line))
            except ValueError:continue
        return rows[-60:]

    def command(self, args, *, env=None, cwd=None, timeout=120, stdin=None, sensitive=False,
                spawns_daemon=False):
        executable=Path(str(args[0])).name
        started=time.monotonic()
        self.checkpoint(self.current_stage,"command_begin",executable=executable,timeout_seconds=timeout)
        try:
            with external_dlls():
                kwargs=dict(cwd=cwd or self.root,env=env if env is not None else self.env(),
                    input=stdin,stdin=subprocess.DEVNULL if stdin is None else None,
                    text=True,encoding="utf-8",errors="replace",timeout=timeout,
                    creationflags=subprocess.CREATE_NO_WINDOW if WINDOWS else 0)
                argv=[str(x) for x in args]
                if spawns_daemon:
                    if stdin is not None:
                        raise InstallError("Un lanceur de démon ne doit pas recevoir de stdin.")
                    # A Windows daemon can inherit pg_ctl's stdout/stderr handles.
                    # PIPE capture then waits for EOF from the live server, even
                    # after pg_ctl exits. On Windows run() can also wait forever
                    # in communicate() after TimeoutExpired. Real files remove
                    # the EOF dependency while preserving launcher diagnostics.
                    with tempfile.TemporaryFile(mode="w+b") as out, tempfile.TemporaryFile(mode="w+b") as err:
                        r=subprocess.run(argv,stdout=out,stderr=err,**kwargs)
                        for stream, attr in ((out,"stdout"),(err,"stderr")):
                            # Bound the snapshot even if a descendant retains a handle.
                            length=stream.seek(0,os.SEEK_END)
                            stream.seek(max(0,length-65536))
                            setattr(r,attr,stream.read(min(length,65536)).decode("utf-8","replace"))
                else:
                    r=subprocess.run(argv,capture_output=True,**kwargs)
        except (OSError, subprocess.SubprocessError) as exc:
            self.checkpoint(self.current_stage,"command_failed",executable=executable,
                error_type=type(exc).__name__,errno=getattr(exc,"errno",None),
                elapsed_ms=round((time.monotonic()-started)*1000))
            raise InstallError(f"{self.current_stage} / {executable} : {type(exc).__name__} (errno={getattr(exc,'errno',None)}, délai={timeout}s).") from exc
        details={"executable":executable,"returncode":r.returncode,
                 "elapsed_ms":round((time.monotonic()-started)*1000)}
        if r.returncode:
            typed=None
            if sensitive:
                for line in reversed(r.stderr.splitlines()):
                    if line.startswith("DM_DIAGNOSTIC "):
                        try:
                            raw=json.loads(line[len("DM_DIAGNOSTIC "):])
                            typed={k:str(raw[k])[:80] for k in ("stage","error_type","sqlstate","code") if k in raw
                                   and re.fullmatch(r"[a-zA-Z0-9_.-]+",str(raw[k]))}
                        except (ValueError,TypeError):pass
                        break
            # initdb takes the password via a file, but raw subprocess
            # diagnostics can still contain private paths. Only expose fixed
            # categories derived from the output, never the output itself.
            if sensitive and executable.lower() in {"initdb", "initdb.exe"} and not typed:
                # Normal stdout mentions directories even on successful
                # steps; classify the error stream rather than progress.
                raw_output=r.stderr.lower()
                categories=(
                    ("path_encoding", ("invalid byte sequence", "character with byte sequence", "invalid multibyte", "no equivalent in encoding")),
                    ("password_file", ("could not open file", "could not read password", "password file")),
                    ("directory_not_empty", ("exists but is not empty", "directory is not empty")),
                    ("path_missing", ("no such file or directory", "the system cannot find the path specified", "path not found")),
                    ("permission", ("permission denied", "access is denied", "access denied", "administrator", "cannot be run as root")),
                    ("locale", ("invalid locale", "locale name", "could not set locale", "locale provider")),
                    ("runtime", ("not found", "could not find", "could not load", "dll", "could not execute", "could not start")),
                    ("directory", ("directory", "file already exists")),
                    ("bootstrap", ("bootstrap", "child process", "post-bootstrap")),
                )
                code=next((name for name, needles in categories if any(n in raw_output for n in needles)), "unclassified")
                typed={"stage":"database.provision","error_type":"InitdbFailure","code":code}
            if typed:details["helper"]=typed
            self.checkpoint(self.current_stage,"command_failed",**details)
            detail=json.dumps(typed) if typed else "" if sensitive else self.redact((r.stderr or r.stdout)[-1400:])
            raise InstallError(f"{self.current_stage} / {executable} : échec ({r.returncode}). {detail}")
        self.checkpoint(self.current_stage,"command_ok",**details)
        return r.stdout.strip()

    def docker(self, *args, env=None, timeout=120, sensitive=False):
        from prerequisites import docker_executable
        exe = docker_executable()
        if not exe:
            raise InstallError("Docker introuvable. Installer Docker Engine/Desktop ou choisir PostgreSQL externe.")
        return self.command([exe,*args],env=env,timeout=timeout,sensitive=sensitive)

    def docker_ready(self):
        from prerequisites import docker_executable
        if not docker_executable():
            raise InstallError("Docker absent. Installer Docker ou choisir PostgreSQL privé/externe.")
        # Refuse remote Docker contexts (otherwise volumes and bind ports are
        # on another machine). No override of the user's system context.
        endpoint = self.docker("context","inspect","--format","{{json .Endpoints.docker.Host}}",timeout=10)
        try:
            host = json.loads(endpoint)
        except ValueError as exc:
            raise InstallError("Contexte Docker illisible.") from exc
        if not isinstance(host,str) or not host.startswith(("unix://","npipe://")):
            raise InstallError("Un contexte Docker local (Unix/named pipe) est requis.")
        if self.docker("info","--format","{{.OSType}}",timeout=15) != "linux":
            raise InstallError("Démarrer le moteur Docker en mode conteneurs Linux.")
        return True

    def db_names(self):
        ident = self.state["id"]
        return "dm-db-"+ident, "dm-data-"+ident

    def container_info(self):
        name,_ = self.db_names()
        names = self.docker("ps","-a","--format","{{.Names}}").splitlines()
        if name not in names:
            return None
        info = json.loads(self.docker("container","inspect",name,sensitive=True))[0]
        labels = info["Config"].get("Labels") or {}
        if labels.get(LABEL) != self.state["id"] or labels.get(COMPONENT) != "database":
            raise InstallError("Conteneur homonyme non géré : opération refusée.")
        _,volume = self.db_names()
        if not any(m.get("Type")=="volume" and m.get("Name")==volume and
                   m.get("Destination")=="/var/lib/postgresql/data" for m in info.get("Mounts",[])):
            raise InstallError("Montage PostgreSQL inattendu : opération refusée.")
        return info

    def volume_exists(self):
        _,name = self.db_names()
        if name not in self.docker("volume","ls","--format","{{.Name}}").splitlines():
            return False
        info = json.loads(self.docker("volume","inspect",name,sensitive=True))[0]
        labels = info.get("Labels") or {}
        if labels.get(LABEL)!=self.state["id"] or labels.get(COMPONENT)!="database":
            raise InstallError("Volume homonyme non géré : opération refusée.")
        return True

    def database(self, *, start=False):
        s = self.state
        if s["db_mode"]=="external":
            return s["external_dsn"]
        if s["db_mode"]=="native":
            from native_db import NativeDatabase
            return NativeDatabase(self).dsn(start=start)
        self.docker_ready()
        name,volume = self.db_names()
        present = self.volume_exists()
        info = self.container_info()
        if info and not present:
            raise InstallError("Volume géré manquant : réparation manuelle requise.")
        if not info:
            if not start:
                raise InstallError("Conteneur PostgreSQL absent.")
            if not present:
                if s.get("db_volume_expected") or s.get("installed"):
                    raise InstallError("Volume PostgreSQL précédemment utilisé introuvable. Restaurer la sauvegarde ; aucune base vide créée.")
                # Prove image availability before committing a persistent
                # volume. A failed download can still use the native fallback.
                try:
                    self.docker("image","inspect",IMAGE,sensitive=True)
                except InstallError:
                    self.log("Téléchargement de l'image PostgreSQL.")
                    self.docker("pull",IMAGE,timeout=900)
                # Record ownership intent before a potentially ambiguous create.
                s["db_volume_expected"]=True;s["db_backend_locked"]=True;self.save(s)
                self.log("Création du volume PostgreSQL dédié.")
                self.docker("volume","create","--label",f"{LABEL}={s['id']}",
                            "--label",f"{COMPONENT}=database",volume)
            # Do not recreate a lost persistent volume on a later repair.
            s["db_volume_expected"]=True;s["db_backend_locked"]=True
            self.save(s)
            self.log("Création de PostgreSQL 16 + pgvector (image du projet pgvector).")
            env=self.env()
            env["POSTGRES_PASSWORD"]=s["db_secret"]
            self.docker("run","-d","--name",name,"--label",f"{LABEL}={s['id']}",
                "--label",f"{COMPONENT}=database","-e","POSTGRES_USER=double_miroir",
                "-e","POSTGRES_DB=double_miroir","-e","POSTGRES_PASSWORD",
                "--publish","127.0.0.1::5432","--mount",
                f"type=volume,source={volume},target=/var/lib/postgresql/data",
                IMAGE,env=env,timeout=900,sensitive=True)
            info = self.container_info()
        elif start and not info["State"]["Running"]:
            self.docker("start",name)
            info = self.container_info()
        if not info or not info["State"]["Running"]:
            raise InstallError("PostgreSQL géré arrêté.")
        bindings=info["NetworkSettings"]["Ports"].get("5432/tcp") or []
        if len(bindings)!=1 or bindings[0]["HostIp"]!="127.0.0.1":
            raise InstallError("Publication PostgreSQL non locale : refus.")
        return f"postgresql://double_miroir:{s['db_secret']}@127.0.0.1:{int(bindings[0]['HostPort'])}/double_miroir"

    def server_env(self, dsn):
        env=self.env()
        env.update(DATABASE_URL=dsn,DM_DATA_ROOT=str(self.path("data")),
                   DM_INSTALL_INSTANCE=self.state["id"],DM_ALLOW_PLAIN_PASSWORD="0",DM_TLS="1",
                   DM_EXEC_DEMO="0")
        if sys.platform=="linux" and shutil.which("bwrap"):
            env["DM_EXEC_BACKEND"]="bubblewrap"
        return env

    def helper(self, action, dsn, *, stdin=None, timeout=120):
        try:
            result=self.command([self.python,self.server_script,action],
                cwd=self.path("project"),env=self.server_env(dsn),stdin=stdin,
                timeout=timeout,sensitive=True)
        except InstallError as exc:
            raise InstallError(f"Étape {action} : {exc}") from exc
        try:
            return json.loads(result.splitlines()[-1])
        except (ValueError,IndexError) as exc:
            raise InstallError("Réponse de diagnostic du serveur invalide.") from exc

    def wait_database(self, dsn):
        deadline=time.monotonic()+120
        last_error=None
        while time.monotonic()<deadline:
            native=self.state["db_mode"]=="native"
            try:
                result=self.helper("native-ping" if native else "db-ping",dsn,timeout=10)
            except InstallError as exc:
                last_error=str(exc)
                time.sleep(2)
                continue
            if native:
                s=self.state
                if (result["system_id"]!=s["native_system_id"] or
                        result["port"]!=s["native_port"] or
                        result["listen"]!="127.0.0.1"):
                    raise InstallError("La base jointe ne correspond pas au cluster privé.")
            return result
        raise InstallError("PostgreSQL indisponible après 120 s. Dernier diagnostic : "+self.redact(last_error or "aucun reçu"))

    def remove_dir(self,name):
        path=self.path(name)
        if path.exists():
            if not path.is_dir():
                raise InstallError("Objet inattendu dans l'installation : "+name)
            # Native Windows DLLs may remain mapped briefly after pg_ctl
            # confirms shutdown. Retry only managed PG dependency trees;
            # never kill an unrelated process or ignore a persistent failure.
            attempts=8 if WINDOWS and name in {"pg-runtime","pg-cache","pg-home"} else 1
            for attempt in range(attempts):
                try:
                    shutil.rmtree(path)
                    return
                except FileNotFoundError:
                    if not path.exists():
                        return
                    raise
                except PermissionError as exc:
                    if attempt+1==attempts:
                        raise InstallError("Dossier géré encore verrouillé ou inaccessible : "+name+
                                           ". Fermer les processus concernés, puis relancer.") from exc
                    time.sleep(.5)

    def provision(self, *, rebuild=False):
        if not self.bundle or not self.bundle.is_file() or not self.uv or not Path(self.uv).is_file():
            raise InstallError("Archive et uv intégrés manquants. Utiliser un installateur construit.")
        s=self.state
        digest=file_hash(self.bundle)
        if s["release"] not in {None,digest}:
            if not self.can_switch_backend():
                raise InstallError("Ce paquet est d'une autre version. Mise à niveau non automatique : utiliser le paquet de l'installation.")
            # Recover a failed pre-database installation using a newer bundle.
            # No upgrade across a persistent database boundary.
            rebuild=True
        if s["release"]!=digest:
            s["release"]=digest;s["project_digest"]=None
            self.save(s)
        if rebuild or s.get("project_digest")!=digest or not self.server_script.is_file():
            stage_name="project-stage"
            self.remove_dir(stage_name)
            stage=self.path(stage_name)
            try:
                safe_extract(self.bundle,stage)
                self.remove_dir("project")
                stage.rename(self.path("project"))
                s=self.state;s["project_digest"]=digest;self.save(s)
            finally:
                self.remove_dir(stage_name)
        if rebuild:
            # A damaged interpreter/archive must not survive a full repair.
            # These paths contain only this installation's environment.
            for name in ("venv","python","uv-cache","uv-bin"):
                self.remove_dir(name)
        self.log("Installation du Python 3.12 privé (aucun Python système modifié).")
        self.command([self.uv,"python","install","3.12"],timeout=900)
        if not self.python.is_file():
            self.remove_dir("venv")  # recover an interrupted venv creation
            self.command([self.uv,"venv","--python","3.12","--managed-python",self.path("venv")],timeout=300)
        self.log("Installation des dépendances dans le venv privé.")
        self.command([self.uv,"pip","install","--python",self.python,str(self.path("project"))+"[ocr]"],timeout=900)
        self.command([self.uv,"pip","check","--python",self.python],timeout=120)
        self.command([self.python,"-c","import double_miroir.cli, starlette, psycopg, uvicorn; "
                      "from double_miroir.adapters.persistence.postgres import MIGRATIONS_DIR; "
                      "assert (MIGRATIONS_DIR / '001_init.sql').is_file()"],cwd=self.root,timeout=60)

    def verify_key(self, report):
        key=self.path("data")/"fernet.key"
        if linked(key):
            raise InstallError("Clé locale liée : refus.")
        if report.get("encrypted_connections") and not key.is_file():
            raise InstallError("Clé de chiffrement manquante alors que la base contient des connexions. Restaurer la clé d'origine ; ne pas la régénérer.")
        if key.is_file():
            from cryptography.fernet import Fernet
            try:
                Fernet(key.read_bytes().strip())
            except ValueError as exc:
                raise InstallError("Clé de chiffrement invalide : restaurer la clé d'origine.") from exc

    def install(self, *, email="", password="", rebuild=False,
                allow_docker_install=False, allow_native_fallback=False, _upgrade=False):
        """Requires lock and initialized state; repair never resets accounts."""
        if self.state.get("upgrade") and not _upgrade:
            raise InstallError("Mise à niveau interrompue : reprendre avec le même paquet via Mise à niveau.")
        if self.process():
            raise InstallError("Arrêter le serveur avant installation/réparation.")
        if self.state["db_mode"]=="native":
            from native_db import validate_native_root
            validate_native_root(self.root)
        with self.stage("runtime.provision"):
            self.provision(rebuild=rebuild)
        self.path("data").mkdir(mode=0o700,exist_ok=True)
        self.checkpoint("database.provision","begin")
        if self.state["db_mode"]=="native" and rebuild and not _upgrade:
            from native_db import NativeDatabase
            NativeDatabase(self).provision(rebuild=True)
        try:
            if self.state["db_mode"]=="docker":
                from prerequisites import ensure_docker
                ensure_docker(self,allow_install=allow_docker_install)
            dsn=self.database(start=True)
        except InstallError as exc:
            if (self.state["db_mode"]!="docker" or not allow_native_fallback or
                    not self.can_switch_backend()):
                raise
            self.log("Docker indisponible avant création de données : "+self.redact(str(exc)))
            self.log("Secours autorisé : PostgreSQL privé, sans Docker.")
            self.select_database("native")
            dsn=self.database(start=True)
        self.checkpoint("database.provision","ok")
        with self.stage("database.connect"):
            self.wait_database(dsn)
        if _upgrade:
            from upgrade import database_identity
            marker = self.state.get("upgrade") or {}
            if not marker.get("database_identity") or database_identity(self, dsn) != marker["database_identity"]:
                raise InstallError("La base jointe ne correspond pas à la sauvegarde : aucune migration.")
        # Seal even external DB identity before the first migration attempt.
        s=self.state;s["db_backend_locked"]=True;self.save(s)
        self.log("Application des migrations PostgreSQL.")
        with self.stage("database.migrate"):
            self.helper("migrate",dsn,timeout=300)
        with self.stage("database.schema_and_key"):
            report=self.helper("db-check",dsn)
            self.verify_key(report)
        if report.get("missing") or report.get("unknown") or report.get("drift") or report.get("nonprefix"):
            raise InstallError("Schéma incompatible avec ce paquet ; aucun démarrage.")
        if not report.get("admin_count"):
            if not email.strip() or len(password)<12:
                raise InstallError("Premier démarrage : email et mot de passe administrateur de 12 caractères minimum requis.")
            if report.get("account_count"):
                raise InstallError("Base non vide sans administrateur : intervention explicite requise.")
            with self.stage("auth.seed"):
                self.helper("seed",dsn,stdin=json.dumps({"email":email.strip(),"password":password}))
            self.log("Administrateur initial créé. Mot de passe non enregistré par l'installateur.")
        else:
            self.log("Compte existant conservé, aucun mot de passe réinitialisé.")
        with self.stage("auth.encryption_key"):
            self.helper("key-init",dsn)
        with self.stage("tls.certificate"):
            self.ensure_certificate()
        s=self.state;s["installed"]=not _upgrade;self.save(s)
        self.log("Runtime et schéma vérifiés." if _upgrade else "Installation durable prête.")

    def upgrade(self):
        from upgrade import upgrade
        return upgrade(self)

    def ensure_certificate(self):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes,serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
        s=self.state
        host=ipaddress.ip_address(s["host"])
        ips={ipaddress.ip_address("127.0.0.1"),ipaddress.ip_address("::1")}
        if not host.is_unspecified:
            ips.add(host)
        if self.certificate_ok():
            return
        self.path("data").mkdir(mode=0o700,exist_ok=True)
        if linked(self.cert) or linked(self.key):
            raise InstallError("Fichiers TLS liés : refus.")
        key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        now=datetime.now(timezone.utc)
        name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,"Double-Miroir local")])
        cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name)
              .public_key(key.public_key()).serial_number(x509.random_serial_number())
              .not_valid_before(now-timedelta(minutes=5)).not_valid_after(now+timedelta(days=365))
              .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]+
                  [x509.IPAddress(ip) for ip in sorted(ips,key=str)]),critical=False)
              .add_extension(x509.BasicConstraints(ca=False,path_length=None),critical=True)
              .sign(key,hashes.SHA256()))
        for path,data in ((self.key,key.private_bytes(serialization.Encoding.PEM,
                          serialization.PrivateFormat.PKCS8,serialization.NoEncryption())),
                          (self.cert,cert.public_bytes(serialization.Encoding.PEM))):
            tmp=path.with_name(path.name+"."+uuid4().hex+".tmp")
            try:
                with os.fdopen(os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"wb") as f:
                    f.write(data)
                os.replace(tmp,path)
            finally:
                tmp.unlink(missing_ok=True)
        self.log("Certificat TLS local généré (non ajouté à la confiance système).")

    def certificate_ok(self):
        try:
            from cryptography import x509
            if linked(self.cert) or linked(self.key):
                return False
            cert=x509.load_pem_x509_certificate(self.cert.read_bytes())
            names=cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            host=ipaddress.ip_address(self.state["host"])
            if host.is_unspecified:
                host=ipaddress.ip_address("127.0.0.1" if host.version==4 else "::1")
            if host not in names.get_values_for_type(x509.IPAddress):
                return False
            if cert.not_valid_after_utc <= datetime.now(timezone.utc)+timedelta(days=7):
                return False
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(str(self.cert),str(self.key))
            return True
        except (ValueError,OSError,x509.ExtensionNotFound):
            return False

    def configure(self,host,port,*,allow_network=False):
        if self.process():
            raise InstallError("Arrêter le serveur avant de changer l'adresse.")
        host,port=address(host,port)
        if not ipaddress.ip_address(host).is_loopback and not allow_network:
            raise InstallError("Confirmer explicitement l'exposition réseau.")
        s=self.state;s.update(host=host,port=port);self.save(s)
        self.ensure_certificate()

    def binding_available(self):
        s=self.state
        family=socket.AF_INET6 if ":" in s["host"] else socket.AF_INET
        try:
            with socket.socket(family,socket.SOCK_STREAM) as sock:
                if WINDOWS:
                    sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
                else:
                    sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
                sock.bind((s["host"],s["port"]))
            return True
        except OSError:
            return False

    def _matches(self,p,receipt):
        if not re.fullmatch(r"[a-f0-9]{32}",str(receipt.get("token",""))):
            raise InstallError("Reçu serveur invalide.")
        expected=[str(self.server_script),"serve","--token",receipt["token"]]
        actual=p.cmdline()
        norm=lambda x: os.path.normcase(os.path.normpath(x))
        return len(actual)==5 and norm(actual[1])==norm(expected[0]) and actual[2:]==expected[1:]

    def process(self):
        """Only exact instance entrypoint and per-launch token, not just a PID."""
        path=self.path("server.json")
        if not path.exists():
            return None
        r=read_json(path)
        if r.get("instance")!=self.state["id"]:
            raise InstallError("Reçu serveur d'une autre installation.")
        if r.get("pid"):
            try:
                p=psutil.Process(int(r["pid"]))
                if abs(p.create_time()-float(r["created"]))<0.1 and self._matches(p,r) and p.status()!=psutil.STATUS_ZOMBIE:
                    return p
            except (psutil.NoSuchProcess,psutil.ZombieProcess):
                pass
            except psutil.AccessDenied as exc:
                raise InstallError("Identité du processus non vérifiable ; aucune terminaison.") from exc
        # Recover a spawn interrupted before recording its PID. Exact command
        # and random token distinguish an owned process from a reused PID.
        matches=[]
        for p in psutil.process_iter():
            try:
                if self._matches(p,r) and p.status()!=psutil.STATUS_ZOMBIE:
                    matches.append(p)
            except (psutil.NoSuchProcess,psutil.ZombieProcess,psutil.AccessDenied):
                continue
        if len(matches)>1:
            raise InstallError("Plusieurs processus portent le reçu ; intervention manuelle requise.")
        return matches[0] if matches else None

    def health(self, timeout=2):
        s=self.state
        url=browser_url(s["host"],s["port"])
        context=ssl.create_default_context(cafile=str(self.cert))
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPSHandler(context=context))
        with opener.open(url+"/health",timeout=timeout) as response:
            payload=json.loads(response.read(2*1024*1024))
        if (not payload.get("ok") or payload.get("install_instance")!=s["id"] or
                not payload.get("auth",{}).get("durable")):
            raise InstallError("Le serveur joignable ne correspond pas à cette instance durable.")
        return payload

    def start(self):
        s=self.state
        if s.get("upgrade"):
            raise InstallError("Mise à niveau incomplète : reprendre avec le même paquet.")
        if not s["installed"]:
            raise InstallError("Installation incomplète. Utiliser Installer/Réparer.")
        p=self.process()
        if p:
            self.health()
            return browser_url(s["host"],s["port"])
        with self.stage("server.bind"):
            if not self.binding_available():
                raise InstallError("Adresse/port indisponible. Aucun processus tiers n'a été arrêté.")
        with self.stage("database.start"):
            dsn=self.database(start=True)
        with self.stage("database.connect"):
            self.wait_database(dsn)
        with self.stage("database.check"):
            report=self.helper("db-check",dsn)
        self.verify_key(report)
        if report.get("missing") or report.get("unknown") or report.get("drift") or report.get("nonprefix") or not report.get("admin_count"):
            raise InstallError("Schéma ou compte incomplet : lancer Docteur/Réparer.")
        self.ensure_certificate()
        self.checkpoint("server.spawn","begin")
        token=uuid4().hex
        receipt={"instance":s["id"],"token":token,"pid":None}
        atomic_json(self.path("server.json"),receipt)
        logs=self.path("logs");logs.mkdir(mode=0o700,exist_ok=True)
        log_path=logs/"server.log"
        if linked(log_path):
            raise InstallError("Journal lié : refus.")
        env=self.server_env(dsn)
        env.update(DM_MANAGER_ROOT=str(self.root),DM_MANAGER_HOST=s["host"],DM_MANAGER_PORT=str(s["port"]))
        with log_path.open("ab") as log, external_dlls():
            proc=subprocess.Popen([str(self.python),str(self.server_script),"serve","--token",token],
                cwd=self.path("project"),env=env,stdin=subprocess.DEVNULL,
                stdout=log,stderr=subprocess.STDOUT,
                creationflags=(subprocess.CREATE_NO_WINDOW|subprocess.CREATE_NEW_PROCESS_GROUP) if WINDOWS else 0,
                start_new_session=not WINDOWS)
        try:
            p=psutil.Process(proc.pid)
            receipt.update(pid=proc.pid,created=p.create_time())
            atomic_json(self.path("server.json"),receipt)
        except psutil.NoSuchProcess as exc:
            raise InstallError("Le serveur s'est arrêté au démarrage. Consulter le journal.") from exc
        self.checkpoint("server.spawn","ok",pid=proc.pid)
        self.checkpoint("server.https_health","begin")
        deadline=time.monotonic()+90
        last_error=None
        while time.monotonic()<deadline:
            if proc.poll() is not None:
                self.checkpoint("server.https_health","failed",returncode=proc.returncode)
                raise InstallError(f"Le serveur s'est arrêté au démarrage (code {proc.returncode}). Consulter logs/server.log et diagnostics.jsonl.")
            try:
                self.health()
                self.checkpoint("server.https_health","ok")
                self.log("Serveur HTTPS prêt : "+browser_url(s["host"],s["port"]))
                return browser_url(s["host"],s["port"])
            except (OSError,ValueError,InstallError) as exc:
                last_error=type(exc).__name__
                if isinstance(exc,urllib.error.URLError):
                    last_error+="."+type(exc.reason).__name__
                time.sleep(0.5)
        self.checkpoint("server.https_health","failed",error_type=last_error,timeout_seconds=90)
        raise InstallError("Délai de démarrage dépassé ("+str(last_error)+"). Processus identifiable ; Docteur ou Arrêter/Kill.")

    def stop(self, *, force=False):
        p=self.process()
        if p is None:
            self.path("server.json").unlink(missing_ok=True)
            self.path("stop.json").unlink(missing_ok=True)
            self.log("Serveur arrêté.")
            return
        r=read_json(self.path("server.json"))
        if force:
            # Snapshot only descendants of the verified process; psutil checks
            # identity before kill. Never kill a process selected by port/name.
            children=p.children(recursive=True)
            for child in reversed(children):
                try:
                    child.kill()
                except psutil.NoSuchProcess:
                    pass
            try:
                p.kill()
            except psutil.NoSuchProcess:
                pass
            _,alive=psutil.wait_procs(children+[p],timeout=10)
            if alive:
                raise InstallError("Un processus géré n'a pas terminé.")
        else:
            atomic_json(self.path("stop.json"),{"token":r["token"]})
            try:
                p.wait(timeout=20)
            except psutil.TimeoutExpired as exc:
                raise InstallError("Arrêt gracieux non terminé. Utiliser Kill après confirmation.") from exc
        self.path("server.json").unlink(missing_ok=True)
        self.path("stop.json").unlink(missing_ok=True)
        self.log("Serveur arrêté"+(" (forcé)." if force else " proprement."))

    def doctor(self):
        """Read-only probes. Never migrate, start DB, reset credentials or infer."""
        rows=[]
        def check(name,fn):
            try:
                detail=fn()
                rows.append((name,"OK",str(detail) if detail is not True else ""))
            except Exception as exc:
                rows.append((name,"ERREUR",self.redact(str(exc)) if isinstance(exc,InstallError)
                             else type(exc).__name__))
        check("Dossier / état",lambda: "installé" if self.state["installed"] else self.fail("Mise à niveau incomplète" if self.state.get("upgrade") else "Installation incomplète"))
        if not self.exists:
            return rows
        def source_integrity():
            if not self.bundle or not self.bundle.is_file():
                self.fail("Paquet source absent")
            digest=file_hash(self.bundle)
            if self.state["release"]!=digest:
                self.fail("Version du paquet différente de l'installation")
            with zipfile.ZipFile(self.bundle) as z:
                for item in z.infolist():
                    if item.is_dir():
                        continue
                    target=self.path("project")/item.filename
                    if not target.is_file() or linked(target) or hashlib.sha256(z.read(item)).hexdigest()!=file_hash(target):
                        self.fail("Fichier source manquant ou modifié : "+item.filename)
            return "Code installé conforme au paquet"
        check("Espace disque",lambda: f"{shutil.disk_usage(self.root).free//1024**2} Mio libres")
        check("Archive / intégrité source",source_integrity)
        check("Runtime Python",lambda: self.command([self.python,"--version"],timeout=10))
        check("Dépendances",lambda: self.command([self.uv,"pip","check","--python",self.python],timeout=60))
        check("Import du serveur",lambda: self.command([self.python,"-c","import double_miroir.cli;print('OK')"],timeout=20))
        def db():
            dsn=self.database()
            if self.state["db_mode"]=="native":
                info=self.helper("native-ping",dsn,timeout=10)
                s=self.state
                if info["system_id"]!=s["native_system_id"] or info["port"]!=s["native_port"] or info["listen"]!="127.0.0.1":
                    self.fail("Identité ou écoute de la base privée différente")
            report=self.helper("db-check",dsn,timeout=15)
            self.verify_key(report)
            if report.get("missing") or report.get("unknown") or report.get("drift") or report.get("nonprefix") or not report.get("admin_count"):
                self.fail("Migrations ou administrateur incomplets")
            return ("PostgreSQL durable ; migrations à jour ; "
                    + str(len(report.get("legacy_unverified", []))) + " historiques sans empreinte ; "
                    + ("pgvector actif" if report["vector"] else "pgvector absent (optionnel)"))
        s=self.state
        if s["db_mode"]=="docker":
            check("Docker local",self.docker_ready)
        elif s["db_mode"]=="native":
            from native_db import NativeDatabase
            check("Runtime PostgreSQL privé",NativeDatabase(self).runtime_ok)
            check("Identité du cluster",lambda: bool(NativeDatabase(self).verify()) or self.fail("Identité manquante"))
        check("Base / migrations / clé",db)
        check("TLS",lambda: True if self.certificate_ok() else self.fail("Certificat expiré, absent ou incompatible"))
        def server():
            p=self.process()
            if p is None:
                return "arrêté ; port libre" if self.binding_available() else self.fail("Port occupé par un tiers")
            self.health()
            return f"HTTPS durable, PID {p.pid}"
        check("Serveur / port",server)
        if sys.platform=="linux":
            try:
                result=self.command([self.python,"-c",
                    "from double_miroir.sandboxd.isolation import generated_code_execution_status as s; print(s()['status'])"],
                    env={**self.env(),"DM_EXEC_BACKEND":"bubblewrap"},timeout=15)
                rows.append(("Isolation Linux","OK" if result=="available" else "LIMITÉ",
                             "Bubblewrap vérifié" if result=="available" else "Installer bubblewrap et util-linux ; le noyau doit autoriser les namespaces. Aucun fallback dangereux."))
            except InstallError as exc:
                rows.append(("Isolation Linux","ERREUR",str(exc)))
        else:
            rows.append(("Isolation","LIMITÉ","Exécution de code généré indisponible nativement ; chat et outils de fichiers actifs."))
        rows.append(("OCR local","OK" if shutil.which("tesseract") else "LIMITÉ",
                     "Tesseract détecté" if shutil.which("tesseract") else "Installer Tesseract sur l'OS pour l'OCR local."))
        rows.append(("Git","OK" if shutil.which("git") else "LIMITÉ",
                     "Git détecté" if shutil.which("git") else "Git système absent."))
        for record in self.diagnostic_tail()[-12:]:
            rows.append(("Checkpoint",record.get("status",""),json.dumps(record,ensure_ascii=False)))
        return rows

    @staticmethod
    def fail(message):
        raise InstallError(message)

    def uninstall(self, *, purge=False):
        if self.state.get("upgrade"):
            raise InstallError("Mise à niveau interrompue : conserver la sauvegarde et reprendre avant désinstallation.")
        self.stop()
        s=self.state
        db_error=None
        if s["db_mode"]=="docker":
            try:
                self.docker_ready()
                name,volume=self.db_names()
                present=self.volume_exists()
                if self.container_info():
                    self.docker("rm","-f",name)
                if purge and present:
                    self.docker("volume","rm",volume)
            except InstallError as exc:
                db_error=exc
        if s["db_mode"]=="native":
            from native_db import NativeDatabase
            try:
                NativeDatabase(self).uninstall(purge=purge)
            except InstallError as exc:
                db_error=exc
        # No removal of shared Docker image, Docker engine, OS packages,
        # external database or arbitrary files chosen by the user.
        for name in (*RUNTIME_DIRS,"project-stage"):
            self.remove_dir(name)
        if db_error:
            s["installed"]=False;self.save(s)
            raise InstallError("Environnement Python supprimé, nettoyage de la base non confirmé. Données et marqueur conservés ; relancer après réparation. "+str(db_error))
        if purge:
            for name in ("data","logs"):
                self.remove_dir(name)
            self.path(STATE).unlink()
        else:
            s["installed"]=False;self.save(s)
        self.log("Dépendances et environnement privés supprimés. "+
                 ("Données actives supprimées." if purge else "Données et configuration conservées."))
        if any(self.root.glob("backup-*")):
            self.log("Sauvegardes de mise à niveau conservées ; les gérer séparément.")
