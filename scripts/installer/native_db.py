"""Private PostgreSQL 16 from conda-forge, no daemon/VM/admin dependencies.

The cluster and its identity are durable; the Pixi environment is disposable.
A missing or mismatched cluster is never replaced with an empty database.
"""
from __future__ import annotations

import json
import os
import platform
import re
import socket
import time
from pathlib import Path

import psutil

from manager_core import InstallError, WINDOWS, linked, clean_env, grant_windows_current_user

MAJOR="16"
TOOLS=("postgres","pg_ctl","initdb","pg_controldata","pg_dump","pg_restore")


def subdir():
    arch=platform.machine().lower()
    if WINDOWS and arch in {"amd64","x86_64"}:
        return "win-64"
    if not WINDOWS and arch in {"aarch64","arm64"}:
        return "linux-aarch64"
    if not WINDOWS and arch in {"amd64","x86_64"}:
        return "linux-64"
    raise InstallError("Plateforme PostgreSQL privé non prise en charge.")


def validate_native_root(root):
    # PostgreSQL 16 on Windows uses narrow paths during initdb/bootstrap.
    # An ASCII root also covers its binary, share, password and data paths.
    # Refuse before provisioning or recording cluster intent; never change
    # encoding, create an alias/junction, or relocate an existing cluster.
    if WINDOWS and not str(Path(root).resolve()).isascii():
        raise InstallError(
            "PostgreSQL privé Windows : choisir un dossier dont le chemin complet "
            "est ASCII (espaces autorisés), ou utiliser PostgreSQL externe/Docker. "
            "Aucune initialisation de cluster effectuée.")


def manifest():
    return ('[workspace]\nname = "double-miroir-postgres"\n'
            'channels = ["https://conda.anaconda.org/conda-forge"]\n'
            f'platforms = ["{subdir()}"]\n\n[dependencies]\npostgresql = "{MAJOR}.*"\n')


