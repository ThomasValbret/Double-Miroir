"""Opt-in system Docker provisioning. Fixed, trusted package-manager commands.

Never download a shell script and pipe it into a root shell, elevate the
application, switch Docker context, bypass UAC, or reboot automatically.
"""
from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

from manager_core import InstallError, WINDOWS, clean_env


def docker_executable():
    exe=shutil.which("docker")
    if exe:
        return exe
    if WINDOWS:
        for root in (os.environ.get("ProgramFiles"),os.environ.get("LOCALAPPDATA")):
            if not root:
                continue
            for rel in ("Docker/Docker/resources/bin/docker.exe",
                        "Programs/Docker/Docker/resources/bin/docker.exe"):
                p=Path(root)/rel
                if p.is_file():
                    return str(p)
    return None


def linux_docker_plan():
    """Distribution-signed packages only. No adding repositories or removing alternatives."""
    if Path("/usr/bin/apt-get").is_file():
        return [["/usr/bin/apt-get","update"],
                ["/usr/bin/apt-get","install","-y","--no-remove","docker.io"]]
    if Path("/usr/bin/dnf").is_file():
        # Fedora's native Moby engine package.
        return [["/usr/bin/dnf","install","-y","moby-engine"]]
    if Path("/usr/bin/pacman").is_file():
        # Do not perform a partial sync/update on Arch; use existing indexes.
        return [["/usr/bin/pacman","-S","--needed","--noconfirm","docker"]]
    if Path("/usr/bin/zypper").is_file():
        return [["/usr/bin/zypper","--non-interactive","install","docker"]]
    raise InstallError("Distribution non prise en charge par l'installation automatique Docker. Choisir PostgreSQL privé ou externe.")


def privileged_linux(m, argv, *, timeout=1200):
    """Fixed argv only; password belongs to polkit/sudo, not the manager."""
    if os.geteuid()==0:
        raise InstallError("Lancer Double-Miroir en utilisateur normal, pas en root.")
    sudo="/usr/bin/sudo"
    if Path(sudo).is_file() and getattr(m,"interactive_system",False) and sys.stdin.isatty():
        # Real terminal prompt, not a password passed through the manager.
        import subprocess
        from manager_core import external_dlls
        with external_dlls():
            result=subprocess.run([sudo,*argv],env=clean_env(),timeout=timeout)
        if result.returncode:
            raise InstallError(f"sudo : code {result.returncode} ; opération système non confirmée.")
        return
    if Path(sudo).is_file():
        try:
            m.command([sudo,"-n","true"],timeout=8,sensitive=True)
        except InstallError:
            pass
        else:
            return m.command([sudo,"-n",*argv],timeout=timeout)
    if Path("/usr/bin/pkexec").is_file():
        return m.command(["/usr/bin/pkexec",*argv],timeout=timeout)
    # A real terminal is necessary for an interactive sudo prompt.
    if Path(sudo).is_file():
        for exe,flags in (("/usr/bin/gnome-terminal",["--wait","--"]),
                          ("/usr/bin/konsole",["--nofork","-e"]),
                          ("/usr/bin/xterm",["-e"]),
                          ("/usr/bin/x-terminal-emulator",["-e"])):
            if Path(exe).is_file():
                return m.command([exe,*flags,sudo,*argv],timeout=timeout)
    raise InstallError("Aucune élévation interactive disponible. PostgreSQL privé ne nécessite aucun privilège système.")


def windows_wsl(m):
    """Explicit UAC, no user-controlled argument interpolated into PowerShell."""
    system=Path(os.environ.get("SystemRoot",r"C:\Windows"))/"System32"
    wsl=system/"wsl.exe"
    shell=system/"WindowsPowerShell"/"v1.0"/"powershell.exe"
    if not wsl.is_file() or not shell.is_file():
        raise InstallError("WSL ou PowerShell absent ; utiliser PostgreSQL privé.")
    try:
        m.command([wsl,"--version"],timeout=15,sensitive=True)
        m.command([wsl,"--status"],timeout=15,sensitive=True)
        return
    except InstallError:
        pass
    m.log("Activation/installation WSL : valider la demande UAC de Windows.")
    # No distro installation, no change to default distribution, no reboot.
    code=("$p=Start-Process -FilePath \"$env:SystemRoot\\System32\\wsl.exe\" "
          "-ArgumentList @('--install','--no-distribution') -Verb RunAs -Wait -PassThru; "
          "if ($p.ExitCode -eq 3010) { exit 3010 }; exit $p.ExitCode")
    try:
        m.command([shell,"-NoProfile","-NonInteractive","-Command",code],
                  timeout=1200,sensitive=True)
    except InstallError as exc:
        raise InstallError("Installation WSL non confirmée. Un redémarrage ou l'activation matérielle de la virtualisation peut être nécessaire. PostgreSQL privé reste disponible.") from exc
    try:
        m.command([wsl,"--version"],timeout=15,sensitive=True)
        m.command([wsl,"--status"],timeout=15,sensitive=True)
    except InstallError as exc:
        raise InstallError("WSL installé mais non opérationnel : redémarrer Windows puis relancer, ou choisir PostgreSQL privé.") from exc


