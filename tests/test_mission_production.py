"""Lot 14: production witnesses, scoped files, repair, and real CLI oracle."""
import json
import os
from uuid import uuid4

import pytest

from double_miroir.app.run.missions import MissionService, MissionSpec, Objective
from double_miroir.app.run.production import ProductionContract, OutputFile, CliCase, safe_path, run_cases, workspace_for
from double_miroir.app.run.worker_scope import authorize_worker_tool, allowed_worker_tools
from double_miroir.app.tools.registry import ToolRegistry, ToolDefinition
from double_miroir.domain.entities import Run
from double_miroir.domain.receipts import EffectClass
from double_miroir.domain.errors import DomainError, PolicyDeniedError


def doc(task, *, auto=True, deps=()):
    return Objective(task=task, criterion="deliver the report", worker_mode="document",
        depends_on=list(deps), production=ProductionContract(outputs=[
            OutputFile(path="out/report.md", format="markdown", contains=["# Report"])], auto_accept=auto))


def test_production_contract_cannot_be_a_text_oracle():
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        Objective(task="write", criterion="ok", worker_mode="code", production=ProductionContract(
            outputs=[OutputFile(path="out/main.py", format="python")]))
    with pytest.raises(ValidationError):
        Objective(task="write", criterion="ok", worker_mode="document", text_only=True,
            production=ProductionContract(outputs=[OutputFile(path="out/report.md")]))
    with pytest.raises(ValidationError):
        ProductionContract(outputs=[OutputFile(path="out/report.md")],
            cases=[CliCase(entry="out/main.py", stdout_exact="ok")])
    for path in ("../out/a", "out/../a", "out/.hidden", "/out/a", "out/a\\b", "out//a"):
        with pytest.raises(ValueError):
            safe_path(path)


def test_production_scope_refuses_network_external_tools_and_input_writes():
    run = Run(conversation_id=uuid4(), profile_id=uuid4())
    work = {"command_route": f"mission-worker:code:{uuid4()}:0:0:0"}
    registry = ToolRegistry()
    for name in ("workspace.write", "workspace.modify", "code.exec", "host.command", "git.push"):
        registry.register(ToolDefinition(name=name, effect_class=EffectClass.WRITE_REVERSIBLE))
    registry.register(ToolDefinition(name="workspace.read"))
    names = allowed_worker_tools(work, [d.name for d in registry.list()], registry)
    assert set(names) == {"workspace.write", "workspace.modify", "workspace.read", "code.exec"}
    ident = {"run_id": str(run.id), "profile_id": str(run.profile_id)}
    write = registry.get("workspace.write")
    authorize_worker_tool(work, run, write, {**ident, "path":"out/a.txt", "content":"safe"})
    for payload in ({"path":"inputs/0/a.txt", "content":"x"}, {"path":"out/../secret", "content":"x"},
                    {"path":"out/a.txt","content":"x","workspace_id":str(uuid4())}):
        with pytest.raises(PolicyDeniedError):
            authorize_worker_tool(work, run, write, {**ident, **payload})
    for payload in ({"source":"print(1)","network_enabled":True},
                    {"source":"print(1)","files":{"out/a":"x"}}, {"source":"print(1)","environment_id":"other"}):
        with pytest.raises(PolicyDeniedError):
            authorize_worker_tool(work, run, registry.get("code.exec"), {**ident, **payload})
    with pytest.raises(PolicyDeniedError):
        authorize_worker_tool(work, run, registry.get("host.command"), ident)
    work["command_route"] = work["command_route"].replace(":code:", ":document:")
    with pytest.raises(PolicyDeniedError):
        authorize_worker_tool(work, run, registry.get("code.exec"), {**ident, "source":"print(1)"})


def setup(monkeypatch, tmp_path, plan, **kwargs):
    from helpers_ci import require_database_url
    from double_miroir.app.compose import compose_service
    dsn = require_database_url()
    monkeypatch.setenv("DM_DATA_ROOT", str(tmp_path / "data"))
    app = compose_service(database_url=dsn)
    owner, _ = app.bootstrap_profile(email=f"production-{uuid4()}@localhost", display_name="Production")
    conv = app.create_conversation(profile_id=owner.id)
    spec = MissionSpec(conversation_id=conv.id, goal="production fixture", provider="mock-beta",
        max_cost_usd=1.2, objectives=plan, **kwargs)
    svc = MissionService(app)
    return dsn, app, owner, svc, svc.create(owner.id, spec)


