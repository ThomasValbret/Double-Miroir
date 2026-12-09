"""Lot 17 product surface witnesses, no paid inference."""
import os
import shutil
import socket
import threading
import time
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http import create_app
from double_miroir.app.conversation.service import ConversationService


def test_no_external_boot_dependencies():
    client=TestClient(create_app(ConversationService()))
    page=client.get("/")
    assert page.status_code==200
    assert "cdn.jsdelivr.net" not in page.text
    assert "fonts.googleapis.com" not in client.get("/assets/app.css").text
    assert "RSA-OAEP" in client.get("/assets/app.js").text
    assert client.get("/assets/markdown.js").status_code==200
    assert client.get(f"/runs/{uuid4()}/inspect").status_code==401


def test_postgres_run_diagnostics_owner_only_and_no_executor(monkeypatch,tmp_path):
    from test_mission_supervisor import setup
    app,owner,token,project,conv,account=setup(monkeypatch,tmp_path)
    run,_=app.send_message(actor=owner.id,conversation_id=conv.id,
        content="Bonjour PRIVATE_DIAGNOSTIC_SENTINEL",provider="mock-beta",
        start_executor=False,max_output_tokens=256)
    list(app.stream_run(run.id))
    monkeypatch.setattr(app,"ensure_executor",lambda *a,**k:pytest.fail("GET launched a run"))
    client=TestClient(create_app(app))
    path=f"/runs/{run.id}/inspect"
    auth={"Authorization":f"Bearer {token}"}
    response=client.get(path,headers=auth)
    assert response.status_code==200,response.text
    row=response.json()
    assert row["run_id"]==str(run.id) and row["state"]=="COMPLETE"
    assert row["contexts"] and row["usage"]
    assert row["contexts"][0]["generation"]["output_tokens"]<=256
    assert row["contexts"][0]["kind"]=="initial"
    assert row["contexts"][0]["breakdown"]["content_chars"]>=0
    assert row["context_count"]>=len(row["contexts"])
    assert row["truncated"]["contexts"] is False
    assert any(e.get("strategy")=="direct" for e in row["trace"])
    assert "PRIVATE_DIAGNOSTIC_SENTINEL" not in response.text
    _,other_token=account()
    assert client.get(path,headers={"Authorization":f"Bearer {other_token}"}).status_code==403


