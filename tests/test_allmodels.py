"""AllModels exact routing identity: fixture transport, no inference charges."""
import json
from uuid import uuid4

import httpx
import pytest
from double_miroir.adapters.providers.allmodels import allmodels_pack, routing_body, BASE_URL
from double_miroir.adapters.providers.openai_compatible import OpenAICompatibleProvider
from double_miroir.adapters.providers.base import CompletionRequest
from double_miroir.adapters.providers.request_body import prepare_request_body
from double_miroir.app.connections.service import ConnectionService
from double_miroir.app.connections.materialize import materialize_provider
from double_miroir.domain.errors import DomainError, PolicyDeniedError


def test_allmodels_exact_route_in_both_transports_and_measurement():
    model="author/model@host-a"
    seen=[]
    def handler(req):
        body=json.loads(req.content);seen.append(body)
        assert str(req.url)==BASE_URL+"/chat/completions"
        assert body["model"]=="author/model"
        assert body["provider"]=={"only":["host-a"],"allow_fallbacks":False,
                                  "max_price":{"prompt":10.0,"completion":10.0}}
        if body["stream"]:
            return httpx.Response(200,content='data: {"choices":[{"delta":{"content":"hi"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
        return httpx.Response(200,json={"choices":[{"message":{"content":"hi"},"finish_reason":"stop"}]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        p=OpenAICompatibleProvider(pack=allmodels_pack(model),base_url=BASE_URL,api_key="fixture",client=client)
        assert p.complete(CompletionRequest(messages=[{"role":"user","content":"x"}])).text=="hi"
        assert list(p.stream([{"role":"user","content":"x"}]))[-1].done
    assert len(seen)==2
    measured=prepare_request_body(dialect="openai-tools",provider="allmodels",model=model,messages=[])
    assert measured.envelope["provider"]==seen[0]["provider"]
    assert measured.envelope["model"]=="author/model"
    assert routing_body("author/model")=={"model":"author/model",
        "provider":{"max_price":{"prompt":10.0,"completion":10.0}}}
    from double_miroir.app.usage.normalize import normalize_usage
    rate=allmodels_pack(model).cost_per_1k_tokens_usd
    assert rate==0.01
    usage=normalize_usage({"input_tokens":100,"output_tokens":10},provider="allmodels",cost_per_1k=rate)
    assert usage.cost_usd is None and usage.cost_source=="unknown"


def test_allmodels_materialization_preserves_identity_and_refuses_endpoint_override():
    service=ConnectionService()
    owner=uuid4()
    conn=service.add(kind="allmodels",api_key="fixture",models=["author/model@host-a","author/model@host-b"],profile_id=owner)
    p=materialize_provider(service,conn,model=conn.models[1])
    assert p.base_url==BASE_URL and p.pack.provider=="allmodels" and p.pack.model==conn.models[1]
    with pytest.raises(PolicyDeniedError):
        service.replace(conn.id,base_url="https://other.example",actor=owner)
    with pytest.raises(DomainError):
        service.replace(conn.id,models=["author/model@"],actor=owner)


def test_allmodels_public_routes_no_secret_no_write():
    from double_miroir.app.connections.discovery import discover_allmodels_routes
    from double_miroir.domain.errors import IsolationError
    service=ConnectionService()
    owner=uuid4()
    conn=service.add(kind="allmodels",api_key="fixture-secret",models=["author/model"],profile_id=owner)
    calls=[]
    def handler(req):
        calls.append(req)
        assert req.method=="GET" and req.url.path=="/or/models/author/model/endpoints"
        assert "authorization" not in req.headers
        return httpx.Response(200,json={"data":{"endpoints":[{"provider_id":"host-a"},{"provider":{"id":"host-b"}},{"provider_name":"display only"}]}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(IsolationError):
            discover_allmodels_routes(service,conn.id,uuid4(),"author/model",client=client)
        assert not calls
        result=discover_allmodels_routes(service,conn.id,owner,"author/model",client=client)
    assert result["providers"]==["host-a","host-b"]
    assert service.get(conn.id).revision==conn.revision
    assert service.get(conn.id).models==["author/model"]


def test_price_policy_survives_identity_and_bounds_both_wires():
    from double_miroir.adapters.providers.allmodels import price_limits
    identity="author/model@host-a~0.125~2.5"
    assert price_limits(identity)==(0.125,2.5)
    assert routing_body(identity)=={"model":"author/model","provider":{
        "only":["host-a"],"allow_fallbacks":False,
        "max_price":{"prompt":0.125,"completion":2.5}}}
    assert allmodels_pack(identity).cost_per_1k_tokens_usd==0.0025
    assert routing_body("author/model~1~3")["provider"]["sort"]=="price"
    for invalid in ["author/model~1", "author/model~-1~2", "author/model~NaN~2","author/model~0~0"]:
        with pytest.raises(DomainError):
            routing_body(invalid)


def test_allmodels_rich_catalog_lists_all_models_with_prices_without_key():
    from double_miroir.app.connections.discovery import discover_models
    service=ConnectionService()
    owner=uuid4()
    conn=service.add(kind="allmodels",api_key="fixture-secret",profile_id=owner)
    def handler(req):
        assert str(req.url)=="https://api.allmodels.io/or/models"
        assert "authorization" not in req.headers
        return httpx.Response(200,json={"data":[
            {"id":"a/first","pricing":{"prompt":"0.00000012","completion":"0.00000045"},"context_length":1000000},
            {"id":"b/second","pricing":{"prompt":"invalid"}},
        ]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result=discover_models(service,conn.id,owner,client=client)
    assert result["models"]==["a/first","b/second"]
    assert result["model_details"]["a/first"]["prompt_usd_per_million"]==0.12
    assert result["model_details"]["a/first"]["completion_usd_per_million"]==0.45
    assert result["model_details"]["b/second"]["prompt_usd_per_million"] is None
    assert service.get(conn.id).revision==conn.revision