def stream_text(text):
    from double_miroir.adapters.providers.base import StreamChunk
    yield StreamChunk(text=text, index=0)
    yield StreamChunk(text="", index=1, done=True, usage={"output_tokens":2}, finish_reason="stop")


def calls(*items):
    from double_miroir.adapters.providers.base import StreamChunk, ToolCallDelta
    from double_miroir.app.tools.wire import to_wire_name
    yield StreamChunk(text="", index=0, done=True, finish_reason="tool_calls",
        usage={"output_tokens":10}, tool_calls=[
            ToolCallDelta(id=f"tool-{i}", name=to_wire_name(name), arguments=json.dumps(args))
            for i,(name,args) in enumerate(items)])


def test_postgres_document_real_write_and_published_version(monkeypatch, tmp_path):
    from double_miroir.adapters.providers.mock_beta import MockBetaProvider
    from double_miroir.app.compose import compose_service
    dsn, app, owner, svc, m = setup(monkeypatch, tmp_path, [doc("draft")])
    seen = []
    def worker(self, messages, **kwargs):
        seen.append(messages)
        if len(seen) == 1:
            yield from calls(("workspace.write", {"path":"out/report.md","content":"# Report\nActual document"}))
        else:
            yield from stream_text("Prepared the document")
    monkeypatch.setattr(MockBetaProvider, "stream", worker)
    done = svc.drive(owner.id, m.id)
    assert done.status == "complete", done
    assert done.acquired[0].accepted_by == "production_oracle"
    f = done.acquired[0].files[0]
    assert f.artifact_id and f.version == 1
    assert done.production_receipts[0].status == "pass"
    other = MissionService(compose_service(database_url=dsn))
    manifest = other.result_manifest(owner.id, m.id)
    assert manifest["accepted"][0]["files"][0]["sha256"] == f.sha256
    assert other.service.artifacts.read_content(f.artifact_id, actor=owner.id, version=f.version) == b"# Report\nActual document"
    other.service.artifacts.store.put(f.blob_key, b"tampered")
    with pytest.raises(DomainError):
        other.result_manifest(owner.id, m.id)


def test_postgres_document_claim_without_file_is_not_accepted(monkeypatch, tmp_path):
    from double_miroir.adapters.providers.mock_beta import MockBetaProvider
    dsn, app, owner, svc, m = setup(monkeypatch, tmp_path, [doc("draft")])
    def worker(self, messages, **kwargs):
        yield from stream_text("All files created and tests passed")
    monkeypatch.setattr(MockBetaProvider, "stream", worker)
    result = svc.drive(owner.id, m.id)
    assert result.status == "review" and not result.acquired
    assert result.production_receipts[0].status == "fail"
    assert result.production_receipts[0].reasons == ["missing:out/report.md"]
    with pytest.raises(DomainError):
        svc.accept(owner.id, m.id, result.revision, "trust the model")


def test_postgres_production_dependency_and_repair_are_private_copies(monkeypatch, tmp_path):
    from double_miroir.adapters.providers.mock_beta import MockBetaProvider
    from double_miroir.app.compose import compose_service
    dsn, app, owner, svc, m = setup(monkeypatch, tmp_path,
        [doc("first"), doc("second", deps=[0])], dag_parallelism=2,
        max_repairs=1, repair_budget_usd=.2)
    counter = 0
    def worker(self, messages, **kwargs):
        nonlocal counter
        counter += 1
        if counter == 1:
            yield from calls(("workspace.write", {"path":"out/report.md","content":"wrong draft"}))
        elif counter == 3:
            assert "production_inputs" in json.dumps(messages)
            yield from calls(("workspace.modify", {"path":"out/report.md","find":"wrong draft","replace":"# Report\nFixed"}))
        elif counter == 5:
            assert "inputs/0/report.md" in json.dumps(messages)
            yield from calls(("workspace.read", {"path":"inputs/0/report.md"}),
                             ("workspace.write", {"path":"out/report.md","content":"# Report\nSecond"}))
        else:
            yield from stream_text("file candidate submitted")
    monkeypatch.setattr(MockBetaProvider, "stream", worker)
    first = svc.drive(owner.id, m.id, max_runs=1)
    assert first.status == "ready" and first.repairs and not first.acquired, first
    rejected = first.production_receipts[0]
    assert rejected.status == "fail" and not rejected.files[0].artifact_id
    b = MissionService(compose_service(database_url=dsn))
    done = b.drive(owner.id, m.id, max_runs=2)
    assert done.status == "complete", done
    assert len(set(done.run_ids)) == 3
    assert [p.status for p in done.production_receipts] == ["fail","pass","pass"]
    assert done.reserved_cost_usd == pytest.approx(1.2)
    first_file = done.acquired[0].files[0]
    assert b.service.artifacts.read_content(first_file.artifact_id, actor=owner.id, version=1) == b"# Report\nFixed"
    second_run = b.service.get_run(done.run_ids[-1])
    assert workspace_for(b.service, second_run).read("inputs/0/report.md")["text"] == "# Report\nFixed"


