"""Interactive text client of the SAME authenticated, durable HTTP harness.

No provider SDK, local inference, automatic effect replay, media rendering,
microphone, browser or speaker. Files are explicit attachments/downloads.
"""
from __future__ import annotations

import base64
import getpass
import hashlib
import json
import mimetypes
import os
import re
import shlex
import ssl
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx

TERMINAL={"run.completed","run.failed","run.cancelled","run.refused",
          "run.output_limited","run.budget_exceeded"}
ACTIVE_CYCLE={"PREPARING","RUNNING","PAUSING","PAUSED","STOPPING"}
LIMIT=100*1024*1024


class TerminalError(RuntimeError):
    pass


def uid(value):
    return str(UUID(str(value)))


def visible(value):
    # Never execute ANSI/OSC/control sequences from model text or filenames.
    return "".join(c if c in "\n\t" or (ord(c)>=32 and not 127<=ord(c)<=159)
                   else "\ufffd" for c in str(value))


def safe_error(value):
    s=visible(value)
    s=re.sub(r"(?i)(https?://|postgres(?:ql)?://)[^\s]+",r"\1[masqué]",s)
    s=re.sub(r"(?i)(bearer\s+|(?:api[_ -]?key|password|token|secret)\s*[:=]\s*)[^\s,;]+",r"\1[masqué]",s)
    s=re.sub(r"\b(?:sk-[A-Za-z0-9_-]+|dm_live_[A-Za-z0-9_-]+)\b","[masqué]",s)
    return s[:500]


