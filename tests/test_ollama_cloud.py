import httpx
import pytest
from uuid import uuid4
from double_miroir.adapters.providers.ollama_cloud import cloud_pack, BASE_URL
from double_miroir.app.connections.service import ConnectionService
from double_miroir.app.connections.materialize import materialize_provider
from double_miroir.app.connections.discovery import discover_models
from double_miroir.app.usage.normalize import normalize_usage
from double_miroir.domain.errors import PolicyDeniedError


def test_cloud_distinct_from_local_and_catalog():
    svc=ConnectionService()
    owner=uuid4()
    c=svc.add(kind="ollama-cloud",api_key="fixture",profile_id=owner,models=["gemma4:31b"])
    p=materialize_provider(svc,c)
    assert p.base_url==BASE_URL and p.pack.provider=="ollama-cloud"
    assert p.pack.data_residency!="local" and p.pack.cost_per_1k_tokens_usd==0.0004
    def handler(req):
        assert str(req.url)==BASE_URL+"/models"
        assert req.headers["authorization"]=="Bearer fixture"
        return httpx.Response(200,json={"data":[{"id":"gemma4:31b"},{"id":"unknown-model"}]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert discover_models(svc,c.id,owner,client=client)["models"]==["gemma4:31b","unknown-model"]
    assert not cloud_pack("unknown-model").available
    with pytest.raises(PolicyDeniedError):
        svc.replace(c.id,base_url="https://other.example",actor=owner)


def test_cloud_price_is_estimate_not_local_free():
    usage=normalize_usage({"prompt_tokens":1000000,"completion_tokens":1000000},
        provider="ollama-cloud",model="gemma4:31b",cost_per_1k=0.0004)
    assert usage.cost_usd==pytest.approx(0.54)
    assert usage.cost_source=="tariff_estimate"
