"""Lot 27: HTTP/TUI/PG three-turn recipe and actual isolated code, no paid calls."""
from __future__ import annotations

import base64
import hashlib
import os
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http import create_app
from double_miroir.adapters.terminal import TerminalClient, TerminalError, visible


def test_terminal_control_sequences():
    assert "\x1b" not in visible("\x1b]52;c;secret\x07")
    assert "\x07" not in visible("x\x07y")


def test_tui_three_turns_image_execution_and_context(monkeypatch,tmp_path):
    if os.environ.get("DM_REQUIRE_BUBBLEWRAP")!="1":
        pytest.skip("dedicated real Linux sandbox job")
    from test_mission_supervisor import setup
    from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
    from double_miroir.sandboxd.isolation import generated_code_execution_status
    from double_miroir.domain.states import RunState
    app,owner,token,project,conv,_=setup(monkeypatch,tmp_path)
    app.inference=replace(app.inference,enable_intake_aux=False,enable_rewrite=False,
        enable_async_memory=False,enable_compaction=False,enable_cognitive_aux=False,
        enable_async_postprocess=False)
    assert generated_code_execution_status()["status"]=="available"
    payloads=[]
    original=MockAlphaProvider.stream
    def capture(self,messages,**kwargs):
        payloads.append(str(messages))
        yield from original(self,messages,**kwargs)
    monkeypatch.setattr(MockAlphaProvider,"stream",capture)
    # Real ASGI endpoints and service; no fake HTTP responses.
    web=TestClient(create_app(app))
    output=[]
    cli=TerminalClient("https://testserver",transport=web._transport,output=output.append)
    try:
        email=app.auth.get_account(app.auth.resolve_token(token).account_id).email
        cli.login(email,"fixture-password123")
        cli.open(str(conv.id))
        cli.command("/model mock-alpha alpha-echo")
        cli.preferences("thread",{"temperature":0.2})
        png=base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZsAAAAASUVORK5CYII=")
        image=tmp_path/"fixture.png";image.write_bytes(png)
        upload=cli.upload(image)
        assert upload["content_hash"]==hashlib.sha256(png).hexdigest()
        one=cli.send("LOT27_COBALT : décris cette image jointe.")
        assert one["state"]=="COMPLETE",one
        assert any("data:image/" in p for p in payloads),payloads
        first=cli.history()[-1]
        assert "vision:" in first["content"],first
        assert cli.download("file",upload["id"],tmp_path/"roundtrip.png").read_bytes()==png
        prompt=("Exécute ce code Python et crée le fichier de résultat :\n"
                "\x60\x60\x60python\n"
                "from pathlib import Path\n"
                "total=sum([10,20,30])\n"
                "Path('result27.txt').write_text(str(total),encoding='utf-8')\n"
                "print(total)\n"
                "\x60\x60\x60")
        two=cli.send(prompt)
        assert two["state"]=="COMPLETE",two
        rid=UUID(two["id"])
        work=app.orchestrator.working_memory(rid)
        code=next(o for o in work.get("tool_observations",[]) if o["tool"]=="code.exec")
        assert code["ok"],code
        result=code["output"]
        assert "60" in result["stdout"]
        assert not result.get("demo_limited")
        asset=next(a for a in result["assets"] if a["filename"].endswith("result27.txt"))
        assert cli.download("file",asset["id"],tmp_path/"result.txt").read_text()=="60"
        inspection=cli.request("GET",f"/runs/{rid}/inspect")
        assert any(x.get("tool")=="code.exec" and x.get("ok") for x in inspection["trace"])
        # Attach the actual result in the third turn (explicit selection).
        cli.upload(tmp_path/"result.txt")
        three=cli.send("Rappelle le repère du premier tour et synthétise le résultat de notre calcul.")
        assert three["state"]=="COMPLETE",three
        assert "LOT27_COBALT" in payloads[-1],payloads[-1]
        assert "result27.txt" in payloads[-1] or "result.txt" in payloads[-1]
        messages=cli.history()
        assert sum(m["role"]=="user" for m in messages)==3
        assert sum(m["role"]=="assistant" for m in messages)==3
        # Recompose from PostgreSQL, retrieve same history and file bytes.
        from double_miroir.app.compose import compose_service
        from helpers_ci import require_database_url
        reopened=compose_service(database_url=require_database_url())
        web2=TestClient(create_app(reopened))
        second=TerminalClient("https://testserver",transport=web2._transport,output=lambda s:None)
        try:
            second.login(email,"fixture-password123")
            second.open(str(conv.id))
            assert [x["id"] for x in second.history()]==[x["id"] for x in messages]
            assert second.download("file",asset["id"],tmp_path/"after-restart.txt").read_text()=="60"
        finally:
            second.close()
        # A TUI passive follow cannot activate any executor.
        monkeypatch.setattr(app,"ensure_executor",lambda *a,**k:pytest.fail("passive GET dispatched"))
        cli.adopt(three["id"])
        assert cli.follow()["state"]=="COMPLETE"
        print("PASS prompt+PNG / real sandbox code+artifact / third turn / PostgreSQL restart / passive replay")
    finally:
        cli.close()