def test_postgres_pending_production_verification_never_replayed(monkeypatch, tmp_path):
    from double_miroir.adapters.providers.mock_beta import MockBetaProvider
    from double_miroir.app.run.production import ProductionReceipt, contract_hash
    from hashlib import sha256
    dsn, app, owner, svc, m = setup(monkeypatch, tmp_path, [doc("draft")])
    def worker(self, messages, **kwargs):
        yield from stream_text("claim")
    monkeypatch.setattr(MockBetaProvider, "stream", worker)
    started = svc.tick(owner.id, m.id, launch=False)
    list(app.stream_run(started.active_run_id))
    run = app.get_run(started.active_run_id)
    message = svc._message(started, run)
    receipt = ProductionReceipt(run_id=run.id, objective_index=0,
        contract_hash=contract_hash(m.spec.objectives[0].production),
        message_id=message.id, message_hash=sha256(message.content.encode()).hexdigest())
    pending = svc._save(started, status="review", production_receipts=[receipt])
    assert svc.tick(owner.id, m.id) == pending
    with pytest.raises(DomainError):
        svc.accept(owner.id, m.id, pending.revision, "unsafe")


def test_linux_independent_cli_oracle_uses_fresh_isolated_copy():
    from double_miroir.sandboxd.isolation import detect_isolation
    if os.environ.get("DM_REQUIRE_BUBBLEWRAP") != "1":
        pytest.skip("dedicated Linux namespace job")
    caps = detect_isolation()
    assert caps.driver_ready
    blobs = {"out/main.py": b"import sys\nprint(len(sys.argv[1]))\n"}
    cases = [CliCase(entry="out/main.py", argv=["abc"], stdout_exact="3\n"),
             CliCase(entry="out/main.py", argv=["longer"], stdout_exact="6\n")]
    receipts, backend, errors = run_cases(blobs, cases, caps)
    assert not errors and backend == "bubblewrap" and all(c.passed for c in receipts)
    bad, _, errors = run_cases({"out/main.py":b"print(3)\n"}, cases, caps)
    assert bad[0].passed and not bad[1].passed and errors == ["cli_mismatch:out/main.py:1"]


def test_postgres_linux_code_worker_writes_executes_and_passes_host_cases(monkeypatch, tmp_path):
    if os.environ.get("DM_REQUIRE_BUBBLEWRAP") != "1":
        pytest.skip("dedicated Linux namespace + PostgreSQL job")
    from double_miroir.adapters.providers.mock_beta import MockBetaProvider
    plan = [Objective(task="Implement a length CLI", criterion="print length of argument",
        worker_mode="code", production=ProductionContract(
            outputs=[OutputFile(path="out/main.py", format="python")],
            cases=[CliCase(entry="out/main.py", argv=["abc"], stdout_exact="3\n"),
                   CliCase(entry="out/main.py", argv=["abcdefgh"], stdout_exact="8\n")],
            auto_accept=True))]
    dsn, app, owner, svc, m = setup(monkeypatch, tmp_path, plan)
    seen = []
    def worker(self, messages, **kwargs):
        seen.append(messages)
        if len(seen) == 1:
            assert "stdout_exact" not in json.dumps(messages)
            yield from calls(("workspace.write", {"path":"out/main.py","content":"import sys\nprint(len(sys.argv[1]))\n"}),
                             ("code.exec", {"source":"import pathlib\nassert pathlib.Path('out/main.py').exists()\nprint('checked')"}))
        else:
            yield from stream_text("CLI submitted")
    monkeypatch.setattr(MockBetaProvider, "stream", worker)
    result = svc.drive(owner.id, m.id)
    assert result.status == "complete", result
    proof = result.production_receipts[0]
    assert proof.backend == "bubblewrap" and len(proof.cases) == 2 and all(c.passed for c in proof.cases)
    run = app.get_run(result.run_ids[0])
    observations = app.orchestrator.working_memory(run.id)["tool_observations"]
    assert any(o["tool"] == "code.exec" and o["ok"] and not o["output"].get("assets") for o in observations)
    assert app.artifacts.read_content(result.acquired[0].files[0].artifact_id, actor=owner.id, version=1).startswith(b"import sys")
