"""Double-Miroir graphical installer and service controller (Tk, native UI)."""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import queue
import shutil
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path

from manager_core import Manager, InstallError, WINDOWS, address, browser_url, default_root


def assets():
    if getattr(sys,"frozen",False):
        root=Path(sys._MEIPASS)
        return root/"project.zip",root/("uv.exe" if WINDOWS else "uv")
    # Source invocation uses a bundle built from the checked-out Git revision.
    from prepare_bundle import prepare
    path=Path(tempfile.mkdtemp(prefix="dm-installer-assets-"))
    prepare(path)
    return path/"project.zip",path/("uv.exe" if WINDOWS else "uv")


class Window:
    def __init__(self,root,bundle,uv,pixi,initial_root):
        self.root=root
        self.bundle=bundle
        self.uv=uv
        self.pixi=pixi
        self.busy=False
        self.events=queue.Queue()
        self.buttons=[]
        self.dir=tk.StringVar(value=str(initial_root))
        self.host=tk.StringVar(value="127.0.0.1")
        self.port=tk.StringVar(value="8443")
        self.db=tk.StringVar(value="docker")
        self.dsn=tk.StringVar()
        self.email=tk.StringVar(value="admin@localhost")
        self.password=tk.StringVar()
        self.status=tk.StringVar(value="Prêt")
        self.summary=tk.StringVar(value="Choisir le dossier d’installation.")
        root.title("Double-Miroir | Installation et maintenance")
        root.geometry("900x800")
        root.minsize(720,690)
        root.configure(background="#14241d")
        style=ttk.Style(root)
        style.theme_use("clam")
        style.configure("TFrame",background="#14241d")
        style.configure("TLabelframe",background="#14241d",foreground="#d5ddc8",bordercolor="#55695a")
        style.configure("TLabelframe.Label",background="#14241d",foreground="#d5ddc8",font=("TkDefaultFont",10,"bold"))
        style.configure("TLabel",background="#14241d",foreground="#dce5d2")
        style.configure("Title.TLabel",font=("TkDefaultFont",20,"bold"),foreground="#e5e9d8")
        style.configure("Sub.TLabel",foreground="#aabdac")
        style.configure("TButton",background="#354b3c",foreground="#e1e9d9",padding=7)
        style.map("TButton",background=[("active","#496451"),("disabled","#28382f")],
                  foreground=[("disabled","#88958a")])
        style.configure("Accent.TButton",background="#a6b69b",foreground="#14241d",padding=8)
        style.map("Accent.TButton",background=[("active","#c2cdb5"),("disabled","#4d5c50")])
        style.configure("TEntry",fieldbackground="#22362a",foreground="#e1e9d9",insertcolor="#e1e9d9")
        style.configure("TRadiobutton",background="#14241d",foreground="#dce5d2")
        style.map("TRadiobutton",background=[("active","#263a2d")])
        frame=ttk.Frame(root,padding=18)
        frame.pack(fill="both",expand=True)
        ttk.Label(frame,text="DOUBLE-MIROIR",style="Title.TLabel").pack(anchor="w")
        ttk.Label(frame,text="Gestionnaire local  ·  installation, serveur et diagnostic",style="Sub.TLabel").pack(anchor="w",pady=(0,12))
        install=ttk.LabelFrame(frame,text="01  Installation et configuration",padding=10)
        install.pack(fill="x")
        install.columnconfigure(1,weight=1)
        def entry(label,var,row,show=None):
            ttk.Label(install,text=label).grid(row=row,column=0,sticky="w",pady=4)
            e=ttk.Entry(install,textvariable=var,show=show or "")
            e.grid(row=row,column=1,sticky="ew",pady=4,padx=8)
            return e
        self.dir_entry=entry("Dossier dédié",self.dir,0)
        self.add_button(install,"Parcourir…",self.choose).grid(row=0,column=2)
        entry("Adresse d'écoute",self.host,1)
        entry("Port HTTPS",self.port,2)
        self.add_button(install,"Appliquer adresse / port",self.configure).grid(row=2,column=2)
        modes=ttk.Frame(install)
        modes.grid(row=3,column=1,sticky="w",pady=3)
        ttk.Label(install,text="Base persistante").grid(row=3,column=0,sticky="w")
        self.rb_docker=ttk.Radiobutton(modes,text="Docker",variable=self.db,value="docker",command=self.db_changed)
        self.rb_docker.pack(side="left",padx=(0,8))
        self.rb_native=ttk.Radiobutton(modes,text="Privé sans Docker",variable=self.db,value="native",command=self.db_changed)
        self.rb_native.pack(side="left",padx=(0,8))
        self.rb_external=ttk.Radiobutton(modes,text="Externe",variable=self.db,value="external",command=self.db_changed)
        self.rb_external.pack(side="left")
        self.db_buttons=(self.rb_docker,self.rb_native,self.rb_external)
        self.dsn_entry=entry("URI externe (masquée)",self.dsn,4,show="•")
        self.add_button(install,"Installer Docker / WSL",self.prerequisites).grid(row=4,column=2)
        if not WINDOWS:
            self.add_button(install,"Autoriser accès Docker",self.docker_access).grid(row=3,column=2)
        entry("Email admin initial",self.email,5)
        entry("Mot de passe initial",self.password,6,show="•")
        ttk.Label(install,text="12 caractères min.  ·  jamais réinitialisé par une réparation",style="Sub.TLabel").grid(row=7,column=1,sticky="w",padx=8)
        self.add_button(install,"Installer et démarrer",self.install,accent=True).grid(row=8,column=1,sticky="ew",padx=8,pady=(8,0))
        service=ttk.LabelFrame(frame,text="02  Serveur",padding=10)
        service.pack(fill="x",pady=10)
        ttk.Label(service,textvariable=self.summary,wraplength=790).pack(anchor="w",pady=(0,7))
        bar=ttk.Frame(service);bar.pack(fill="x")
        for label,cb in (("Démarrer",self.start),("Ouvrir le chat",self.open_chat),("Arrêter",self.stop),
                         ("Kill forcé",self.kill),("Redémarrer",self.restart),("Journal",self.open_logs)):
            self.add_button(bar,label,cb).pack(side="left",padx=3)
        maintenance=ttk.LabelFrame(frame,text="03  Maintenance",padding=10)
        maintenance.pack(fill="x")
        bar=ttk.Frame(maintenance);bar.pack(fill="x")
        for label,cb in (("Docteur",self.doctor),("Réparer + démarrer",self.repair),
                         ("Mise à niveau",self.upgrade),
                         ("Désinstaller (garder données)",self.uninstall),("Purge totale…",self.purge)):
            self.add_button(bar,label,cb).pack(side="left",padx=3)
        ttk.Label(frame,textvariable=self.status,style="Sub.TLabel").pack(anchor="w",pady=(10,4))
        logframe=ttk.Frame(frame);logframe.pack(fill="both",expand=True)
        self.log=tk.Text(logframe,height=10,wrap="word",background="#0e1b14",foreground="#dce5d2",
                         relief="flat",font=("TkFixedFont",10),state="disabled")
        scroll=ttk.Scrollbar(logframe,command=self.log.yview);self.log.configure(yscrollcommand=scroll.set)
        self.log.pack(side="left",fill="both",expand=True);scroll.pack(side="right",fill="y")
        self.root.protocol("WM_DELETE_WINDOW",self.close)
        self.dir.trace_add("write",lambda *a: self.read_config() if not self.busy else None)
        self.read_config()
        self.root.after(100,self.poll)

    def add_button(self,parent,label,action,accent=False):
        button=ttk.Button(parent,text=label,command=action,style="Accent.TButton" if accent else "TButton")
        self.buttons.append(button);return button

    def append(self,text):
        self.log.configure(state="normal");self.log.insert("end",str(text)+"\n")
        self.log.see("end");self.log.configure(state="disabled")

    def get_manager(self):
        return Manager(self.dir.get(),bundle=self.bundle,uv=self.uv,pixi=self.pixi,log=lambda s:self.events.put(("log",s)))

    def read_config(self):
        try:
            m=self.get_manager()
            if m.exists:
                s=m.state
                self.host.set(s["host"]);self.port.set(str(s["port"]));self.db.set(s["db_mode"])
                self.dsn.set("")  # Never reload stored credentials into the GUI.
                self.summary.set(("Installation prête" if s["installed"] else "Installation incomplète")+
                    "  ·  "+browser_url(s["host"],s["port"]))
                for b in self.db_buttons:
                    b.state(["!disabled"] if m.can_switch_backend() else ["disabled"])
                # Non-blocking, passive process status on reopening the manager.
                chosen=str(m.root)
                def probe():
                    try:
                        p=m.process()
                        if p is None:
                            text="Serveur arrêté  ·  "+browser_url(s["host"],s["port"])
                        else:
                            m.health()
                            text=f"Serveur HTTPS actif · PID {p.pid} · "+browser_url(s["host"],s["port"])
                    except Exception:
                        text="État incertain · consulter Docteur / journal"
                    self.events.put(("status",(chosen,text)))
                threading.Thread(target=probe,daemon=True).start()
            else:
                self.summary.set("Aucune installation dans ce dossier.")
                for b in self.db_buttons:b.state(["!disabled"])
            self.db_changed()
        except (InstallError,OSError) as exc:
            self.summary.set(str(exc))

    def db_changed(self):
        try:
            enabled=self.db.get()=="external" and self.get_manager().can_switch_backend()
        except InstallError:
            enabled=False
        self.dsn_entry.state(["!disabled"] if enabled else ["disabled"])

    def choose(self):
        path=filedialog.askdirectory(initialdir=str(Path.home()),mustexist=False)
        if path and messagebox.askyesno("Dossier privé","Le dossier contient les clés et données locales. Choisir uniquement un dossier accessible à votre compte et non partagé. Confirmer ?"):
            self.dir.set(path)

    def network_ok(self):
        try:
            host,port=address(self.host.get(),self.port.get())
        except InstallError as exc:
            messagebox.showerror("Adresse invalide",str(exc));return None
        if not ipaddress.ip_address(host).is_loopback:
            if not messagebox.askyesno("Exposition réseau",
                "Cette adresse rend le serveur accessible à d'autres machines. HTTPS local auto-signé, pare-feu non modifié. "
                "N'utiliser que sur un réseau de confiance. Pour le LAN, choisir de préférence l'IP exacte plutôt que toutes les interfaces. Continuer ?"):
                return None
        return host,port

    def run(self,label,fn):
        if self.busy:return
        try:m=self.get_manager()
        except InstallError as exc:
            messagebox.showerror("Erreur",str(exc));return
        self.busy=True;self.status.set(label+"…")
        for b in (*self.buttons,*self.db_buttons):b.state(["disabled"])
        self.dsn_entry.state(["disabled"])
        # Capture the installation root at click time, and prevent it being
        # edited while an operation is running.
        self.root.configure(cursor="watch")
        self.dir_entry.state(["disabled"])
        self.append("\n"+label)
        def worker():
            try:
                with m.operation(label):
                    result=fn(m)
                self.events.put(("done",result))
            except Exception as exc:
                # The core sanitizes command diagnostics; never render an
                # arbitrary exception containing a secret/DSN.
                detail=str(exc) if isinstance(exc,InstallError) else type(exc).__name__
                try:detail=m.redact(detail)
                except Exception:detail=type(exc).__name__
                self.events.put(("error",detail))
        threading.Thread(target=worker,daemon=True).start()

    def poll(self):
        try:
            while True:
                kind,value=self.events.get_nowait()
                if kind=="log":
                    self.append(value);continue
                if kind=="status":
                    try:
                        if not self.busy and str(self.get_manager().root)==value[0]:
                            self.summary.set(value[1])
                    except InstallError:
                        pass
                    continue
                self.busy=False
                self.root.configure(cursor="")
                self.dir_entry.state(["!disabled"])
                for b in self.buttons:b.state(["!disabled"])
                self.read_config()
                if kind=="error":
                    self.status.set("Erreur · consulter Docteur / journal")
                    self.append("ERREUR : "+value)
                    messagebox.showerror("Double-Miroir",value)
                else:
                    self.status.set("Opération terminée")
                    if isinstance(value,str):
                        self.append(value)
                    if isinstance(value,dict) and value.get("url"):
                        self.summary.set("Serveur HTTPS actif  ·  "+value["url"])
                        if value.get("open"):
                            webbrowser.open(value["url"])
        except queue.Empty:pass
        self.root.after(100,self.poll)

    def install(self):
        endpoint=self.network_ok()
        if endpoint is None:return
        host,port=endpoint
        db,dsn,email,pwd=self.db.get(),self.dsn.get(),self.email.get(),self.password.get()
        try:
            manager=self.get_manager()
            existing=manager.exists
            switchable=manager.can_switch_backend()
        except InstallError as exc:
            messagebox.showerror("Erreur",str(exc));return
        if db in {"docker","native"} and (not existing or switchable) and len(pwd)<12:
            messagebox.showerror("Compte initial","Mot de passe de 12 caractères minimum.");return
        if db=="external" and (not existing or switchable) and not messagebox.askyesno("Base externe",
            "Les migrations seront appliquées à cette base PostgreSQL. Utiliser une base dédiée à Double-Miroir. "
            "Les données existantes ne seront pas supprimées, mais la base sera modifiée. Confirmer ?"):
            return
        system_install=False
        fallback=False
        if db=="docker":
            system_install=self.docker_consent()
            if system_install is None:return
            if switchable:
                fallback=messagebox.askyesno("Secours automatique",
                    "Si Docker ne peut pas être utilisé AVANT toute création de données, installer PostgreSQL 16 privé via Pixi/conda-forge, sans Docker ni privilèges système ?")
        self.password.set("");self.dsn.set("")
        def job(m):
            with m.lock(create=True):
                m.initialize(host,port,db,dsn,allow_network=True)
                m.install(email=email,password=pwd,allow_docker_install=system_install,
                          allow_native_fallback=fallback)
                return {"url":m.start(),"open":True}
        self.run("Installer et démarrer",job)

    def configure(self):
        endpoint=self.network_ok()
        if endpoint is None:return
        host,port=endpoint
        def job(m):
            with m.lock():m.configure(host,port,allow_network=True)
        self.run("Enregistrer adresse et port",job)

    def start(self):
        def job(m):
            with m.lock():return {"url":m.start()}
        self.run("Démarrage",job)

    def open_chat(self):
        def job(m):
            with m.lock():
                if not m.process():raise InstallError("Le serveur n'est pas démarré.")
                m.health()
                return {"url":browser_url(m.state["host"],m.state["port"]),"open":True}
        self.run("Ouvrir le chat",job)

    def stop(self):
        def job(m):
            with m.lock():m.stop()
        self.run("Arrêt gracieux",job)

    def kill(self):
        if not messagebox.askyesno("Kill forcé","Interrompre le serveur géré et ses enfants ? Une inférence ou une écriture en cours peut être interrompue."):
            return
        def job(m):
            with m.lock():m.stop(force=True)
        self.run("Kill serveur",job)

    def restart(self):
        def job(m):
            with m.lock():m.stop();return {"url":m.start()}
        self.run("Redémarrage",job)

    def doctor(self):
        def job(m):
            for name,status,detail in m.doctor():
                m.log(f"[{status}] {name} : {detail}")
        self.run("Docteur · diagnostic sans modification",job)

    def repair(self):
        if not messagebox.askyesno("Réparation","Arrêter le serveur, restaurer le code du paquet, recréer le venv, contrôler PostgreSQL, appliquer les migrations et relancer ? Données et comptes conservés."):
            return
        try:m=self.get_manager();mode=m.state["db_mode"]
        except InstallError as exc:
            messagebox.showerror("Erreur",str(exc));return
        system_install=self.docker_consent() if mode=="docker" else False
        if system_install is None:return
        email,pwd=self.email.get(),self.password.get();self.password.set("")
        def job(m):
            with m.lock():
                m.stop()
                m.install(email=email,password=pwd,rebuild=True,allow_docker_install=system_install)
                return {"url":m.start()}
        self.run("Réparer",job)

    def upgrade(self):
        if not messagebox.askyesno("Mise à niveau", "Arrêter le serveur, sauvegarder la base et les données privées, puis installer ce paquet ? La sauvegarde contient des secrets et reste sur disque. Une base externe doit être dédiée et sans autre écrivain."):
            return
        def job(m):
            with m.lock():
                m.stop()
                m.upgrade()
                return {"url":m.start()}
        self.run("Mise à niveau",job)

    def uninstall(self):
        if not messagebox.askyesno("Désinstallation","Arrêter le serveur et supprimer le code, les environnements privés (Python et PostgreSQL), leurs caches et le conteneur géré ? Les données et clés sont conservées. Docker et les composants système partagés restent installés."):
            return
        def job(m):
            with m.lock():m.uninstall()
        self.run("Désinstaller",job)

    def purge(self):
        from tkinter import simpledialog
        if simpledialog.askstring("Purge irréversible","Supprimer également les données locales et le cluster/volume PostgreSQL géré ? La base externe ne sera jamais supprimée.\nTaper EFFACER pour confirmer.")!="EFFACER":
            return
        def job(m):
            with m.lock():m.uninstall(purge=True)
        self.run("Purge totale",job)

    def docker_consent(self):
        details=("Installer Docker Desktop via WinGet et préparer WSL2. UAC, conditions de licence et redémarrage peuvent être nécessaires."
                 if WINDOWS else "Installer le paquet Docker signé de la distribution et démarrer son service local. Une demande sudo/polkit peut apparaître.")
        return messagebox.askyesnocancel("Autorisation prérequis Docker",
            details+"\n\nOui : autoriser ces modifications système si nécessaires.\nNon : utiliser uniquement un Docker déjà opérationnel.\nAnnuler : abandonner l'opération.\nLes composants système partagés ne seront pas supprimés à la désinstallation.")

    def prerequisites(self):
        if self.docker_consent() is not True:
            return
        from prerequisites import ensure_docker
        def job(m):
            with m.lock(create=True):
                ensure_docker(m,allow_install=True)
        self.run("Installer et vérifier Docker",job)

    def docker_access(self):
        if not messagebox.askyesno("Accès Docker (privilèges élevés)",
            "Ajouter votre compte au groupe docker donne un accès équivalent à root. "
            "Cela ne rend pas le socket public, mais change vos droits système. "
            "Préférer PostgreSQL privé si Docker n'est pas nécessaire. Confirmer l'ajout ?"):
            return
        from prerequisites import grant_linux_docker_access
        def job(m):
            with m.lock(create=True):
                grant_linux_docker_access(m)
        self.run("Autoriser l'accès Docker",job)

    def open_logs(self):
        try:
            path=self.get_manager().path("logs")
            if not path.is_dir():raise InstallError("Aucun journal pour le moment.")
            if WINDOWS:os.startfile(str(path))
            else:
                import subprocess
                subprocess.Popen(["xdg-open",str(path)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        except (InstallError,OSError) as exc:
            messagebox.showerror("Journal",str(exc))

    def close(self):
        if self.busy:
            messagebox.showinfo("Opération en cours","Attendre la fin de l'opération avant de fermer le gestionnaire.")
            return
        self.root.destroy()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--root",type=Path,default=default_root())
    parser.add_argument("--no-gui",action="store_true",help="Interactive console installation and management")
    parser.add_argument("--smoke-gui",action="store_true",help=argparse.SUPPRESS)
    parser.add_argument("--verify-bundle",type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args()
    bundle,uv=assets()
    pixi=bundle.parent/("pixi.exe" if WINDOWS else "pixi")
    if args.verify_bundle:
        # Packaging witness: the frozen executable can read both payloads.
        from manager_core import safe_extract,file_hash
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            safe_extract(bundle,Path(tmp)/"source")
        manager=Manager(args.verify_bundle.parent,bundle=bundle,uv=uv,pixi=pixi)
        result=manager.command([uv,"--version"],timeout=20)
        postgres=manager.command([pixi,"--version"],timeout=20)
        args.verify_bundle.write_text(json.dumps({"archive_sha256":file_hash(bundle),"uv":result,"pixi":postgres}),encoding="utf-8")
        return
    try:
        if args.no_gui:
            from console_manager import menu
            return menu(Manager(args.root,bundle=bundle,uv=uv,pixi=pixi,log=print))
        global tk, filedialog, messagebox, ttk
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk
        root=tk.Tk()
        Window(root,bundle,uv,pixi,args.root)
        if args.smoke_gui:
            root.update_idletasks();root.after(200,root.destroy)
        root.mainloop()
    finally:
        if not getattr(sys,"frozen",False):
            shutil.rmtree(bundle.parent,ignore_errors=True)


if __name__=="__main__":
    raise SystemExit(main())