@pytest.mark.parametrize("complete_usage",[True,False],ids=["known-cost","unknown-cost"])
def test_browser_offline_login_render_and_scope(monkeypatch,tmp_path,complete_usage):
    if os.environ.get("DM_REQUIRE_MISSION_BROWSER")!="1":
        pytest.skip("dedicated Chromium/PostgreSQL job")
    import uvicorn
    from playwright.sync_api import sync_playwright,expect
    from test_mission_supervisor import setup
    from double_miroir.adapters.providers.base import StreamChunk
    from double_miroir.adapters.providers.mock_beta import MockBetaProvider
    app,owner,token,project,conv,_=setup(monkeypatch,tmp_path)
    # User account comes from real registration, not a localStorage fixture.
    session=app.auth.resolve_token(token)
    email=app.auth.get_account(session.account_id).email
    raw="# Résultat\n\n| A | B |\n| --- | --- |\n| un | deux |\n\n1. Premier\n2. Second\n\n> Citation\n\n<script>window.injected=1</script>\n\n"+chr(96)*3+"python\nprint(2)\n"+chr(96)*3
    calls=[]
    def stream(self,messages,**kwargs):
        calls.append(messages)
        yield StreamChunk(text=raw,index=0)
        usage={"output_tokens":2}
        if complete_usage:
            usage["input_tokens"]=100
        yield StreamChunk(text="",index=1,done=True,usage=usage,finish_reason="stop")
    monkeypatch.setattr(MockBetaProvider,"stream",stream)
    # Widen the real state/commit gap: the browser must not lose its terminal SSE.
    finalize=app._finalize_assistant_message
    def delayed_finalize(run_id):
        time.sleep(0.3)
        return finalize(run_id)
    monkeypatch.setattr(app,"_finalize_assistant_message",delayed_finalize)
    sock=socket.socket();sock.bind(("127.0.0.1",0));sock.listen()
    port=sock.getsockname()[1]
    server=uvicorn.Server(uvicorn.Config(create_app(app),log_level="error",lifespan="off"))
    thread=threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True);thread.start()
    try:
        for _ in range(100):
            if server.started:break
            time.sleep(.05)
        assert server.started
        with sync_playwright() as pw:
            chrome=next((p for name in ("google-chrome","google-chrome-stable","chromium","chromium-browser")
                         if (p:=shutil.which(name))),None)
            browser=pw.chromium.launch(executable_path=chrome,args=["--no-sandbox"])
            context=browser.new_context(viewport={"width":390,"height":844})
            context.route("https://**/*",lambda route:route.abort())
            page=context.new_page()
            posts=[]
            page.on("request",lambda req:posts.append(req) if req.method=="POST" else None)
            page.goto(f"http://127.0.0.1:{port}/")
            page.locator("#login-form input[name=email]").fill(email)
            page.locator("#login-form input[name=password]").fill("fixture-password123")
            page.locator("#login-form button[type=submit]").click()
            expect(page.locator("#view-app")).to_be_visible(timeout=20000)
            page.wait_for_function("document.querySelector('#chat-provider').options.length>0")
            login=next(req for req in posts if req.url.endswith("/auth/login"))
            assert "password_cipher" in login.post_data_json
            assert "fixture-password123" not in login.post_data
            # UX-1: project management is a separate page; changing its
            # selection must not silently change the current conversation.
            expect(page.locator("#composer-project-label")).to_have_text("Projet actif : UI fixture")
            page.locator("#btn-toggle-projects").click()
            expect(page.locator("#projects-rail")).to_be_visible()
            page.locator("#project-select").select_option(str(project.id))
            expect(page.locator("#project-new-chat")).to_be_enabled()
            page.locator("#project-select").select_option("")
            expect(page.locator("#project-new-chat")).to_be_disabled()
            page.locator("#projects-back").click()
            expect(page.locator("#projects-rail")).to_be_hidden()
            expect(page.locator("#composer-project-label")).to_have_text("Projet actif : UI fixture")
            page.locator("#btn-toggle-threads").click()
            expect(page.locator("#threads-rail")).to_be_visible()
            page.locator("#history-new").click()
            expect(page.locator("#composer-project-label")).to_have_text("Aucun projet actif")
            # The history drawer may remain open on mobile after creation.
            if page.locator("#threads-rail").is_visible():
                page.locator("#threads-rail-close").click()
            expect(page.locator("#composer-sources")).to_have_text("")
            page.locator("#chat-provider").select_option(value=page.locator("#chat-provider option[data-provider='mock-beta']").first.get_attribute("value"))
            # Real automatic saves, no save button, on the actual mobile chat.
            expect(page.locator("#chat-advanced")).to_be_hidden()
            page.locator("#btn-chat-advanced").click()
            expect(page.locator("#thread-system-prompt")).to_be_enabled()
            page.locator("#thread-system-prompt").fill("UI_SYSTEM_SENTINEL")
            page.locator("#thread-temperature").fill("0.4")
            page.locator("#thread-temperature").press("Tab")
            page.locator("#native-max_output_tokens").fill("2048")
            page.locator("#native-max_output_tokens").press("Tab")
            expect(page.locator("#advanced-status")).to_contain_text("Enregistré")
            page.locator("#chat-provider").select_option(value=page.locator("#chat-provider option[data-provider='mock-alpha']").first.get_attribute("value"))
            expect(page.locator("#thread-temperature")).to_be_enabled()
            expect(page.locator("#thread-temperature")).to_have_value("")
            expect(page.locator("#native-max_output_tokens")).to_have_value("")
            page.locator("#chat-provider").select_option(value=page.locator("#chat-provider option[data-provider='mock-beta']").first.get_attribute("value"))
            expect(page.locator("#thread-temperature")).to_have_value("0.4")
            expect(page.locator("#native-max_output_tokens")).to_have_value("2048")
            page.locator("#chat-advanced-close").click()
            page.locator("#btn-settings").click()
            expect(page.locator("#profile-biography")).to_be_enabled()
            page.locator("#profile-biography").fill("UI_BIO_SENTINEL")
            page.locator("#profile-fx-date").fill("2026-12-04")
            page.locator("#profile-fx-rate").fill("0.9")
            page.locator("#profile-fx-rate").press("Tab")
            expect(page.locator("#profile-preferences-status")).to_contain_text("Enregistré")
            page.locator('nav [data-tab="overview"]').click()
            page.locator("#chat-provider").select_option(value=page.locator("#chat-provider option[data-provider='mock-beta']").first.get_attribute("value"))
            page.locator("#chat-input").fill("Bonjour")
            page.locator("#chat-ceiling").select_option("custom")
            page.locator("#chat-ceiling-custom").fill("")
            page.locator("#btn-send-chat").click()
            expect(page.locator("#chat-input")).to_have_value("Bonjour")
            assert not calls
            page.locator("#chat-ceiling").select_option("4096")
            page.locator("#btn-send-chat").click()
            expect(page.locator(".msg.assistant .msg-body table")).to_be_visible(timeout=20000)
            expect(page.locator(".msg.assistant .msg-body ol li")).to_have_count(2)
            expect(page.locator(".msg.assistant blockquote")).to_contain_text("Citation")
            expect(page.locator(".msg.assistant .msg-body pre code")).to_contain_text("print(2)")
            assert not page.evaluate("window.injected")
            page.get_by_role("button",name="Diagnostic du tour",exact=True).click()
            expect(page.locator("#chat-run-inspector-body")).to_contain_text("Contexte initial")
            page.locator("#chat-run-inspector-filter").select_option("calls")
            expect(page.locator("#chat-run-inspector-body")).to_contain_text("Appels enregistrés")
            expect(page.locator("#chat-run-inspector-body")).not_to_contain_text("Contexte initial")
            page.locator("#chat-run-inspector-filter").select_option("trace")
            expect(page.locator("#chat-run-inspector-body")).to_contain_text("Décisions et outils")
            assert len(calls)==1
            assert "UI_SYSTEM_SENTINEL" in str(calls[0]) and "UI_BIO_SENTINEL" in str(calls[0])
            # The mobile diagnostic drawer intentionally blocks background clicks.
            page.locator("#chat-run-inspector-close").click()
            expect(page.locator("#chat-run-inspector")).to_be_hidden()
            import re
            if not page.locator(".chat-usage").evaluate("(el) => el.open"):
                page.locator(".chat-usage summary").click()
            # Wait for the real persisted usage, not the initial empty placeholder.
            expect(page.locator("#chat-usage-out")).to_have_text(re.compile(r"\d+"))
            if complete_usage:
                expect(page.locator("#chat-usage-price")).to_have_text(re.compile(r"\d+,\d{4} €"))
            else:
                expect(page.locator("#chat-usage-price")).to_have_text("— €")
                expect(page.locator("#chat-usage-note")).to_contain_text("coût indisponible")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+2")
            selected_provider=page.locator("#chat-provider").input_value()
            selected_model=page.locator("#chat-model").input_value()
            page.reload()
            expect(page.locator("#composer-project-label")).to_have_text("Aucun projet actif",timeout=20000)
            expect(page.locator("#chat-provider")).to_have_value(selected_provider)
            expect(page.locator("#chat-model")).to_have_value(selected_model)
            expect(page.locator(".msg.assistant .msg-body table")).to_be_visible()
            page.locator("#btn-chat-advanced").click()
            expect(page.locator("#thread-system-prompt")).to_have_value("UI_SYSTEM_SENTINEL")
            expect(page.locator("#thread-temperature")).to_have_value("0.4")
            assert len(calls)==1
            browser.close()
    finally:
        server.should_exit=True;thread.join(timeout=10);sock.close()