class TerminalClient:
    def __init__(self,url,*,ca=None,transport=None,output=print):
        parsed=urlsplit(url)
        if (parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.path not in ("","/") or parsed.query or parsed.fragment):
            raise TerminalError("URL HTTPS de base requise (sans identifiants ni chemin).")
        self.http=httpx.Client(base_url=url.rstrip("/"),verify=ssl.create_default_context(cafile=str(ca) if ca else None),
            transport=transport,trust_env=False,follow_redirects=False,
            timeout=httpx.Timeout(45,connect=10))
        self.output=output
        self.profile=None
        self.thread=None
        self.project=None
        self.selection=None
        self.attachments=[]
        self.run_id=None
        self.cycle_id=None
        self.cursor=0
        self.pending=None  # uncertain POST: never issue another automatically
        self.known_files={}
        self.last_state=None
        self.last_error=None
        self.last_run_id=None

    def say(self,value):
        self.output(visible(value))

    def request(self,method,path,**kwargs):
        try:
            response=self.http.request(method,path,**kwargs)
        except httpx.HTTPError as exc:
            self.last_error=f"{method} {path}: {type(exc).__name__}"
            raise TerminalError(self.last_error+" ; vérifier serveur/TLS/réseau. Aucun nouvel envoi automatique.") from exc
        self.check(response,method,path)
        try:
            return response.json()
        except ValueError as exc:
            raise TerminalError(f"{method} {path}: réponse JSON invalide") from exc

    def check(self,response,method,path):
        if not 200<=response.status_code<300:
            try: body=response.json()
            except ValueError: body={}
            if not isinstance(body,dict):body={}
            # A server error may contain a prompt, credential or document.
            # Only expose bounded structured type and correlation ID by default.
            typ=re.sub(r"[^a-zA-Z0-9_.-]","",str(body.get("type","HTTPError")))[:100]
            rid=re.sub(r"[^a-zA-Z0-9-]","",response.headers.get("X-Request-ID",""))[:80]
            self.last_error=f"{method} {path}: HTTP {response.status_code} {typ}"+(f" requête={rid}" if rid else "")
            if response.status_code==409:
                self.last_error+=" ; révision modifiée, relire avant de recommencer"
            raise TerminalError(self.last_error)

    def login(self,email,password):
        from cryptography.hazmat.primitives import hashes,serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        public=serialization.load_pem_public_key(self.request("GET","/auth/pubkey")["public_key_pem"].encode())
        cipher=public.encrypt(password.encode(),padding.OAEP(
            mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None))
        data=self.request("POST","/auth/login",json={"email":email,
            "password_cipher":base64.urlsafe_b64encode(cipher).decode()})
        self.http.headers["Authorization"]="Bearer "+data["token"]
        self.profile=data["profile"]["id"]
        self.say("Session authentifiée. Les clés et le mot de passe ne sont pas enregistrés par le TUI.")

    def close(self):
        try:
            if self.profile:
                self.request("POST","/auth/logout")
        except TerminalError:
            pass
        self.http.close()

    def require_thread(self):
        if not self.thread:
            raise TerminalError("Choisir /new ou /open ID.")
        return "/conversations/"+self.thread

    def idle(self):
        if self.pending or self.run_id or self.cycle_id:
            raise TerminalError("Tour non résolu : /status, /follow, /cancel ou /recover avant un nouveau tour.")

    def new(self,title="",project=None):
        self.idle()
        data=self.request("POST","/conversations",json={"title":title,"project_id":project})
        self.thread=uid(data["id"]);self.project=data.get("project_id")
        self.attachments=[];self.known_files={}
        self.say("Conversation "+self.thread)
        return self.thread

    def open(self,thread):
        self.idle()
        rows=self.request("GET","/conversations")["conversations"]
        row=next((x for x in rows if x["id"]==uid(thread)),None)
        if not row:
            raise TerminalError("Conversation accessible non trouvée.")
        self.thread=row["id"];self.project=row.get("project_id")
        self.attachments=[];self.known_files={}
        self.history()

    def history(self):
        rows=self.request("GET",self.require_thread()+"/messages")["messages"]
        for row in rows:
            name=(row.get("speaker") or {}).get("name") or row["role"]
            self.say(f"\n[{name}] {row['content']}")
        return rows

    def models(self):
        catalog=self.request("GET","/providers")["providers"]
        connections=self.request("GET","/connections")["connections"]
        # Connections API is actor-scoped; do not use global connection listings.
        self.say(json.dumps({"providers":[{k:p.get(k) for k in ("provider","model","available","capabilities")}
                  for p in catalog],"connections":connections},ensure_ascii=False,indent=2))

    def model(self,provider,model,connection=None,effort="auto"):
        if effort not in {"auto","rapide","approfondi"}:
            raise TerminalError("Effort auto, rapide ou approfondi.")
        self.idle()
        previous=self.selection
        self.selection={"provider":provider,"model":model,"connection_id":uid(connection) if connection and connection!="-" else None,
                        "effort":effort}
        # Server validates the actual connection/model, no inference.
        try:
            self.preferences("thread")
        except Exception:
            self.selection=previous
            raise
        self.say("Modèle sélectionné : "+provider+" / "+model)

    def preferences(self,scope,patch=None):
        if scope not in {"profile","thread","native"}:
            raise TerminalError("Scope profile, thread ou native.")
        path="/settings/chat-preferences" if scope=="profile" else self.require_thread()+"/preferences"
        params={k:v for k,v in (self.selection or {}).items() if v is not None} if scope!="profile" else {}
        data=self.request("GET",path,params=params)
        if patch is not None:
            if not isinstance(patch,dict):
                raise TerminalError("Configuration JSON objet requise.")
            body={"revision":data["revision"],"patch":{} if scope=="native" else patch}
            if scope=="native":
                if not self.selection:raise TerminalError("Sélectionner /model d'abord.")
                body["model_patch"]=patch
            data=self.request("PATCH",path,params=params,json=body)
        self.say(json.dumps(data,ensure_ascii=False,indent=2))
        return data

    def connect(self,kind,label,models,base_url,key):
        row=self.request("POST","/connections",json={"kind":kind,"label":label,
            "models":models,"base_url":base_url,"api_key":key})["connection"]
        self.say("Connexion créée : "+row["id"])
        return row

    def upload(self,path):
        self.idle();self.require_thread()
        p=Path(path).expanduser()
        if not p.is_file() or p.stat().st_size>LIMIT:
            raise TerminalError("Fichier absent ou supérieur à 100 Mio.")
        mime=mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        with p.open("rb") as f:
            row=self.request("POST","/attachments",files={"file":(p.name,f,mime)},
                             data={"project_id":self.project} if self.project else {})
        self.attachments.append(uid(row["id"]))
        self.known_files[row["id"]]=row
        self.say(f"Pièce {row['id']} : {row.get('filename')} ; analyse={row.get('parse_status')}")
        return row

    def files(self):
        self.require_thread()
        artifacts=self.request("GET","/artifacts",params={"conversation_id":self.thread})["artifacts"]
        attachments=self.request("GET","/attachments",params={"project_id":self.project} if self.project else {})["attachments"]
        for row in attachments:
            self.known_files[row["id"]]=row
            self.say(f"Fichier {row['id']} {row.get('filename')} ({row.get('content_type')})")
        for row in artifacts:
            self.say(f"Artefact {row['id']} {row.get('title')} ({row.get('kind')})")
        return {"artifacts":artifacts,"attachments":attachments}

    def download(self,kind,ident,dest):
        ident=uid(ident);p=Path(dest).expanduser()
        if p.exists() or p.is_symlink():raise TerminalError("Destination existante : aucun écrasement.")
        if kind in {"file","artifact"}:
            path=(f"/attachments/{ident}/download" if kind=="file" else
                  f"/artifacts/{ident}/content?download=1")
            with self.http.stream("GET",path) as response:
                if not 200<=response.status_code<300:
                    response.read()
                self.check(response,"GET",path)
                digest=response.headers.get("X-Content-Hash","")
                size=response.headers.get("X-Byte-Size")
                chunks=[];total=0
                for chunk in response.iter_bytes():
                    total+=len(chunk)
                    if total>LIMIT:raise TerminalError("Téléchargement supérieur à 100 Mio.")
                    chunks.append(chunk)
                blob=b"".join(chunks)
                if size is not None and int(size)!=len(blob):raise TerminalError("Taille de fichier incohérente.")
        else:raise TerminalError("Type file ou artifact.")
        if not digest or hashlib.sha256(blob).hexdigest()!=digest:
            raise TerminalError("Empreinte SHA-256 non vérifiée ; aucun fichier écrit.")
        with p.open("xb") as f:f.write(blob)
        self.say(f"Déposé : {p} ({len(blob)} octets, SHA-256 {digest})")
        return p

    def send(self,content,*,wait=True):
        self.idle()
        path=self.require_thread()+"/messages"
        if not self.selection:raise TerminalError("Sélectionner explicitement /model.")
        multi=self.request("GET",self.require_thread()+"/multi-chat") if self.request("GET","/health").get("auth",{}).get("durable") else {"config":None}
        if multi.get("config"):raise TerminalError("Fil multi-chat : utiliser /multichat send.")
        body={**self.selection,"content":content,"attachment_ids":list(self.attachments),
              "idempotency_key":"tui-"+uuid4().hex}
        self.pending={"kind":"run","key":body["idempotency_key"],"body":body,"path":path}
        try:
            data=self.request("POST",path,json=body)
        except TerminalError:
            # Even a timeout after admission may have created a billable run.
            self.say("Admission non confirmée. /recover liste les runs ; aucun POST rejoué.")
            raise
        self.run_id=uid(data["run"]["id"]);self.last_run_id=self.run_id
        self.cursor=0;self.pending=None;self.attachments=[]
        self.say("Run "+self.run_id)
        return self.follow() if wait else self.run_id

    def follow(self):
        if self.cycle_id:return self.follow_cycle()
        if not self.run_id:raise TerminalError("Aucun run suivi.")
        rid=self.run_id
        path=f"/runs/{rid}/events"
        try:
            with self.http.stream("GET",path,params={"cursor":self.cursor,"passive":1}) as response:
                if not 200<=response.status_code<300:
                    response.read()
                self.check(response,"GET",path)
                for line in response.iter_lines():
                    if not line.startswith("data: "):continue
                    event=json.loads(line[6:]);seq=int(event["seq"])
                    if event["run_id"]!=rid:raise TerminalError("Flux d'un autre run.")
                    if seq<=self.cursor:continue
                    self.cursor=seq
                    kind=event["event_type"];payload=event.get("payload") or {}
                    self.last_state=event.get("state")
                    if kind=="message.token":
                        text=visible(payload.get("text",""))
                        if self.output is print:
                            print(text,end="",flush=True)
                        else:
                            self.output(text)
                    elif kind=="tool.observation":
                        self.say(f"[outil {payload.get('tool')} · ok={payload.get('ok')}]")
                    elif kind in {"run.context_authority_denied","run.provider_error","run.executor_error"}:
                        value=str(payload.get("reason") or payload.get("error") or "")
                        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}",value):value="voir /inspect"
                        self.say(f"[{kind} · {value}]")
                    if kind in TERMINAL:
                        self.say(f"\n[{kind} · {rid} · seq {seq}]")
                        self.run_id=None
                        return self.request("GET",f"/runs/{rid}")
        except (httpx.HTTPError,ValueError) as exc:
            raise TerminalError(f"Flux interrompu ({type(exc).__name__}), run={rid}, curseur={self.cursor}. /follow reprend la lecture sans relancer.") from exc
        raise TerminalError(f"Flux clos sans reçu terminal, run={rid}, curseur={self.cursor}. /follow ou /status.")

    def recover(self):
        # Read-only: do not infer which command committed if several messages exist.
        rows=self.request("GET",self.require_thread()+"/messages")["messages"]
        for row in rows:
            if row.get("run_id"):self.say(f"{row['id']} run={row['run_id']} état={row.get('run_state')} rôle={row['role']}")
        if self.pending:
            if self.pending["kind"]=="cycle":
                self.say(json.dumps(self.request("GET",self.require_thread()+"/multi-chat/cycles"),ensure_ascii=False,indent=2))
                self.say("Cycle incertain : "+self.pending["key"]+" ; /multichat adopt ID ou /discard-pending.")
            else:
                self.say("Commande incertaine : "+str(self.pending["key"])+" ; /adopt RUN ou /discard-pending après vérification.")
        return rows

    def adopt(self,rid):
        if self.cycle_id or (self.pending and self.pending["kind"]!="run"):
            raise TerminalError("Un cycle doit être résolu d'abord.")
        rid=uid(rid)
        row=self.request("GET",f"/runs/{rid}")
        if row["conversation_id"]!=self.thread:raise TerminalError("Run hors conversation.")
        self.run_id=rid;self.last_run_id=rid;self.cursor=0;self.pending=None
        return row

    def status(self):
        if self.run_id:
            row=self.request("GET",f"/runs/{self.run_id}/inspect")
            self.say(json.dumps(row,ensure_ascii=False,indent=2))
        elif self.cycle_id:
            self.say(json.dumps(self.request("GET",self.require_thread()+"/multi-chat/cycles/"+self.cycle_id),ensure_ascii=False,indent=2))
        else:
            self.say(f"Conversation={self.thread} · modèle={self.selection} · pièces={self.attachments} · erreur={self.last_error}")
        if self.pending:self.say("Admission incertaine : "+str(self.pending["key"]))

    def guided_multi(self,ask):
        """Interactive creation/edit without a JSON file."""
        self.idle()
        current=self.request("GET",self.require_thread()+"/multi-chat")
        existing=current.get("config")
        previous=(existing or {}).get("participants",[])
        self.models()
        n=int(ask("Nombre de participants [2-5] : "))
        if not 2<=n<=5:raise TerminalError("Deux à cinq participants requis.")
        colors=["#315d86","#80512f","#427a55","#855c8d","#b08d35"]
        participants=[]
        for i in range(n):
            self.say(f"Participant {i+1}")
            old=previous[i] if i<len(previous) else {}
            name=ask("Nom ["+str(old.get("name",f"Participant {i+1}"))+"] : ").strip() or old.get("name",f"Participant {i+1}")
            provider=ask("Provider ["+str(old.get("provider",""))+"] : ").strip() or old.get("provider","")
            model=ask("Modèle exact ["+str(old.get("model",""))+"] : ").strip() or old.get("model","")
            conn=ask("UUID connexion (vide=conserver, -=aucune) : ").strip()
            conn_id=None if conn=="-" else uid(conn) if conn else old.get("connection_id")
            effort=ask("Effort [auto/rapide/approfondi] : ").strip() or old.get("effort","auto")
            ceiling=ask("Plafond de sortie (vide=conserver) : ").strip() or str(old.get("max_output_tokens","auto"))
            budget=float(ask("Budget individuel USD : ").strip() or str(old.get("max_cost_usd",1)))
            system=ask("Prompt système (vide=conserver, -=défaut) : ")
            settings=dict(old.get("settings") or {})
            if system:settings["system_prompt"]=None if system=="-" else system
            transport_unchanged=(provider,model,conn_id)==(old.get("provider"),old.get("model"),old.get("connection_id"))
            participants.append({"id":old.get("id") or str(uuid4()),"name":name,"color":colors[i],
                "provider":provider,"model":model,"connection_id":conn_id,
                "effort":effort,"max_output_tokens":ceiling if ceiling=="auto" else int(ceiling),
                "max_cost_usd":budget,"settings":settings,
                "native_settings":old.get("native_settings",{}) if transport_unchanged else {}})
        indexes=[int(x)-1 for x in ask("Ordre (ex. 1 2 1, jusqu'à 7 interventions) : ").split()]
        if not 1<=len(indexes)<=7 or any(i<0 or i>=n for i in indexes):
            raise TerminalError("Ordre invalide.")
        mode=ask("Mémoire [fresh/shared/provider/biography] : ").strip() or "fresh"
        config={"participants":participants,"order":[participants[i]["id"] for i in indexes],"memory":mode}
        if existing and ask("Remplacer la configuration pour les prochains cycles ? OUI : ")!="OUI":return
        # Use the revision originally displayed, not a fresh read that could
        # silently overwrite another client's edit while the wizard was open.
        row=self.request("PATCH",self.require_thread()+"/multi-chat",
                         json={"revision":current["revision"],"config":config})
        self.say(json.dumps(row,ensure_ascii=False,indent=2))
        return row

    def multi_config(self,config=None):
        path=self.require_thread()+"/multi-chat"
        row=self.request("GET",path)
        if config is not None:
            self.idle()
            row=self.request("PATCH",path,json={"revision":row["revision"],"config":config})
        self.say(json.dumps(row,ensure_ascii=False,indent=2));return row

    def multi_send(self,content,budget,*,transcript=False,memory=False,sources=None,source_consent=False):
        self.idle()
        if self.attachments:raise TerminalError("Le multi-chat ne prend pas les pièces directes ; utiliser des sources de projet explicitement autorisées.")
        path=self.require_thread()+"/multi-chat"
        cfg=self.request("GET",path)
        cid=str(uuid4())
        body={"cycle_id":cid,"config_revision":cfg["revision"],"content":content,"max_cost_usd":budget,
              "consent_share_transcript":transcript,"consent_share_memory":memory,
              "source_ids":sources or [],"consent_share_sources":source_consent}
        self.pending={"kind":"cycle","key":cid,"path":path+"/cycles","body":body}
        row=self.request("POST",path+"/cycles",json=body)
        self.cycle_id=uid(row["id"]);self.pending=None
        return self.follow_cycle()

    def follow_cycle(self):
        cid=self.cycle_id
        path=self.require_thread()+"/multi-chat/cycles/"+cid
        last=None
        deadline=time.monotonic()+660
        while time.monotonic()<deadline:
            row=self.request("GET",path)
            state=(row["status"],row.get("cursor"))
            if state!=last:
                self.say(f"[cycle {cid} · {state}]");last=state
            if row["status"]=="PAUSED":return row
            if row["status"] not in ACTIVE_CYCLE:
                self.cycle_id=None
                self.history();return row
            time.sleep(.5)
        raise TerminalError("Cycle non terminé ; /follow ou /status.")

    def multi_action(self,action,intervention=None):
        if not self.cycle_id:raise TerminalError("Aucun cycle adopté.")
        path=self.require_thread()+"/multi-chat/cycles/"+self.cycle_id
        row=self.request("GET",path)
        body={"revision":row["revision"],"action":action}
        if intervention is not None:body["intervention"]=intervention
        return self.request("POST",path,json=body)

    def command(self,line,*,ask=input,secret=getpass.getpass):
        if not line.startswith("/"):return self.send(line)
        # JSON and paths use explicit filenames; shlex posix quoting is documented.
        args=shlex.split(line)
        cmd=args.pop(0)
        if cmd=="/help":
            self.say(HELP)
        elif cmd=="/new":self.new(" ".join(args))
        elif cmd=="/open":self.open(args[0])
        elif cmd=="/threads":self.say(json.dumps(self.request("GET","/conversations"),ensure_ascii=False,indent=2))
        elif cmd=="/projects":self.say(json.dumps(self.request("GET","/projects"),ensure_ascii=False,indent=2))
        elif cmd=="/project":self.new(" ".join(args[1:]),uid(args[0]))
        elif cmd=="/history":self.history()
        elif cmd=="/model":
            if not args:self.models()
            else:self.model(*args)
        elif cmd=="/config":
            scope=args[0] if args else "thread"
            if scope=="ceiling":
                self.idle()
                val=args[1] if len(args)>1 else ask("Plafond de génération (auto, inherit ou entier) : ")
                self.say(json.dumps(self.request("PATCH",self.require_thread(),json={
                    "generation_ceiling":val}),ensure_ascii=False,indent=2))
            elif len(args)>1 and args[1]=="set":
                self.idle()
                key=args[2]
                raw=" ".join(args[3:]) if len(args)>3 else ask("Valeur JSON : ")
                self.preferences(scope,{key:json.loads(raw)})
            elif len(args)>1 and args[1]=="edit":
                self.idle()
                self.say("Objet JSON (seules les propriétés à modifier) :")
                self.preferences(scope,json.loads(ask("")))
            else:
                self.preferences(scope,json.loads(Path(args[1]).read_text(encoding="utf-8")) if len(args)>1 else None)
        elif cmd=="/connect":
            kind,label,models,endpoint=args
            self.connect(kind,label,models.split(","),"" if endpoint=="-" else endpoint,secret("Clé API : "))
        elif cmd=="/attach":self.upload(args[0])
        elif cmd=="/files":self.files()
        elif cmd=="/download":self.download(*args)
        elif cmd=="/status":self.status()
        elif cmd=="/doctor":
            self.say(json.dumps({"health":self.request("GET","/health"),
                "isolation":self.request("GET","/isolation"),
                "active_run":self.run_id,"last_run":self.last_run_id,
                "cursor":self.cursor,"last_error":self.last_error},ensure_ascii=False,indent=2))
            if self.last_run_id:
                self.say(json.dumps(self.request("GET",f"/runs/{self.last_run_id}/inspect"),ensure_ascii=False,indent=2))
        elif cmd=="/follow":self.follow()
        elif cmd=="/recover":self.recover()
        elif cmd=="/adopt":self.adopt(args[0])
        elif cmd=="/discard-pending":
            if self.pending and ask("Confirmer après vérification du serveur (OUI) : ")=="OUI":self.pending=None
        elif cmd=="/cancel":
            if self.cycle_id:self.multi_action("stop")
            elif self.run_id:self.request("POST",f"/runs/{self.run_id}/cancel")
            else:raise TerminalError("Aucun run/cycle.")
        elif cmd=="/inspect":
            ident=uid(args[0]) if args else self.last_run_id
            if not ident:raise TerminalError("Aucun run ; /inspect ID.")
            self.say(json.dumps(self.request("GET",f"/runs/{ident}/inspect"),ensure_ascii=False,indent=2))
        elif cmd=="/exec":
            self.idle()
            ident=uid(args[0])
            art=self.request("GET",f"/artifacts/{ident}/content")
            if art.get("kind")!="code":raise TerminalError("Artefact non exécutable.")
            if ask(f"Exécuter la version {art['version']} (sans réseau) ? OUI : ")!="OUI":return
            result=self.request("POST",f"/artifacts/{ident}/exec",json={
                "version":art["version"],"content_hash":art["content_hash"],"network_enabled":False})
            self.say(json.dumps({k:result.get(k) for k in ("ok","status","stdout","stderr","exit_code","timed_out","run_id","assets","error") if k in result},ensure_ascii=False,indent=2))
        elif cmd=="/multichat":
            mode=args[0] if args else "show"
            if mode=="show":self.multi_config()
            elif mode=="set":self.multi_config(json.loads(Path(args[1]).read_text(encoding="utf-8")))
            elif mode=="new":
                self.new(" ".join(args[2:]) or "Multi-chat")
                if len(args)>1:self.multi_config(json.loads(Path(args[1]).read_text(encoding="utf-8")))
                else:self.guided_multi(ask)
            elif mode=="edit":
                self.guided_multi(ask)
            elif mode=="adopt":
                cid=uid(args[1])
                if self.run_id or self.cycle_id or (self.pending and
                        (self.pending["kind"]!="cycle" or self.pending["key"]!=cid)):
                    raise TerminalError("Commande en cours non résolue.")
                self.request("GET",self.require_thread()+"/multi-chat/cycles/"+cid)
                self.cycle_id=cid;self.pending=None
            elif mode=="send":
                content=ask("Message : ")
                transcript=ask("Partager transcript entre participants ? OUI : ")=="OUI"
                memory=ask("Partager mémoire admise ? OUI : ")=="OUI"
                sources=[uid(x) for x in args[2:]]
                source_consent=bool(sources) and ask("Partager ces sources de projet ? OUI : ")=="OUI"
                self.multi_send(content,float(args[1]),transcript=transcript,memory=memory,
                                sources=sources,source_consent=source_consent)
            elif mode in {"pause","stop","resume"}:self.multi_action(mode," ".join(args[1:]) or None)
            else:raise TerminalError("Commande multi-chat inconnue.")
        elif cmd=="/paste":
            self.say("Entrer le texte multiligne, terminer par /end")
            lines=[]
            while True:
                line=ask("")
                if line=="/end":break
                lines.append(line)
            self.send("\n".join(lines))
        else:raise TerminalError("Commande inconnue. /help")