class NativeDatabase:
    def __init__(self,m):
        self.m=m

    @property
    def spec(self):
        return self.m.path("pg-runtime")

    @property
    def cluster(self):
        return self.m.path("pg-data")

    @property
    def prefix(self):
        return self.spec/".pixi"/"envs"/"default"

    def exe(self,name):
        if name not in TOOLS:
            raise InstallError("Outil PostgreSQL non autorisé.")
        path=self.prefix/("Library/bin" if WINDOWS else "bin")/(name+(".exe" if WINDOWS else ""))
        if not path.is_file():
            raise InstallError("Runtime PostgreSQL privé incomplet : "+name)
        return path

    def env(self):
        env=self.m.env()
        env["LC_ALL"]="C"
        env["LANG"]="C"
        # This instance only accepts loopback SCRAM. libpq defaults to
        # gssencmode=prefer, which can launch MIT Kerberos ccapiserver.exe
        # on Windows even though the server does not use Kerberos. Its
        # surviving DLL handles prevent removal of the private Pixi prefix.
        env["PGGSSENCMODE"]="disable"
        env["PIXI_CACHE_DIR"]=str(self.m.path("pg-cache"))
        env["RATTLER_CACHE_DIR"]=str(self.m.path("pg-cache"))
        env["PIXI_HOME"]=str(self.m.path("pg-home"))
        env["PIXI_NO_CONFIG"]="true"
        env["XDG_CACHE_HOME"]=str(self.m.path("pg-cache"))
        # Explicit DLL search path for a non-activated Conda environment.
        if WINDOWS:
            dirs=[self.prefix/"Library/bin",self.prefix/"Scripts",self.prefix]
        else:
            dirs=[self.prefix/"bin"]
        env["PATH"]=os.pathsep.join([str(p) for p in dirs]+[env.get("PATH","")])
        return env

    def run(self,name,*args,timeout=60,sensitive=False):
        kwargs=dict(env=self.env(),timeout=timeout,sensitive=sensitive)
        if name=="pg_ctl" and args and args[0]=="start":
            kwargs["spawns_daemon"]=True
        return self.m.command([self.exe(name),*args],**kwargs)

    def runtime_ok(self):
        for name in TOOLS:
            result=self.run(name,"--version",timeout=15)
            if not re.search(r"\(PostgreSQL\)\s+"+MAJOR+r"\.",result):
                raise InstallError("Version PostgreSQL privée incompatible.")
        return True

    def provision(self,rebuild=False):
        validate_native_root(self.m.root)
        # Never destroy the environment of a running PostgreSQL process.
        if rebuild:
            self.stop()
            self.m.remove_dir("pg-runtime")
            self.m.remove_dir("pg-cache")
            self.m.remove_dir("pg-home")
        # Python's Windows mode=0700 can grant access through Administrators
        # only. initdb/postgres run with a restricted token, so add the
        # current SID explicitly to our installation and runtime directories.
        grant_windows_current_user(self.m.root, self.m.command)
        if self.spec.is_dir():
            grant_windows_current_user(self.spec, self.m.command)
        try:
            return self.runtime_ok()
        except InstallError:
            pass
        if not self.m.pixi or not Path(self.m.pixi).is_file():
            raise InstallError("Pixi intégré manquant : utiliser un paquet récent, ou une base PostgreSQL externe.")
        self.spec.mkdir(mode=0o700,exist_ok=True)
        grant_windows_current_user(self.spec, self.m.command)
        path=self.spec/"pixi.toml"
        if linked(path):
            raise InstallError("Manifest PostgreSQL lié : refus.")
        wanted=manifest()
        if path.exists() and path.read_text(encoding="utf-8")!=wanted:
            raise InstallError("Manifest PostgreSQL modifié : réparer avec le paquet officiel.")
        path.write_text(wanted,encoding="utf-8")
        args=[self.m.pixi,"install","--manifest-path",path]
        if (self.spec/"pixi.lock").is_file():
            args.append("--locked")
        self.m.log("Téléchargement de PostgreSQL 16 et bibliothèques privées depuis conda-forge.")
        self.m.command(args,env=self.env(),timeout=1200)
        return self.runtime_ok()

    def system_id(self):
        if not self.cluster.is_dir() or linked(self.cluster/"PG_VERSION"):
            raise InstallError("Cluster PostgreSQL privé absent ou non sûr.")
        try:
            version=(self.cluster/"PG_VERSION").read_text(encoding="ascii").strip()
        except OSError as exc:
            raise InstallError("Cluster PostgreSQL incomplet ; restaurer les données, ne pas réinitialiser.") from exc
        if version!=MAJOR:
            raise InstallError("Version majeure du cluster différente ; migration explicite requise.")
        out=self.run("pg_controldata",self.cluster,timeout=20)
        match=re.search(r"Database system identifier:\s+([0-9]+)",out)
        if not match:
            raise InstallError("Identité PostgreSQL non vérifiable.")
        return match.group(1)

    def verify(self):
        s=self.m.state
        if not s.get("native_system_id") or self.system_id()!=s["native_system_id"]:
            raise InstallError("Identité du cluster différente ou non scellée : aucune mutation.")
        port=s.get("native_port")
        if not isinstance(port,int) or isinstance(port,bool) or not 1<=port<=65535:
            raise InstallError("Port de base privé invalide.")
        return s

    def initialize(self):
        validate_native_root(self.m.root)
        s=self.m.state
        if s.get("native_system_id"):
            self.verify()
            return
        if s.get("native_cluster_expected") or self.cluster.exists():
            raise InstallError("Initialisation PostgreSQL antérieure incomplète ou cluster perdu. Aucune réinitialisation automatique ; restaurer la sauvegarde.")
        self.runtime_ok()
        # Persist intent before initdb: a crash cannot be interpreted as a
        # fresh install. A new empty cluster needs a distinct explicit purge.
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port=sock.getsockname()[1]
        s.update(native_cluster_expected=True,native_port=port,db_backend_locked=True)
        self.m.save(s)
        pw=self.m.path("pg-init-password")
        try:
            with os.fdopen(os.open(pw,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w",encoding="ascii") as f:
                f.write(s["db_secret"]+"\n")
            self.run("initdb","-D",self.cluster,"--username=double_miroir",
                     "--pwfile="+str(pw),"--auth=scram-sha-256","--encoding=UTF8",
                     "--no-locale",timeout=180,sensitive=True)
        finally:
            pw.unlink(missing_ok=True)
        conf=self.cluster/"postgresql.conf"
        if linked(conf):
            raise InstallError("Configuration PostgreSQL liée.")
        with conf.open("a",encoding="utf-8") as f:
            f.write("\n# Double-Miroir private cluster\nlisten_addresses = '127.0.0.1'\n"
                    f"port = {port}\npassword_encryption = 'scram-sha-256'\n"
                    "unix_socket_directories = ''\n")
        s=self.m.state;s["native_system_id"]=self.system_id();self.m.save(s)
        self.m.log("Cluster PostgreSQL privé initialisé ; accès IPv4 loopback avec SCRAM.")

    def process(self):
        path=self.cluster/"postmaster.pid"
        if not path.exists():
            return None
        if linked(path):
            raise InstallError("Reçu postmaster lié : refus.")
        try:
            lines=path.read_text(encoding="utf-8").splitlines()
            pid=int(lines[0]);recorded=Path(lines[1]).resolve();started=int(lines[2])
            if pid<=0 or recorded!=self.cluster.resolve():
                raise InstallError("Reçu postmaster incohérent.")
        except (ValueError,IndexError,OSError) as exc:
            raise InstallError("Reçu postmaster illisible.") from exc
        try:
            p=psutil.Process(pid)
            norm=lambda x: os.path.normcase(os.path.normpath(str(x)))
            actual=p.cmdline()
            if (norm(p.exe())!=norm(self.exe("postgres")) or
                    abs(p.create_time()-started)>15 or
                    "-D" not in actual or norm(actual[actual.index("-D")+1])!=norm(self.cluster)):
                raise InstallError("PID PostgreSQL occupé par un autre processus : aucune terminaison.")
            if p.status()==psutil.STATUS_ZOMBIE:
                return None
            return p
        except (psutil.NoSuchProcess,psutil.ZombieProcess):
            return None
        except (psutil.AccessDenied,IndexError) as exc:
            raise InstallError("Identité du processus PostgreSQL non vérifiable.") from exc

    def dsn(self,start=False):
        if start:
            if not self.m.state.get("native_system_id"):
                self.provision()
                self.initialize()
            else:
                self.provision()
        s=self.verify()
        p=self.process()
        if not p:
            if not start:
                raise InstallError("PostgreSQL privé arrêté.")
            with socket.socket() as sock:
                try:
                    sock.bind(("127.0.0.1",s["native_port"]))
                except OSError as exc:
                    raise InstallError("Port PostgreSQL privé occupé ; aucun processus tiers arrêté.") from exc
            logs=self.m.path("logs");logs.mkdir(mode=0o700,exist_ok=True)
            grant_windows_current_user(logs, self.m.command)
            log=logs/"postgres.log"
            if linked(log):
                raise InstallError("Journal PostgreSQL lié.")
            self.m.log("Démarrage du PostgreSQL privé.")
            self.run("pg_ctl","start","-D",self.cluster,"-l",log,"-w","-t","60",timeout=80)
            if not self.process():
                raise InstallError("PostgreSQL privé non identifiable après démarrage.")
        # Carry the policy to every libpq consumer, including psycopg in
        # the managed server, independently of inherited environment.
        return f"postgresql://double_miroir:{s['db_secret']}@127.0.0.1:{s['native_port']}/postgres?gssencmode=disable"

    def stop(self):
        if not self.cluster.exists():
            if self.m.state.get("native_system_id"):
                raise InstallError("Cluster scellé manquant ; restaurer les données avant réparation.")
            return
        # An incomplete initialization without a postmaster cannot have a
        # running managed server. Don't run pg_ctl on an unsealed directory.
        if not (self.cluster/"postmaster.pid").exists():
            return
        self.verify()
        p=self.process()
        if p is None:
            return
        self.run("pg_ctl","stop","-D",self.cluster,"-m","fast","-w","-t","60",timeout=80)
        if self.process():
            raise InstallError("PostgreSQL privé n'a pas terminé.")
        self.m.log("PostgreSQL privé arrêté.")

    def uninstall(self,purge=False):
        self.stop()
        # Never remove the data directory until the operator explicitly
        # purges it; an incomplete cluster can contain recoverable files.
        for name in ("pg-runtime","pg-cache","pg-home"):
            self.m.remove_dir(name)
        self.m.path("pg-init-password").unlink(missing_ok=True)
        if purge:
            self.m.remove_dir("pg-data")
