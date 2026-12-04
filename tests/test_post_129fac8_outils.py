"""Étape 2 — formats fournisseurs / chaîne d'outils (post-129fac8).

Reproduit puis protège : project_id absent hors projet, research.deep
question vs query, annonce sans auto-run, tool_call_id, noms wire,
endpoint simulé strict, dialectes OpenAI/Anthropic/Gemini.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from double_miroir.adapters.providers.base import ToolCallDelta
from double_miroir.adapters.providers.packs import anthropic_pack, gemini_pack, openai_pack
from double_miroir.adapters.providers.tool_dialect import (
    continuation_after_tools,
    prepare_tools_for_pack,
)
from double_miroir.app.conversation.intake import IntentRoute
from double_miroir.app.tools.builtin import build_read_tool_stack
from double_miroir.app.tools.execution_allowlist import CHAT_SUPPORTED_TOOLS
from double_miroir.app.tools.schema_validate import SchemaValidationError, validate_against_schema
from double_miroir.app.tools.wire import (
    assert_wire_roundtrip,
    correlation_report,
    from_wire_name,
    inject_host_identity,
    is_legal_wire_name,
    normalize_tool_arguments,
    omit_absent,
    placeholder_differs_from_result,
    sourced_preload_message,
    to_wire_name,
)


def test_project_id_null_hors_projet_stays_absent():
    """Absents restent absents — pas de null qui casse le schéma string."""
    run_id, profile_id = uuid4(), uuid4()
    payload = inject_host_identity(
        {"query": "Mars", "project_id": "forged-by-model"},
        run_id=run_id,
        profile_id=profile_id,
        project_id=None,
    )
    assert "project_id" not in payload
    assert payload["run_id"] == str(run_id)
    assert payload["profile_id"] == str(profile_id)
    # Strict schema: null project_id was rejected before the omit fix.
    stack = build_read_tool_stack()
    schema = stack.registry.get("search.cited").input_schema
    validate_against_schema(payload, schema)
    with pytest.raises(SchemaValidationError):
        validate_against_schema({"query": "Mars", "project_id": None}, schema)


def test_host_identity_overwrites_model_forgery():
    real_run, real_profile, real_project = uuid4(), uuid4(), uuid4()
    stamped = inject_host_identity(
        {
            "query": "x",
            "run_id": "00000000-0000-0000-0000-000000000000",
            "profile_id": "11111111-1111-1111-1111-111111111111",
            "project_id": "22222222-2222-2222-2222-222222222222",
        },
        run_id=real_run,
        profile_id=real_profile,
        project_id=real_project,
    )
    assert stamped["run_id"] == str(real_run)
    assert stamped["profile_id"] == str(real_profile)
    assert stamped["project_id"] == str(real_project)


def test_research_deep_query_alias_maps_to_question():
    """Auto-run used to send only ``query`` → schema_invalid on required question."""
    stack = build_read_tool_stack()
    raw = omit_absent(
        inject_host_identity(
            {"query": "Mars documentaire"},
            run_id=uuid4(),
            profile_id=uuid4(),
            project_id=None,
        )
    )
    # Before normalize: missing question.
    with pytest.raises(SchemaValidationError):
        validate_against_schema(raw, stack.registry.get("research.deep").input_schema)
    fixed = normalize_tool_arguments("research.deep", raw)
    assert fixed["question"] == "Mars documentaire"
    validate_against_schema(fixed, stack.registry.get("research.deep").input_schema)
    inv = stack.invoker.invoke(
        "research.deep",
        fixed,
        run_id=uuid4(),
        idempotency_key="deep-q",
        allowed_tools=["research.deep"],
    )
    assert inv.output and inv.output.get("ok") is True
    assert inv.output.get("tool") == "research.deep"


def test_announce_research_deep_without_autorun():
    intent = IntentRoute(recherche_web=True, conversationnelle=False, urgence_outils="haute")
    assert intent.tool_names() == ["search.cited"]
    assert "research.deep" in intent.announced_tool_names()


def test_wire_names_search_cited_and_research_deep_reversible():
    for name in ("search.cited", "research.deep"):
        assert name in CHAT_SUPPORTED_TOOLS
        assert assert_wire_roundtrip(name) == name.replace(".", "-")
        assert from_wire_name(to_wire_name(name)) == name


def test_illegal_wire_name_dropped_from_pack_and_sentinel():
    assert not is_legal_wire_name("search_cited")
    assert not is_legal_wire_name("Search.Cited")
    assert not is_legal_wire_name("")
    with pytest.raises(ValueError):
        to_wire_name("search_cited")
    prepared = prepare_tools_for_pack(
        openai_pack(model="gpt-4o"),
        [
            ("search_cited", "bad", {"type": "object", "properties": {}}),
            ("search.cited", "ok", {"type": "object", "properties": {"query": {"type": "string"}}}),
        ],
    )
    names = [t["function"]["name"] for t in prepared]
    assert names == ["search-cited"]


def test_strict_simulated_endpoint_rejects_query_only_deep():
    """Endpoint simulé strict = validate_against_schema avant invoke."""
    stack = build_read_tool_stack()
    schema = stack.registry.get("research.deep").input_schema

    def strict_endpoint(name: str, body: dict) -> dict:
        validate_against_schema(body, stack.registry.get(name).input_schema)
        return stack.invoker.invoke(
            name, body, run_id=uuid4(), idempotency_key=f"strict-{name}", allowed_tools=[name]
        ).output or {}

    with pytest.raises(SchemaValidationError):
        strict_endpoint("research.deep", {"query": "Mars"})
    ok = strict_endpoint(
        "research.deep",
        normalize_tool_arguments("research.deep", {"query": "Mars", "question": "Mars"}),
    )
    assert ok.get("ok") is True


def test_dialects_openai_anthropic_gemini_correlate_by_call_id():
    calls = [
        ToolCallDelta(id="call_a", name="search.cited", arguments='{"query":"a"}'),
        ToolCallDelta(id="call_b", name="search.cited", arguments='{"query":"b"}'),
    ]
    obs = [
        {"tool": "search.cited", "call_id": "call_a", "ok": True, "output": {"hits": [1]}},
        {"tool": "search.cited", "call_id": "call_b", "ok": True, "output": {"hits": [2]}},
    ]
    oa = continuation_after_tools(openai_pack(model="gpt-4o"), tool_calls=calls, observations=obs)
    assert oa[1]["tool_call_id"] == "call_a"
    assert oa[2]["tool_call_id"] == "call_b"
    assert "call_a" in oa[1]["content"] and "hits" in oa[1]["content"]
    assert "call_b" in oa[2]["content"]
    an = continuation_after_tools(
        anthropic_pack(model="claude-sonnet-4-5"), tool_calls=calls, observations=obs
    )
    assert an[1]["content"][0]["tool_use_id"] == "call_a"
    ge = continuation_after_tools(
        gemini_pack(model="gemini-2.0-flash"), tool_calls=calls, observations=obs
    )
    assert ge[1]["parts"][0]["functionResponse"]["id"] == "call_a"
    assert ge[1]["parts"][1]["functionResponse"]["id"] == "call_b"


def test_sentinel_orphan_tool_missing_call_id():
    calls = [ToolCallDelta(id="", name="search.cited", arguments='{"query":"x"}')]
    obs = [{"tool": "search.cited", "call_id": "only-obs", "ok": True, "output": {}}]
    report = correlation_report(calls, obs)
    assert report["missing_call_ids"] == [0]
    assert "only-obs" in report["orphan_observations"]
    cont = continuation_after_tools(openai_pack(model="gpt-4o"), tool_calls=calls, observations=obs)
    # Missing id → refused result, not a forged successful correlation.
    assert "missing_tool_call_id" in cont[1]["content"]


def test_sentinel_duplicate_tool_call_id():
    calls = [
        ToolCallDelta(id="dup", name="search.cited", arguments='{"query":"a"}'),
        ToolCallDelta(id="dup", name="files.read", arguments='{"filename":"a.txt"}'),
    ]
    obs = [
        {"tool": "search.cited", "call_id": "dup", "ok": True, "output": {"hits": [1]}},
        {"tool": "files.read", "call_id": "dup", "ok": True, "output": {"text": "A"}},
    ]
    report = correlation_report(calls, obs)
    assert "dup" in report["duplicate_call_ids"]
    cont = continuation_after_tools(openai_pack(model="gpt-4o"), tool_calls=calls, observations=obs)
    assert "duplicate tool_call_id" in cont[1]["content"]
    assert "duplicate tool_call_id" in cont[2]["content"]


def test_sentinel_placeholder_differs_from_result():
    placeholder = "[tool:search.cited pending]"
    result = '{"ok": true, "hits": [{"uri": "https://example.test"}]}'
    assert placeholder_differs_from_result(placeholder, result)
    assert not placeholder_differs_from_result(result, result)


def test_preload_is_sourced_data_not_native_tool_role():
    msg = sourced_preload_message(
        {"tool": "search.cited", "call_id": "c1", "ok": True, "output": {"hits": []}}
    )
    assert msg["role"] == "user"
    assert msg["layer"] == "data"
    assert "SOURCED TOOL DATA" in msg["content"]
    assert msg.get("tool_call_id") is None
