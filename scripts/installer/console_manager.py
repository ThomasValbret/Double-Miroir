"""Headless install/maintenance menu. No Tk or webbrowser import."""
from __future__ import annotations

import getpass
import json
import subprocess
import sys
from pathlib import Path

from manager_core import InstallError, address, browser_url, external_dlls


HELP="""/install       Installer/configurer la base et démarrer
/start         Démarrer le serveur
/chat          Ouvrir le TUI authentifié (sans navigateur)
/config        Adresse et port, serveur arrêté
/doctor        Diagnostic et derniers checkpoints
/repair        Restaurer le runtime et relancer
/upgrade       Sauvegarder puis mettre à niveau avec ce paquet
/docker        Installer/démarrer Docker avec consentement
/docker-access Autoriser le groupe Docker (Linux, équivalent root)
/stop          Arrêt gracieux
/kill          Arrêt forcé (confirmation)
/uninstall     Supprimer les environnements, garder données
/purge         Supprimer aussi données locales (EFFACER)
/help /quit"""


def yes(prompt):
    return input(prompt+" [OUI/non] : ").strip()=="OUI"


def install(m,repair=False):
    existing=m.exists
    if repair and not existing:
        raise InstallError("Aucune installation à réparer.")
    s=m.state if existing else {}
    if existing:
        host,port=s["host"],s["port"]
    else:
        host,port=address(input("Adresse [127.0.0.1] : ") or "127.0.0.1",
                          input("Port [8443] : ") or "8443")
    import ipaddress
    if not ipaddress.ip_address(host).is_loopback and not yes("Exposer le serveur sur le réseau ?"):
        return
    mode=s.get("db_mode","docker")
    if not repair and m.can_switch_backend():
        mode=input("Base docker / native / external ["+mode+"] : ").strip() or mode
    dsn=""
    if mode=="external" and (not existing or m.can_switch_backend()):
        if not yes("Confirmer une base dédiée, migrations autorisées ?"):return
        dsn=getpass.getpass("URI PostgreSQL (masquée, vide pour conserver celle déjà configurée) : ")
    allow_docker=mode=="docker" and yes("Autoriser installation Docker/WSL et modifications système ?")
    fallback=mode=="docker" and m.can_switch_backend() and yes("Secours PostgreSQL privé avant persistance si Docker échoue ?")
    email=input("Email admin initial [admin@localhost] : ").strip() or "admin@localhost"
    password=getpass.getpass("Mot de passe initial (vide si compte déjà créé) : ")
    if not existing and mode in {"docker","native"} and len(password)<12:
        raise InstallError("Mot de passe initial : 12 caractères minimum.")
    with m.lock(create=not existing):
        with m.operation("repair" if repair else "install"):
            m.initialize(host,port,mode,dsn,allow_network=True)
            m.checkpoint("installation.initialized","ok")
            if repair:m.stop()
            m.install(email=email,password=password,rebuild=repair,
                      allow_docker_install=allow_docker,allow_native_fallback=fallback)
            print(m.start())


def chat(m):
    if not m.exists:raise InstallError("Installer le serveur avec /install.")
    with m.lock():
        with m.operation("start"):
            url=m.start()
    # Do not hold the installer lock for the interactive client. It talks
    # to the same API as the SPA. Never pass DB or provider secrets to it.
    with external_dlls():
        code=subprocess.call([str(m.python),"-m","double_miroir.cli","tui",
                   "--url",url,"--ca",str(m.cert)],cwd=m.path("project"),env=m.env())
    if code:raise InstallError(f"TUI terminé avec code {code}.")


def menu(m):
    m.interactive_system=True
    print("DOUBLE-MIROIR | Gestionnaire texte\n"+str(m.root)+"\n"+HELP)
    while True:
        try:
            cmd=input("\nDM-install> ").strip()
            if cmd in {"/quit","/exit"}:return 0
            if not cmd:continue
            if cmd=="/help":print(HELP);continue
            if cmd=="/install":install(m);continue
            if cmd=="/repair":
                if yes("Reconstruire les environnements privés et redémarrer, garder les données ?"):install(m,True)
                continue
            if cmd=="/upgrade":
                if yes("Arrêter, sauvegarder la base et les données privées, puis mettre à niveau avec ce paquet ? La sauvegarde reste sur disque. Base externe dédiée sans autre écrivain ?"):
                    with m.lock():
                        with m.operation("upgrade"):
                            m.stop()
                            print("Sauvegarde : "+m.upgrade())
                            print(m.start())
                continue
            if cmd=="/chat":chat(m);continue
            if cmd=="/doctor":
                for name,status,detail in m.doctor():print(f"[{status}] {name}: {detail}")
                continue
            if cmd in {"/docker","/docker-access"}:
                from prerequisites import ensure_docker,grant_linux_docker_access
                if yes("Autoriser modification système"+(" et droits équivalents root" if cmd=="/docker-access" else "")+" ?"):
                    # Before install, use a temporary working directory instead of
                    # creating state with a fictitious database choice.
                    with m.lock(create=True):
                        with m.operation(cmd[1:]):
                            if cmd=="/docker":ensure_docker(m,allow_install=True)
                            else:grant_linux_docker_access(m)
                continue
            if cmd not in {"/start","/stop","/kill","/config","/uninstall","/purge"}:
                print("Commande inconnue. /help");continue
            if cmd=="/kill" and not yes("Interrompre le serveur géré et ses enfants ?"):continue
            if cmd=="/uninstall" and not yes("Supprimer les environnements privés, garder les données ?"):continue
            if cmd=="/purge" and input("Purge irréversible des données locales : taper EFFACER : ")!="EFFACER":continue
            with m.lock():
                with m.operation(cmd[1:]):
                    if cmd=="/start":print(m.start())
                    elif cmd=="/stop":m.stop()
                    elif cmd=="/kill":m.stop(force=True)
                    elif cmd=="/uninstall":m.uninstall()
                    elif cmd=="/purge":m.uninstall(purge=True)
                    elif cmd=="/config":
                        s=m.state
                        host,port=address(input("Adresse ["+s["host"]+"] : ") or s["host"],
                                          input("Port ["+str(s["port"])+"] : ") or str(s["port"]))
                        import ipaddress
                        if ipaddress.ip_address(host).is_loopback or yes("Exposer sur le réseau ?"):
                            m.configure(host,port,allow_network=True)
        except (KeyboardInterrupt,EOFError):
            print("\nSortie du gestionnaire. Aucun arrêt automatique.")
            return 0
        except (InstallError,OSError,ValueError,subprocess.SubprocessError) as exc:
            print("ERREUR : "+(m.redact(str(exc)) if isinstance(exc,InstallError) else type(exc).__name__))
            print("Étape : "+m.current_stage+" ; /doctor, logs/diagnostics.jsonl.")
