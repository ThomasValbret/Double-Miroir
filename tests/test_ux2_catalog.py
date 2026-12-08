"""UX-2: transport-only discovery, ownership and revision-bound selection."""
from uuid import uuid4

import httpx
import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http.app import create_app
from double_miroir.app.connections.service import ConnectionService
from double_miroir.app.connections.discovery import discover_models
from double_miroir.app.conversation.service import ConversationService
from double_miroir.domain.errors import DomainError, IsolationError


@pytest.mark.parametrize("kind,base,body,expected,path,header", [
    ("openai-compatible","https://fixture.test/v1",{"data":[{"id":"a"},{"id":"a"},{"id":"b"}]},
     ["a","b"],"/v1/models","authorization"),
    ("anthropic","https://fixture.test",{"data":[{"id":"claude"}],"has_more":False},
     ["claude"],"/v1/models","x-api-key"),
    ("gemini","https://fixture.test/v1beta",{"models":[
        {"name":"models/gemini","supportedGenerationMethods":["generateContent"]},
        {"name":"models/embed","supportedGenerationMethods":["embedContent"]}]},
     ["gemini"],"/v1beta/models","x-goog-api-key"),
    ("ollama","http://127.0.0.1:11434/v1",{"data":[{"id":"local"}]},
     ["local"],"/v1/models","authorization"),
])
def test_discovery_only_reads_exact_connection(kind,base,body,expected,path,header):
    service=ConnectionService()
    owner=uuid4()
    conn=service.add(kind=kind,base_url=base,api_key="fixture-secret",models=["old"],profile_id=owner)
    calls=[]
    def handler(req):
        calls.append(req)
        assert req.method=="GET" and req.url.path==path
        assert req.headers[header].endswith("fixture-secret")
        return httpx.Response(200,json=body)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(IsolationError):
            discover_models(service,conn.id,uuid4(),client=client)
        assert not calls
        result=discover_models(service,conn.id,owner,client=client)
    assert len(calls)==1 and result["models"]==expected
    assert result["revision"]==conn.revision and result["inference_verified"] is False
    assert service.get(conn.id).models==["old"] and not service.get(conn.id).inference_ok
    assert "fixture-secret" not in str(result)


def test_discovery_refuses_redirect_and_stale_result():
    service=ConnectionService()
    owner=uuid4()
    conn=service.add(kind="openai-compatible",base_url="https://fixture.test/v1",api_key="secret",profile_id=owner)
    calls=[]
    def redirect(req):
        calls.append(req)
        return httpx.Response(302,headers={"Location":"https://other.test/models"})
    with httpx.Client(transport=httpx.MockTransport(redirect),follow_redirects=True) as client:
        with pytest.raises(DomainError,match="HTTP 302"):
            discover_models(service,conn.id,owner,client=client)
    assert len(calls)==1
    def changed(req):
        service.replace(conn.id, label="new",actor=owner)
        return httpx.Response(200,json={"data":[{"id":"m"}]})
    with httpx.Client(transport=httpx.MockTransport(changed)) as client:
        with pytest.raises(DomainError,match="modifiée"):
            discover_models(service,conn.id,owner,client=client)
    with pytest.raises(DomainError,match="concurrently"):
        service.replace(conn.id, models=["m"],actor=owner,expected_revision=conn.revision)


def test_http_catalog_keeps_exact_owner_model_and_revision(monkeypatch):
    monkeypatch.setenv("DM_ALLOW_PLAIN_PASSWORD","1")
    app=ConversationService()
    _,owner,token=app.auth.register(email="ux2-owner@example.test",display_name="Owner",password="fixture-password")
    _,other,other_token=app.auth.register(email="ux2-other@example.test",display_name="Other",password="fixture-password")
    a=app.connections.add(kind="openai-compatible",base_url="https://a.test/v1",api_key="secret-a",models=["same","other"],profile_id=owner.id)
    b=app.connections.add(kind="openai-compatible",base_url="https://b.test/v1",api_key="secret-b",models=["same"],profile_id=other.id)
    client=TestClient(create_app(app))
    auth={"Authorization":"Bearer "+token}
    response=client.get("/providers",headers=auth)
    assert response.status_code==200,response.text
    rows=response.json()["connection_models"]
    assert {(r["connection_id"],r["model"]) for r in rows if r["connection_id"]==str(a.id)}=={(str(a.id),"same"),(str(a.id),"other")}
    assert not any(r["connection_id"]==str(b.id) for r in rows)
    assert "secret-a" not in response.text and "secret-b" not in response.text
    assert client.post(f"/connections/{a.id}/discover-models").status_code==401
    assert client.post(f"/connections/{a.id}/discover-models",headers={"Authorization":"Bearer "+other_token}).status_code==403
    app.connections.replace(a.id,label="changed",actor=owner.id)
    response=client.patch(f"/connections/{a.id}",headers=auth,json={"models":["stale"],"expected_revision":a.revision})
    assert response.status_code==400 and app.connections.get(a.id).models==["same","other"]
