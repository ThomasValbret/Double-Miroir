"""Offline contract and restart regressions for consolidation C."""
import copy
import pytest

from double_miroir.app.tools.schema_validate import SchemaValidationError, validate_against_schema, validate_schema
from double_miroir.app.conversation.postprocess_state import make_plan, run_phase
from double_miroir.domain.errors import BudgetExceededError


SCHEMA = {"type": "object", "required": ["items"], "additionalProperties": False,
          "properties": {"items": {"type": "array", "minItems": 1, "uniqueItems": True,
                         "items": {"type": "object", "required": ["n", "mode"],
                                   "additionalProperties": False,
                                   "properties": {"n": {"type": "integer", "minimum": 1, "maximum": 3},
                                                  "mode": {"enum": ["read", "write"]}}}}}}


def test_nested_valid_contract():
    validate_against_schema({"items": [{"n": 2, "mode": "read"}]}, SCHEMA)


@pytest.mark.parametrize("payload", [
    {"items": []},
    {"items": [{"n": 0, "mode": "read"}]},
    {"items": [{"n": 4, "mode": "read"}]},
    {"items": [{"n": 2, "mode": "bad"}]},
    {"items": [{"n": True, "mode": "read"}]},
    {"items": [{"n": 2, "mode": "read", "extra": 0}]},
    {"items": [{"n": 2, "mode": "read"}, {"n": 2, "mode": "read"}]},
    {"items": [{"n": 2}]},
    {"items": [], "other": 1},
    [],
])
def test_nested_invalid_contract(payload):
    with pytest.raises(SchemaValidationError):
        validate_against_schema(payload, SCHEMA)


def test_local_reference_and_combinators():
    schema = {"type": "object", "$defs": {"positive": {"type": "integer", "minimum": 1}},
              "properties": {"x": {"oneOf": [{"$ref": "#/$defs/positive"}, {"const": "auto"}]}}}
    validate_against_schema({"x": 1}, schema)
    validate_against_schema({"x": "auto"}, schema)
    with pytest.raises(SchemaValidationError):
        validate_against_schema({"x": 0}, schema)


@pytest.mark.parametrize("ref", ["https://example.invalid/a.json", "file:///etc/passwd"])
def test_external_refs_rejected(ref):
    with pytest.raises(SchemaValidationError):
        validate_schema({"$ref": ref})


@pytest.mark.parametrize("value", [float("nan"), float("inf"), (1, 2), {1: "not JSON"}])
def test_non_json_values_rejected(value):
    with pytest.raises(SchemaValidationError):
        validate_against_schema({"x": value}, {})


def test_phase_receipt_before_effect_and_no_replay():
    plan = make_plan(presentation=True, memory=True, compaction=False)
    events = []
    def persist(phase, row):
        events.append((phase, row["status"]))
    def action():
        assert events[-1] == ("memory", "running")
        events.append("effect")
    assert run_phase(plan, "memory", action, persist) == "done"
    assert run_phase(copy.deepcopy(plan), "memory", action, persist) == "done"
    assert events == [("memory", "running"), "effect", ("memory", "done")]


def test_crash_recovery_marks_uncertain_and_continues_pending():
    plan = make_plan(presentation=True, memory=True, compaction=True)
    plan["phases"]["memory"]["status"] = "running"
    seen = []
    assert run_phase(plan, "memory", lambda: pytest.fail("must not replay"),
                     lambda p, r: seen.append((p, r["status"]))) == "uncertain"
    assert run_phase(plan, "compaction", lambda: seen.append("compact"),
                     lambda p, r: seen.append((p, r["status"]))) == "done"
    assert seen == [("memory", "uncertain"), ("compaction", "running"), "compact", ("compaction", "done")]


def test_persistence_failure_prevents_dispatch():
    plan = make_plan(presentation=True, memory=False, compaction=False)
    def persist(*args):
        raise OSError("storage unavailable")
    with pytest.raises(OSError):
        run_phase(plan, "presentation", lambda: pytest.fail("must not dispatch"), persist)


def test_failure_and_budget_are_distinct():
    plan = make_plan(presentation=True, memory=True, compaction=False)
    def fail():
        raise ValueError("private content")
    def budget():
        raise BudgetExceededError("cap")
    assert run_phase(plan, "presentation", fail, lambda *args: None) == "failed"
    assert run_phase(plan, "memory", budget, lambda *args: None) == "skipped_budget"
    assert plan["phases"]["presentation"]["reason"] == "ValueError"
