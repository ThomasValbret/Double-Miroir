"""Lot 27: HTTP/TUI/PG three-turn recipe and actual isolated code, no paid calls."""
from __future__ import annotations

import base64
import struct
import zlib
import hashlib
import os
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http import create_app
from double_miroir.adapters.terminal import TerminalClient, TerminalError, visible


def png_bytes(value):
    def chunk(tag,body):
        return struct.pack(">I",len(body))+tag+body+struct.pack(">I",zlib.crc32(tag+body)&0xffffffff)
    header=struct.pack(">IIBBBBB",2,2,8,2,0,0,0)
    rows=(b"\0"+bytes([value,0,0])*2)*2
    return b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",header)+chunk(b"IDAT",zlib.compress(rows))+chunk(b"IEND",b"")


def test_terminal_control_sequences():
    assert "\x1b" not in visible("\x1b]52;c;secret\x07")
    assert "\x07" not in visible("x\x07y")


def test_tui_three_turns_image_execution_and_context(monkeypatch,tmp_path):
    if os.environ.get("DM_REQUIRE_BUBBLEWRAP")!="1":
        pytest.skip("dedicated real Linux sandbox job")
    from test_mission_supervisor import setup
    from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider
    from double_miroir.adapters.providers.base import StreamChunk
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
        blob=str(messages)
        payloads.append(blob)
        # Scripted oracle for the third response: no claim of live model
        # reasoning. A wrong context cannot produce the expected witness.
        if "Rappelle le repère du premier tour" in blob:
            assert "LOT27_COBALT" in blob and "60" in blob
            assert "result.txt" in blob or "result27.txt" in blob
            yield StreamChunk(text="LOT27_COBALT : total vérifié 60.",index=0)
            yield StreamChunk(text="",index=1,done=True,finish_reason="stop",
                              usage={"input_tokens":100,"output_tokens":8})
        else:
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
        png=png_bytes(180)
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
                "import struct,zlib\n"
                "total=sum([10,20,30])\n"
                "Path('result27.txt').write_text(str(total),encoding='utf-8')\n"
                "def chunk(tag,body):\n"
                "    return struct.pack('>I',len(body))+tag+body+struct.pack('>I',zlib.crc32(tag+body)&0xffffffff)\n"
                "header=struct.pack('>IIBBBBB',2,2,8,2,0,0,0)\n"
                "rows=(bytes([0])+bytes([total,0,0])*2)*2\n"
                "blob=bytes([137,80,78,71,13,10,26,10])+chunk(b'IHDR',header)+chunk(b'IDAT',zlib.compress(rows))+chunk(b'IEND',b'')\n"
                "Path('result27.png').write_bytes(blob)\n"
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
        image_asset=next(a for a in result["assets"] if a["filename"].endswith("result27.png"))
        assert cli.download("file",image_asset["id"],tmp_path/"generated.png").read_bytes()==png_bytes(60)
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
        assert messages[-1]["content"]=="LOT27_COBALT : total vérifié 60."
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
            assert second.download("file",image_asset["id"],tmp_path/"after-restart.png").read_bytes()==png_bytes(60)
        finally:
            second.close()
        # A TUI passive follow cannot activate any executor.
        monkeypatch.setattr(app,"ensure_executor",lambda *a,**k:pytest.fail("passive GET dispatched"))
        cli.adopt(three["id"])
        assert cli.follow()["state"]=="COMPLETE"
        print("PASS prompt+PNG / real sandbox code+artifact / third turn / PostgreSQL restart / passive replay")
    finally:
        cli.close()



def test_binary_artifact_export_and_http_correlation(monkeypatch,tmp_path):
    from double_miroir.app.conversation.service import ConversationService
    from double_miroir.domain.entities import ArtifactKind
    monkeypatch.setenv("DM_ALLOW_PLAIN_PASSWORD","1")
    app=ConversationService()
    account,profile,_=app.auth.register(email="tui-binary@localhost",
        password="fixture-password123",display_name="TUI")
    app.workspace.ensure_account_profile(account,profile)
    art,ver=app.artifacts.create(profile_id=profile.id,title="binary.png",
        kind=ArtifactKind.DOCUMENT,content=png_bytes(90))
    web=TestClient(create_app(app))
    cli=TerminalClient("https://testserver",transport=web._transport,output=lambda s:None)
    try:
        cli.login("tui-binary@localhost","fixture-password123")
        data=cli.download("artifact",art.id,tmp_path/"image.png")
        assert data.read_bytes()==png_bytes(90)
        resp=web.get("/artifacts/"+str(art.id)+"/content?download=1")
        assert resp.status_code in {401,403,404}
        assert len(resp.headers["X-Request-ID"])==32
    finally:
        cli.close()