HELP="""/new [titre] | /threads | /open ID | /projects | /project ID [titre]
/model [provider modèle [connexion|- [auto|rapide|approfondi]]]
/config [profile|thread|native] [fichier.json|edit|set CLÉ VALEUR_JSON]
/config ceiling [auto|inherit|nombre] | /connect kind label modèles_csv url|-
/attach "chemin" | /files | /download file|artifact ID "destination"
/history | /paste (puis /end) | /status | /doctor | /inspect [RUN] | /follow | /cancel
/exec ARTIFACT (version et empreinte figées, confirmation, réseau fermé)
/recover | /adopt RUN | /discard-pending (après vérification)
/multichat show|edit|set fichier.json|new [fichier.json] [titre]|send budget [source-ID...]
/multichat adopt ID|pause|resume [intervention]|stop
/quit : quitter sans annuler le run. Ctrl-C : interrompre uniquement la lecture.
Les médias sont des fichiers, jamais affichés ou joués dans le terminal.
Les chemins avec espaces doivent être entre guillemets (syntaxe shlex POSIX)."""


def interactive(url,ca=None,email=None):
    client=TerminalClient(url,ca=ca,output=print)
    try:
        client.login(email or input("Email : "),getpass.getpass("Mot de passe : "))
        client.say(HELP)
        while True:
            try:
                line=input(f"\nDM[{(client.thread or 'nouveau')[:8]}]> ")
                if line.strip() in {"/quit","/exit"}:return 0
                if line.strip():client.command(line)
            except KeyboardInterrupt:
                client.say("\nLecture interrompue ; le serveur n'est pas annulé. /follow ou /cancel.")
            except EOFError:return 0
            except (TerminalError,ValueError,KeyError,IndexError,OSError) as exc:
                client.say("ERREUR : "+(safe_error(str(exc)) if isinstance(exc,TerminalError) else type(exc).__name__)+" ; /status ou /help")
    except (TerminalError,OSError,ValueError) as exc:
        client.say("Connexion impossible : "+safe_error(str(exc)));return 2
    finally:
        client.close()