def windows_install(m):
    windows_wsl(m)
    winget=shutil.which("winget")
    if not winget:
        alias=Path(os.environ.get("LOCALAPPDATA",""))/"Microsoft/WindowsApps/winget.exe"
        if alias.is_file():
            winget=str(alias)
    if not winget:
        raise InstallError("WinGet (App Installer) absent. Installer Docker manuellement ou choisir PostgreSQL privé.")
    m.log("Installation Docker Desktop via WinGet ; valider UAC et conditions Docker si demandées.")
    m.command([winget,"install","--id","Docker.DockerDesktop","--exact","--source","winget",
               "--silent","--accept-source-agreements","--accept-package-agreements"],
              timeout=1800)
    if not docker_executable():
        raise InstallError("Docker Desktop installé mais CLI introuvable. Rouvrir la session ou choisir PostgreSQL privé.")


def local_context(m):
    """Refuse remote daemon even during the prerequisite assistant."""
    import json
    try:
        host=json.loads(m.docker("context","inspect","--format","{{json .Endpoints.docker.Host}}",timeout=10))
    except (ValueError,TypeError) as exc:
        raise InstallError("Contexte Docker illisible.") from exc
    if not isinstance(host,str) or not host.startswith(("unix://","npipe://")):
        raise InstallError("Contexte Docker distant : aucun changement automatique. Choisir un contexte local ou PostgreSQL privé.")


def ensure_docker(m, *, allow_install=False):
    """Reuse available engine; install/start only with explicit operator consent."""
    try:
        m.docker_ready()
        m.log("Docker local prêt.")
        return
    except InstallError:
        if not allow_install:
            raise
    if not docker_executable():
        if WINDOWS:
            windows_install(m)
        elif sys.platform=="linux":
            for argv in linux_docker_plan():
                m.log("Prérequis système : "+Path(argv[0]).name+" "+ " ".join(argv[1:]))
                privileged_linux(m,argv)
        else:
            raise InstallError("Installation Docker automatique non prise en charge sur cet OS.")
    if not docker_executable():
        raise InstallError("Docker introuvable après installation ; choisir PostgreSQL privé.")
    local_context(m)
    if WINDOWS:
        # Also repair WSL prerequisites when Docker Desktop is already
        # installed but its daemon cannot start. Existing working engines
        # return at the beginning of ensure_docker without this mutation.
        windows_wsl(m)
        # CLI present does not prove that the Linux VM has started.
        try:
            m.docker("desktop","start",timeout=120)
        except InstallError:
            # Older Desktop versions have no desktop CLI; launch the GUI.
            import subprocess
            from manager_core import external_dlls
            roots=[os.environ.get("ProgramFiles"),os.environ.get("LOCALAPPDATA")]
            candidates=[Path(root)/rel for root in roots if root
                        for rel in ("Docker/Docker/Docker Desktop.exe",
                                    "Programs/Docker/Docker/Docker Desktop.exe")]
            desktop=next((p for p in candidates if p.is_file()),None)
            if desktop is None:
                raise InstallError("Démarrage Docker Desktop indisponible. Ouvrir Docker Desktop ou choisir PostgreSQL privé.")
            with external_dlls():
                subprocess.Popen([str(desktop)],env=clean_env(),stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    else:
        if Path("/usr/bin/systemctl").is_file():
            try:
                # Do not enable a new boot service beyond the package's own defaults.
                privileged_linux(m,["/usr/bin/systemctl","start","docker"],timeout=90)
            except InstallError:
                m.log("Service Docker non démarré ; vérification du moteur existant.")
        else:
            m.log("Pas de systemd utilisable ; vérification du moteur existant.")
    deadline=time.monotonic()+(100 if WINDOWS else 20)
    last=None
    while time.monotonic()<deadline:
        try:
            m.docker_ready()
            m.log("Docker Linux local opérationnel.")
            return
        except InstallError as exc:
            last=exc
            time.sleep(2)
    if WINDOWS:
        raise InstallError("Docker non prêt. Accepter les conditions dans Docker Desktop, vérifier WSL2/virtualisation et le mode conteneurs Linux ; redémarrer si demandé. Sinon choisir PostgreSQL privé.") from last
    raise InstallError("Docker non accessible à ce compte. Ne pas lancer le gestionnaire en root ni ouvrir le socket Docker. Utiliser l'option d'accès explicite ou PostgreSQL privé.") from last


def grant_linux_docker_access(m):
    """Separate, explicit opt-in to root-equivalent group membership."""
    if WINDOWS or sys.platform!="linux":
        raise InstallError("Cette opération concerne Linux uniquement.")
    import grp
    import pwd
    uid=os.getuid()
    if uid==0:
        raise InstallError("Ne pas exécuter le gestionnaire en root.")
    try:
        group=grp.getgrnam("docker")
    except KeyError as exc:
        raise InstallError("Groupe docker absent ; installer Docker d'abord.") from exc
    if group.gr_gid in os.getgroups():
        m.log("Le compte possède déjà le groupe docker dans cette session.")
        return
    user=pwd.getpwuid(uid).pw_name
    if not Path("/usr/sbin/usermod").is_file() or user.startswith("-"):
        raise InstallError("usermod indisponible.")
    privileged_linux(m,["/usr/sbin/usermod","-aG","docker","--",user],timeout=90)
    m.log("Accès Docker demandé. Fermer complètement la session utilisateur puis se reconnecter ; aucun changement de permission du socket.")
