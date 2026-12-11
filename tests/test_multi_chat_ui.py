"""Lot 23: real browser interactions plus read-only receipts and explicit documents."""
import os
import shutil
import socket
import threading
import time
from uuid import UUID, uuid4

import pytest
from starlette.testclient import TestClient
from double_miroir.adapters.http import create_app
from double_miroir.adapters.providers.base import StreamChunk
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
from double_miroir.adapters.providers.mock_beta import MockBetaProvider
from double_miroir.domain.errors import DomainError


def test_multi_chat_assets_and_auth():
    from double_miroir.app.conversation.service import ConversationService
    c=TestClient(create_app(ConversationService()))
    assert 'id="btn-new-multi-chat"' in c.get("/").text
    script=c.get("/assets/multi-chat.js")
    assert script.status_code==200 and "window.DMMulti" in script.text
    assert c.get(f"/conversations/{uuid4()}/multi-chat/model-defaults").status_code in (400,401,403)


def test_pg_multi_overview_sources_and_read_only_stream(monkeypatch,tmp_path):
    from test_mission_supervisor import setup
    app,owner,token,project,conv,account=setup(monkeypatch,tmp_path)
    actor=owner.id
    auth={"Authorization":"Bearer "+token}
    c=TestClient(create_app(app))
    a,b=str(uuid4()),str(uuid4())
    spec={"participants":[
        {"id":a,"name":"Alpha","color":"#315d86","provider":"mock-alpha","model":"alpha-echo","max_output_tokens":256},
        {"id":b,"name":"Beta","color":"#80512f","provider":"mock-beta","model":"beta-mirror","max_output_tokens":256}],
        "order":[a,b],"memory":"fresh"}
    app.multi_chat.save(actor,conv.id,0,spec)
    path=f"/conversations/{conv.id}/multi-chat"
    app.chat_preferences.patch(actor,None,0,{"usd_to_eur":0.9,"fx_date":"2026-12-04"})
    assert c.get(path+"/model-defaults?provider=mock-alpha&model=alpha-echo",headers=auth).json()["native_controls"]
    def document(marker):
        rec=app.attachments.upload(actor=actor,profile_id=actor,project_id=project.id,
            filename=marker+".txt",content=("Sentinelle "+marker).encode(),content_type="text/plain")
        source=app.project_sources.add(actor=actor,profile_id=actor,project_id=project.id,kind="attachment",ref_id=str(rec.id),label=marker)
        result=app.corpus.ingest_attachments(actor=actor,profile_id=actor,project_id=project.id,attachment_ids=[rec.id])
        assert result["ingested"]==1,result
        return rec,source
    rec,src=document("DOCUMENT_ALLOWED_23")
    _,excluded=document("DOCUMENT_NOT_SELECTED_23")
    calls=[]
    def stream(self,messages,**kwargs):
        calls.append(str(messages))
        yield StreamChunk(text="NEUTRAL_REPLY",index=0)
        yield StreamChunk(text="",index=1,done=True,finish_reason="stop",
                         usage={"input_tokens":100,"output_tokens":10,"cached_tokens":0})
    monkeypatch.setattr(MockAlphaProvider,"stream",stream)
    monkeypatch.setattr(MockBetaProvider,"stream",stream)
    def start(selected,consent=True):
        cid=uuid4()
        body={"cycle_id":str(cid),"content":"Sentinelle","config_revision":1,"max_cost_usd":1,
              "consent_share_transcript":True,"source_ids":selected,"consent_share_sources":consent}
        return cid,body
    cid,body=start([str(src.id)],False)
    with pytest.raises(DomainError,match="consent"):
        app.multi_runtime.start(actor,conv.id,body,launch=False)
    cid,body=start([str(src.id)])
    app.multi_runtime.start(actor,conv.id,body,launch=False)
    app.multi_runtime.drive(actor,conv.id,cid)
    row=app.multi_runtime.view(actor,conv.id,cid)
    assert row["status"]=="COMPLETE",row
    assert len(calls)==2 and all("DOCUMENT_ALLOWED_23" in s and "DOCUMENT_NOT_SELECTED_23" not in s for s in calls)
    cid2,body2=start([])
    app.multi_runtime.start(actor,conv.id,body2,launch=False)
    app.multi_runtime.drive(actor,conv.id,cid2)
    assert app.multi_runtime.view(actor,conv.id,cid2)["status"]=="COMPLETE"
    assert len(calls)==4 and all("DOCUMENT_ALLOWED_23" not in s for s in calls[2:])
    summary=c.get(path+"/cycles?summary=1",headers=auth).json()
    assert summary["latest"]["id"]==str(cid2)
    assert summary["participant_usage"][a]["calls"]==2
    assert summary["participant_usage"][b]["input_tokens"]==200
    assert summary["participant_usage"][a]["cost_eur"] is not None
    _,other=account()
    assert c.get(path+"/cycles?summary=1",headers={"Authorization":"Bearer "+other}).status_code==403
    cid3,body3=start([str(src.id)])
    app.multi_runtime.start(actor,conv.id,body3,launch=False)
    app.project_sources.set_selected(src.id,actor=actor,selected=False)
    app.multi_runtime.drive(actor,conv.id,cid3)
    assert app.multi_runtime.view(actor,conv.id,cid3)["status"]=="FAILED"
    assert len(calls)==4
    # Reading an already completed multi speaker's event stream must not
    # invoke ensure_executor, even if a browser reconnects.
    monkeypatch.setattr(app,"ensure_executor",lambda *a,**k:pytest.fail("GET started executor"))
    rid=row["steps"][0]["run_id"]
    response=c.get(f"/runs/{rid}/events",headers=auth)
    assert response.status_code==200 and "run.completed" in response.text
    assert c.get(path+"/cycles?summary=1",headers=auth).status_code==200


def test_browser_multi_chat_real_cycle(monkeypatch,tmp_path):
    if os.environ.get("DM_REQUIRE_MISSION_BROWSER")!="1":
        pytest.skip("dedicated Chromium/PostgreSQL job")
    import uvicorn
    from playwright.sync_api import sync_playwright,expect
    from test_mission_supervisor import setup
    from dataclasses import replace
    app,owner,token,project,conv,_=setup(monkeypatch,tmp_path)
    app.inference=replace(app.inference,enable_async_memory=False)
    app.chat_preferences.patch(owner.id,None,0,{"biography":"UI_MULTI_BIO_23","usd_to_eur":0.9,"fx_date":"2026-12-04"})
    email=app.auth.get_account(app.auth.resolve_token(token).account_id).email
    calls=[]
    first=threading.Event()
    release=threading.Event()
    stop_entered=threading.Event()
    stop_release=threading.Event()
    def stream(self,messages,**kwargs):
        n=len(calls)+1
        calls.append((self.pack.provider,str(messages),kwargs))
        yield StreamChunk(text=f"UI_SPEAKER_{n}",index=0)
        if n==1:
            first.set();assert release.wait(25)
        if n==11:
            stop_entered.set();assert stop_release.wait(25)
        yield StreamChunk(text=" fini",index=1)
        yield StreamChunk(text="",index=2,done=True,finish_reason="stop",
                          usage={"input_tokens":100,"output_tokens":10,"cached_tokens":0})
    monkeypatch.setattr(MockAlphaProvider,"stream",stream)
    monkeypatch.setattr(MockBetaProvider,"stream",stream)
    sock=socket.socket();sock.bind(("127.0.0.1",0));sock.listen()
    port=sock.getsockname()[1]
    server=uvicorn.Server(uvicorn.Config(create_app(app),log_level="error",lifespan="off"))
    worker=threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True);worker.start()
    try:
        for _ in range(100):
            if server.started:break
            time.sleep(.05)
        assert server.started
        with sync_playwright() as pw:
            chrome=next((p for name in ("google-chrome","google-chrome-stable","chromium","chromium-browser") if (p:=shutil.which(name))),None)
            browser=pw.chromium.launch(executable_path=chrome,args=["--no-sandbox"])
            context=browser.new_context(viewport={"width":1440,"height":1000})
            context.route("https://**/*",lambda route:route.abort())
            page=context.new_page()
            page.goto(f"http://127.0.0.1:{port}/")
            page.locator("#login-form input[name=email]").fill(email)
            page.locator("#login-form input[name=password]").fill("fixture-password123")
            page.locator("#login-form button[type=submit]").click()
            expect(page.locator("#view-app")).to_be_visible(timeout=20000)
            page.wait_for_function("document.querySelector('#chat-provider').options.length>1")
            page.locator("#btn-new-multi-chat").click()
            expect(page.locator("#multi-config")).to_be_visible(timeout=20000)
            expect(page.locator("#multi-participants .multi-participant")).to_have_count(2)
            cards=page.locator("#multi-participants .multi-participant")
            ids=[cards.nth(i).get_attribute("data-participant-id") for i in range(2)]
            # Choose actual demo transports by option value rather than display order.
            for i,provider in enumerate(("mock-alpha","mock-beta")):
                card=cards.nth(i)
                model=card.locator("select").first
                value=next(v for v in model.locator("option").evaluate_all("els=>els.map(e=>e.value)") if provider in v)
                model.select_option(value)
                card.locator(".multi-name").fill(("Alpha","Beta")[i])
                card.locator(".multi-name").press("Tab")
            cards.nth(0).locator("input[type=color]").fill("#315d86")
            cards.nth(1).locator("input[type=color]").fill("#80512f")
            expect(page.locator("#multi-advanced")).to_be_hidden()
            page.locator("#btn-multi-advanced").click()
            for i in range(2):
                page.locator("#multi-settings-participant").select_option(ids[i])
                expect(page.locator("#multi-system-prompt")).to_be_enabled()
                page.locator("#multi-system-prompt").fill(("SYSTEM_ALPHA_23","SYSTEM_BETA_23")[i])
                page.locator("#multi-native-temperature").fill(("0.2","0.8")[i])
                page.locator("#multi-native-temperature").press("Tab")
                page.locator("#multi-participant-ceiling").fill("256")
                page.locator("#multi-participant-ceiling").press("Tab")
            page.locator("#multi-advanced-close").click()
            for i in range(5):page.locator("#multi-add-step").click()
            expect(page.locator("#multi-order li")).to_have_count(7)
            expect(page.locator("#multi-add-step")).to_be_disabled()
            expect(page.locator("#multi-config-status")).to_contain_text("Enregistré")
            assert not calls
            page.locator("#chat-input").fill("INITIAL_UI_23")
            page.locator("#btn-send-chat").click()
            expect(page.locator("#chat-error")).to_contain_text("Confirmez")
            assert not calls
            page.locator("#multi-consent-transcript").check()
            page.locator("#btn-send-chat").click()
            assert first.wait(15)
            expect(page.locator(".msg.multi-speaker[data-multi-live='1'] .msg-body")).to_contain_text("UI_SPEAKER_1",timeout=15000)
            page.locator("#multi-pause").click()
            expect(page.locator("#multi-cycle-status")).to_contain_text("PAUSING")
            release.set()
            expect(page.locator("#multi-cycle-status")).to_contain_text("PAUSED",timeout=20000)
            assert len(calls)==1
            page.reload()
            expect(page.locator("#multi-cycle-status")).to_contain_text("PAUSED",timeout=20000)
            expect(page.locator("#multi-order li")).to_have_count(7)
            expect(page.locator("#multi-advanced")).to_be_hidden()
            assert len(calls)==1
            page.locator("#chat-input").fill("USER_INTERVENTION_23")
            page.locator("#btn-send-chat").click()
            expect(page.locator("#multi-cycle-status")).to_contain_text("COMPLETE",timeout=30000)
            expect(page.locator(".msg.multi-speaker")).to_have_count(7)
            assert [x[0] for x in calls]==["mock-alpha","mock-beta"]*3+["mock-alpha"]
            assert all("UI_MULTI_BIO_23" not in s for _,s,_ in calls)
            for i,(provider,payload,kwargs) in enumerate(calls):
                assert ("SYSTEM_ALPHA_23" if provider=="mock-alpha" else "SYSTEM_BETA_23") in payload
                assert kwargs["temperature"]==(0.2 if provider=="mock-alpha" else 0.8)
                if i:assert "USER_INTERVENTION_23" in payload and "UI_SPEAKER_1" in payload
            assert page.locator(".msg.multi-speaker .multi-speaker-name").all_text_contents()==["Alpha","Beta"]*3+["Alpha"]
            expect(page.locator("[data-usage-id='"+ids[0]+"']")).to_contain_text("Entrée 400")
            expect(page.locator("[data-usage-id='"+ids[1]+"']")).to_contain_text("Sortie 30")
            expect(page.locator("[data-usage-id='"+ids[0]+"']")).to_contain_text("€")
            for i in range(6):page.get_by_role("button",name="Retirer intervention 2",exact=True).click()
            # Exercise each of the remaining modes through real UI calls.
            for mode in ("biography","provider","shared"):
                cycle_status=page.locator("#multi-cycle-status")
                previous_cycle=cycle_status.get_attribute("data-cycle-id")
                assert previous_cycle
                previous_calls=len(calls)
                page.locator("#multi-memory").select_option(mode)
                expect(page.locator("#multi-config-status")).to_contain_text("Enregistré")
                page.locator("#chat-input").fill("NEXT_"+mode)
                page.locator("#multi-consent-transcript").check()
                page.locator("#multi-consent-memory").check()
                page.locator("#btn-send-chat").click()
                page.wait_for_function("""old => {
                    const el=document.querySelector('#multi-cycle-status');
                    return el.dataset.cycleId && el.dataset.cycleId!==old &&
                           el.textContent.includes('COMPLETE');
                }""",arg=previous_cycle,timeout=20000)
                expect(page.locator(".msg.multi-speaker:not([data-multi-live='1'])")).to_have_count(
                    {"biography":8,"provider":9,"shared":10}[mode])
                expect(page.locator(".msg.multi-speaker[data-multi-live='1']")).to_have_count(0)
                assert len(calls)==previous_calls+1
                assert "NEXT_"+mode in calls[-1][1]
                assert ("UI_MULTI_BIO_23" in calls[-1][1])==(mode in {"biography","shared"})
            # Cancel a real in-flight step, preserving the old transcript.
            page.locator("#chat-input").fill("STOP_UI_23")
            page.locator("#multi-consent-transcript").check()
            page.locator("#multi-consent-memory").check()
            page.locator("#btn-send-chat").click()
            assert stop_entered.wait(15)
            page.locator("#multi-stop").click()
            expect(page.locator("#multi-cycle-status")).to_contain_text("STOPPING")
            stop_release.set()
            expect(page.locator("#multi-cycle-status")).to_contain_text("STOPPED",timeout=20000)
            assert len(calls)==11
            page.set_viewport_size({"width":390,"height":844})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+2"), page.evaluate("""() => [...document.querySelectorAll('body *')].filter(e => {const r=e.getBoundingClientRect();return r.width && (r.right>innerWidth+2 || r.left < -2) && !e.closest('nav, #chat-log, #multi-config');}).slice(0,20).map(e => ({tag:e.tagName,id:e.id,cls:String(e.className),width:e.getBoundingClientRect().width,right:e.getBoundingClientRect().right}))""")
            browser.close()
    finally:
        release.set();stop_release.set()
        server.should_exit=True;worker.join(timeout=10);sock.close()
