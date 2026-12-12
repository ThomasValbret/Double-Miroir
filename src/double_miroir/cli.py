"""Minimal CLI: version, demo run, serve, evals list, migrations."""

from __future__ import annotations

import argparse
import sys
from uuid import uuid4

from double_miroir import __version__
from double_miroir.app.run import RunOrchestrator
from double_miroir.domain.states import RunState


def cmd_version(_: argparse.Namespace) -> int:
    print(f"double-miroir {__version__}")
    return 0


def cmd_demo_run(_: argparse.Namespace) -> int:
    """Exercise the in-memory orchestrator through a short happy path."""
    orch = RunOrchestrator()
    run = orch.create_run(
        conversation_id=uuid4(),
        profile_id=uuid4(),
        goal="Smoke demo: reach SYNTHESIZE without tools",
    )
    path = [
        RunState.CONTEXTUALIZE,
        RunState.PLAN,
        RunState.SYNTHESIZE,
        RunState.FINAL_VERIFY,
        RunState.COMMIT_MEMORY,
        RunState.COMPLETE,
    ]
    for state in path:
        orch.advance(run.id, state)
    run = orch.get(run.id)
    events = orch.journal.list_events(run.id)
    print(f"run_id={run.id}")
    print(f"state={run.state.value}")
    print(f"steps_used={run.budget.steps_used}")
    print(f"events={len(events)} last_seq={orch.journal.last_seq(run.id)}")
    return 0


def cmd_demo_chat(_: argparse.Namespace) -> int:
    """End-to-end conversational slice with mock-alpha streaming."""
    from double_miroir.app.conversation import ConversationService

    svc = ConversationService()
    profile, _ = svc.bootstrap_profile(
        email="demo@example.com",
        display_name="Demo",
        instructions="Be brief.",
    )
    project = svc.create_project(
        owner_profile_id=profile.id,
        name="Demo project",
        instructions="Project tone: technical.",
    )
    conv = svc.create_conversation(
        profile_id=profile.id,
        project_id=project.id,
        title="Demo chat",
    )
    run, _msg = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="Explain checkpoints",
        provider="mock-alpha",
    )
    tokens: list[str] = []
    for event in svc.stream_run(run.id):
        if event.event_type == "message.token":
            tokens.append(str(event.payload.get("text", "")))
    run = svc.get_run(run.id)
    print(f"run_id={run.id}")
    print(f"provider={run.provider} model={run.model}")
    print(f"state={run.state.value}")
    print(f"assistant={''.join(tokens)}")
    print(f"events={svc.orchestrator.journal.last_seq(run.id)}")
    return 0


def cmd_demo_read(_: argparse.Namespace) -> int:
    """Phase-3 smoke: cited search, file read, artifact, context assembly."""
    from double_miroir.app.context import ContextBuilder
    from double_miroir.app.tools import build_read_tool_stack
    from double_miroir.domain.entities import ArtifactKind, Profile, Project

    stack = build_read_tool_stack()
    profile = Profile(account_id=__import__("uuid").uuid4(), display_name="Demo")
    project = Project(owner_profile_id=profile.id, name="Read demo")

    search = stack.invoker.invoke(
        "search.cited",
        {
            "query": "assembly hash",
            "profile_id": str(profile.id),
            "project_id": str(project.id),
        },
        idempotency_key="demo-search",
    )
    stack.files.put_fixture(
        "brief.md",
        b"# Brief\n\nCitations must match retrieved spans.\n",
    )
    file_read = stack.invoker.invoke(
        "files.read",
        {
            "filename": "brief.md",
            "profile_id": str(profile.id),
            "project_id": str(project.id),
        },
        idempotency_key="demo-file",
    )
    art, ver = stack.artifacts.create(
        profile_id=profile.id,
        project_id=project.id,
        title="Canvas notes",
        content="Artifact content stays outside messages.",
        kind=ArtifactKind.CANVAS,
    )
    assembly = ContextBuilder(
        evidence=stack.evidence,
        artifacts=stack.artifacts,
    ).build(
        profile=profile,
        project=project,
        artifact_ids=[art.id],
        tool_schemas=[t.name for t in stack.registry.list()],
    )
    print(f"search_hits={search.output.get('hit_count')}")
    print(f"file_ok={file_read.output.get('ok')} untrusted={file_read.output.get('untrusted')}")
    print(f"artifact={art.id} v{ver.version} ref={ver.content_ref}")
    print(f"assembly_hash={assembly.assembly_hash}")
    print(f"blocks={len(assembly.blocks)} evidence_entries={len(stack.evidence.list_entries())}")
    return 0


def cmd_demo_exec(_: argparse.Namespace) -> int:
    """Phase-4 smoke: sandbox exec, task branch, secrets/tests, approval before push."""
    from uuid import uuid4

    from double_miroir.app.tools import build_execution_tool_stack
    from double_miroir.domain.errors import PolicyDeniedError

    stack = build_execution_tool_stack()
    iso = stack.invoker.invoke(
        "sandbox.isolation_status",
        {},
        idempotency_key="demo-iso",
    )
    env = stack.invoker.invoke(
        "sandbox.env.create",
        {"recipe": "python-basic"},
        idempotency_key="demo-env",
    )
    code = stack.invoker.invoke(
        "code.exec",
        {"source": "print(2 + 2)\n"},
        idempotency_key="demo-code",
    )
    branch = stack.invoker.invoke(
        "git.branch",
        {"branch": "cursor/demo-task-9d30"},
        idempotency_key="demo-branch",
    )
    task_id = branch.output["task_id"]
    stack.invoker.invoke(
        "git.write",
        {
            "task_id": task_id,
            "path": "hello.py",
            "content": "def add(a, b):\n    return a + b\n",
        },
        idempotency_key="demo-write",
    )
    stack.invoker.invoke(
        "git.write",
        {
            "task_id": task_id,
            "path": "test_smoke.py",
            "content": "from hello import add\nassert add(2, 2) == 4\nprint('ok')\n",
        },
        idempotency_key="demo-write-test",
    )
    diff = stack.invoker.invoke(
        "git.diff",
        {"task_id": task_id, "summary": "add hello.py helper"},
        idempotency_key="demo-diff",
    )
    secrets = stack.invoker.invoke(
        "git.secrets_scan",
        {"task_id": task_id},
        idempotency_key="demo-secrets",
    )
    tests = stack.invoker.invoke(
        "git.run_tests",
        {"task_id": task_id},
        idempotency_key="demo-tests",
    )
    commit = stack.invoker.invoke(
        "git.commit",
        {"task_id": task_id, "message": "feat: hello helper"},
        idempotency_key="demo-commit",
    )
    run_id = uuid4()
    # Push toward protected main without approval must fail.
    denied = False
    try:
        stack.invoker.invoke(
            "git.push",
            {"task_id": task_id, "target_branch": "main"},
            idempotency_key="demo-push-denied",
        )
    except PolicyDeniedError:
        denied = True
    approval = stack.invoker.invoke(
        "git.request_push_approval",
        {"task_id": task_id, "run_id": str(run_id), "target_branch": "main"},
        idempotency_key="demo-approval-req",
    )
    stack.invoker.invoke(
        "git.decide_approval",
        {"approval_id": approval.output["approval_id"], "approved": True},
        idempotency_key="demo-approval-ok",
    )
    pushed = stack.invoker.invoke(
        "git.push",
        {
            "task_id": task_id,
            "target_branch": "main",
            "approval_id": approval.output["approval_id"],
        },
        idempotency_key="demo-push-ok",
    )
    # Task-branch push (non-protected) needs no Approval.
    task_push = stack.invoker.invoke(
        "git.push",
        {"task_id": task_id},
        idempotency_key="demo-push-task",
    )
    stack.git.close()
    print(f"isolation={iso.output.get('backend')} microvm={iso.output.get('microvm_available')}")
    print(f"env={env.output['environment']['image_ref']}")
    print(f"code_ok={code.output.get('ok')} stdout={code.output.get('stdout', '').strip()!r}")
    print(f"branch={branch.output.get('branch')} hooks_auto={branch.output['hooks']['auto_execute_hooks']}")
    print(f"diff_files={diff.output['review']['files_changed']}")
    print(f"secrets_clean={secrets.output.get('clean')} tests_passed={tests.output.get('tests_passed')}")
    print(f"commit={commit.output['commit']['id']} hooks_skipped={commit.output['hooks']['action']}")
    print(f"push_denied_without_approval={denied}")
    print(f"push_protected_ok={pushed.output.get('ok')} simulated={pushed.output.get('simulated_remote')}")
    print(f"push_task_ok={task_push.output.get('ok')}")
    return 0


def cmd_demo_memory(_: argparse.Namespace) -> int:
    """Phase-5 smoke: memory taxonomy/ACL + connector sync/revoke + context."""
    from uuid import uuid4

    from double_miroir.app.connectors import ConnectorService
    from double_miroir.app.context import ContextBuilder
    from double_miroir.app.memory import MemoryService
    from double_miroir.domain.entities import (
        ConnectorKind,
        MemoryKind,
        PreferenceOrigin,
        Profile,
        Project,
    )
    from double_miroir.domain.errors import IsolationError

    mem = MemoryService()
    alice, bob = uuid4(), uuid4()
    project = uuid4()
    mem.write(
        actor=alice,
        profile_id=alice,
        kind=MemoryKind.SEMANTIC,
        content="Prefer French answers",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key="pref:lang",
    )
    contradicted = mem.write(
        actor=alice,
        profile_id=alice,
        kind=MemoryKind.SEMANTIC,
        content="Prefer English answers",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key="pref:lang",
    )
    winner = mem.resolve_contradiction(
        actor=alice, winner_id=contradicted.item.id
    )
    mem.write(
        actor=alice,
        profile_id=alice,
        kind=MemoryKind.PROJECT,
        content="Project uses hexagonal layout",
        project_id=project,
        subject_key="proj:arch",
    )
    leak_blocked = False
    try:
        mem.search(actor=bob, profile_id=alice, query="French")
    except IsolationError:
        leak_blocked = True

    evidence_shared = None
    connectors = ConnectorService()
    c = connectors.connect(
        actor=alice,
        profile_id=alice,
        provider_name="calendar-stub",
        kind=ConnectorKind.CALENDAR,
        project_id=project,
    )
    oauth_stub = c.oauth_handle.startswith("oauth-stub:")
    scopes = list(c.scopes)
    connectors.seed_remote_items(
        c.id,
        [{"title": "Standup", "text": "Daily standup at 10:00"}],
        actor=alice,
    )
    sync = connectors.sync_incremental(c.id, actor=alice)
    propagated = connectors.propagate_source_acl(
        c.id, actor=alice, source_acl={"team": "core"}
    )
    deleted = connectors.delete_synced_data(c.id, actor=alice)
    revoked = connectors.revoke(c.id, actor=alice)
    evidence_shared = connectors.evidence

    profile = Profile(id=alice, account_id=uuid4(), display_name="Alice")
    proj = Project(id=project, owner_profile_id=alice, name="Demo")
    assembly = ContextBuilder(memory=mem, evidence=evidence_shared).build(
        profile=profile,
        project=proj,
    )
    exported = mem.export(actor=alice, profile_id=alice, project_id=project)
    print(f"contradiction_pending={contradicted.pending_resolution} winner_v={winner.version}")
    print(f"cross_profile_blocked={leak_blocked}")
    print(f"connector_scopes={scopes} oauth_stub={oauth_stub}")
    print(f"sync_items={sync.items_fetched} acl_propagated={len(propagated)} deleted={deleted}")
    print(f"revoked={revoked.status.value} handle_cleared={revoked.oauth_handle == ''}")
    print(f"export_rows={len(exported)} assembly_hash={assembly.assembly_hash}")
    print(
        f"memory_blocks="
        f"{sum(1 for b in assembly.blocks if b.bucket.value == 'memory')}"
    )
    return 0


def cmd_demo_research(_: argparse.Namespace) -> int:
    """Phase-6 deep research + multimodal stubs smoke path."""
    from uuid import uuid4

    from double_miroir.app.tools import build_phase6_tool_stack
    from double_miroir.domain.entities import Profile, Project, ResearchBudget

    stack = build_phase6_tool_stack()
    profile_id = uuid4()
    project_id = uuid4()
    run_id = uuid4()

    # Tight budget first → checkpointed stop, then resume with higher limits.
    tight = ResearchBudget(max_queries=2, max_steps=4, max_cost_usd=0.05, min_coverage=0.99)
    first = stack.research.run(
        "How do durable research checkpoints and untrusted citations work?",
        run_id=run_id,
        profile_id=profile_id,
        project_id=project_id,
        budget=tight,
    )
    job = stack.workers.get(first.job_id)
    resumed = stack.research.run(
        first.question,
        run_id=run_id,
        profile_id=profile_id,
        project_id=project_id,
        budget=ResearchBudget(max_queries=12, max_steps=16, max_cost_usd=0.5, min_coverage=0.6),
        job_id=first.job_id,
    )

    img = stack.invoker.invoke(
        "image.generate",
        {"prompt": "diagram of coverage matrix", "profile_id": str(profile_id)},
        run_id=run_id,
    )
    tts = stack.invoker.invoke(
        "audio.tts",
        {"text": "Research complete.", "profile_id": str(profile_id)},
        run_id=run_id,
    )
    voice_open = stack.invoker.invoke(
        "voice.open",
        {"profile_id": str(profile_id)},
        run_id=run_id,
    )
    session_id = voice_open.output["session"]["id"]
    stack.invoker.invoke(
        "voice.speak",
        {"session_id": session_id, "text": "Hello from the voice stub."},
        run_id=run_id,
    )
    interrupted = stack.invoker.invoke(
        "voice.interrupt",
        {"session_id": session_id, "reason": "barge_in"},
        run_id=run_id,
    )
    transcript = stack.invoker.invoke(
        "audio.transcribe",
        {"audio_ref": "stub://audio/demo.wav", "profile_id": str(profile_id)},
        run_id=run_id,
    )

    profile = Profile(id=profile_id, account_id=uuid4(), display_name="Researcher")
    project = Project(id=project_id, owner_profile_id=profile_id, name="Phase6")
    assembly = stack.context.build(
        profile=profile,
        project=project,
        run_id=run_id,
        tool_schemas=["research.deep", "image.generate", "voice.interrupt"],
    )
    evidence_count = len(stack.evidence.list_entries(run_id=run_id))
    print(f"first_stop={first.stop_reason.value} first_status={job.status.value}")
    print(
        f"resume_stop={resumed.stop_reason.value} "
        f"coverage={resumed.coverage.coverage_ratio():.2f} "
        f"families={resumed.families_used} checkpoints={resumed.checkpoints}"
    )
    print(f"contradictions={len(resumed.contradictions)} evidence={evidence_count}")
    print(
        f"image_stub={img.output.get('stub')} "
        f"tts_ref={tts.output.get('media', {}).get('content_ref', '')[:32]}"
    )
    print(
        f"voice_interrupted={interrupted.output.get('interrupted')} "
        f"transcript_untrusted={transcript.output.get('untrusted')}"
    )
    print(
        f"assembly_hash={assembly.assembly_hash} "
        f"evidence_blocks="
        f"{sum(1 for b in assembly.blocks if b.bucket.value == 'evidence')}"
    )
    return 0


def cmd_demo_ops(_: argparse.Namespace) -> int:
    """Phase-7 smoke: routing, failover, collaboration ACL, quotas/export."""
    from double_miroir.adapters.providers import ProviderGateway
    from double_miroir.app.collaboration import CollaborationService
    from double_miroir.app.ops import QuotaService, RetentionService
    from double_miroir.app.providers import ProviderFailover, ProviderRouter
    from double_miroir.app.run import RunOrchestrator
    from double_miroir.domain.entities import (
        CollaborationRole,
        Project,
        ReviewStatus,
        RoutingPreference,
        SpaceKind,
    )
    from double_miroir.domain.states import RunState

    gateway = ProviderGateway()
    router = ProviderRouter(gateway)
    quality = router.route(RoutingPreference(prefer_quality=1.0, max_risk=1.0))
    cheap = router.route(RoutingPreference(prefer_quality=0.0, max_risk=1.0))
    print(f"route_quality={quality.provider} route_cheap={cheap.provider}")

    orch = RunOrchestrator()
    profile_id = uuid4()
    run = orch.create_run(
        conversation_id=uuid4(),
        profile_id=profile_id,
        goal="Failover with portable checkpoint",
    )
    gateway.bind_run(run.id, "mock-alpha")
    run = orch.update_run(
        run.model_copy(update={"provider": "mock-alpha", "model": "alpha-echo"})
    )
    orch.working_memory(run.id)["required_tools"] = ["search.cited"]
    orch.working_memory(run.id)["validated_decisions"] = ["keep citations"]
    orch.advance(run.id, RunState.CONTEXTUALIZE)
    orch.advance(run.id, RunState.PLAN)
    gateway.mark_unavailable("mock-alpha")
    fo = ProviderFailover(orchestrator=orch, gateway=gateway)
    result = fo.failover(
        run.id,
        reason="demo_outage",
        prefs=RoutingPreference(
            require_tools=["search.cited"],
            max_risk=1.0,
            exclude_providers=["mock-alpha"],
        ),
    )
    print(
        f"failover {result.source_run.provider}->{result.new_run.provider} "
        f"degradation={result.degradation.message if result.degradation else 'none'}"
    )

    collab = CollaborationService()
    owner = profile_id
    peer = uuid4()
    space = collab.create_space(owner_profile_id=owner, name="Ops team", kind=SpaceKind.TEAM)
    project = Project(owner_profile_id=owner, name="Phase7")
    collab.register_project(project, space_id=space.id)
    collab.share_project(
        project.id, actor=owner, profile_id=peer, role=CollaborationRole.ADMIN
    )
    review = collab.open_review(project.id, actor=peer, title="Rotate providers")
    collab.decide_review(review.id, actor=owner, status=ReviewStatus.APPROVED)
    approval = collab.request_approval(
        project.id, actor=peer, action_summary="Accept failover run", review_id=review.id
    )
    decided = collab.decide_approval(approval.id, actor=owner, approve=True)
    print(f"collab_approval={decided.status.value} members={len(collab.list_members(project.id, actor=owner))}")

    quotas = QuotaService()
    bucket = quotas.ensure_bucket(profile_id, max_requests=10, max_cost_usd=1.0)
    quotas.consume(profile_id, cost_usd=0.01, route="demo")
    snap = quotas.snapshot(profile_id)
    retention = RetentionService()
    retention.set_policy(profile_id=profile_id, retain_days=30)
    retention.put_record(
        key="demo",
        profile_id=profile_id,
        project_id=project.id,
        payload={"failover_to": result.new_run.provider},
    )
    export = retention.export(
        actor=profile_id,
        profile_id=profile_id,
        project_id=project.id,
        audit=collab.audit_trail(),
    )
    print(
        f"quota_requests={snap.requests_used}/{bucket.max_requests} "
        f"export_records={len(export['records'])} "
        f"audit={len(collab.audit_trail())}"
    )
    costs = orch.record_cost(
        result.new_run.id,
        0.002,
        label="model",
        provider=result.new_run.provider,
        step="failover",
    )
    summary = orch.costs.summary(result.new_run.id)
    print(f"cost_total={summary.total_usd} by_provider={summary.by_provider}")
    del costs
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import os

    import uvicorn

    from double_miroir.adapters.http import create_app

    kwargs: dict = {
        "host": args.host,
        "port": args.port,
        "log_level": "info",
    }
    if args.tls or args.ssl_certfile:
        os.environ["DM_TLS"] = "1"
        cert = args.ssl_certfile
        key = args.ssl_keyfile
        if not cert or not key:
            raise SystemExit("--tls requires --ssl-certfile and --ssl-keyfile")
        kwargs["ssl_certfile"] = cert
        kwargs["ssl_keyfile"] = key
    dsn = os.environ.get("DATABASE_URL")
    if not dsn and os.environ.get("DM_REQUIRE_DATABASE") == "1":
        raise SystemExit("Durable DATABASE_URL required")
    if dsn:
        from double_miroir.adapters.persistence.postgres import Postgres, migration_status
        from double_miroir.adapters.persistence.migration_catalog import require_compatible
        pg = Postgres(dsn)
        try:
            require_compatible(migration_status(pg), current=True)
        finally:
            pg.close()
    uvicorn.run(create_app(), **kwargs)
    return 0


def cmd_seed_admin(args: argparse.Namespace) -> int:
    import os

    import getpass
    from double_miroir.app.compose import compose_service
    from double_miroir.domain.errors import DomainError

    dsn = args.database_url or os.environ.get("DATABASE_URL")
    svc = compose_service(database_url=dsn)
    password = args.password or os.environ.get("DM_ADMIN_PASSWORD")
    if svc.auth._load_email(args.email.strip().lower()) is None:
        if password is None and sys.stdin.isatty():
            password = getpass.getpass("Initial administrator password (12+ characters): ")
        if not password or len(password) < 12 or password in {"change-me-now", "change-me"}:
            print("Initial administrator needs a non-default password of at least 12 characters.", file=sys.stderr)
            return 1
    try:
        account, profile = svc.auth.seed_admin(
            email=args.email, password=password, display_name=args.display_name
        )
    except DomainError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    # Mirror into workspace ACL cache used by chat routes.
    svc.workspace.ensure_account_profile(account, profile)
    print(f"admin_email={account.email}")
    print(f"admin_account_id={account.id}")
    print(f"admin_profile_id={profile.id}")
    if dsn:
        print("postgres_seed=ok")
    else:
        print("postgres_seed=skipped (no DATABASE_URL)")
    return 0



def cmd_smoke_gemini(_: argparse.Namespace) -> int:
    """Real Gemini smoke: embedding + classify + short chat. Never logs the key."""
    import os

    from double_miroir.adapters.providers.gemini import from_env
    from double_miroir.adapters.providers.gateway import ProviderGateway
    from double_miroir.app.classifiers import ClassifierService
    from double_miroir.app.embeddings import EmbeddingService

    present = bool(
        (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    )
    print(f"gemini_key_present={present}")
    provider = from_env()
    if provider is None:
        print("gemini_provider=unavailable")
        print("smoke_ok=false")
        return 1
    print(f"gemini_model={provider.pack.model}")

    gateway = ProviderGateway()
    emb = EmbeddingService(gateway, default_provider="gemini")
    emb_res = emb.embed("Double-Miroir smoke embedding", provider="gemini")
    print(
        f"embedding_provider={emb_res.provider} dims={emb_res.dims} stub={emb_res.stub}"
    )

    clf = ClassifierService(gateway, default_provider="gemini")
    clf_res = clf.classify_intent("Lis le fichier notes.md et résume", provider="gemini")
    print(
        f"classify_provider={clf_res.provider} stub={clf_res.stub} "
        f"fichiers={clf_res.labels.get('fichiers')}"
    )

    text = ""
    chat_error = ""
    try:
        from double_miroir.adapters.providers.base import CompletionRequest

        chat = provider.complete(
            CompletionRequest(
                messages=[{"role": "user", "content": "Réponds en un seul mot: pong"}],
                temperature=0.0,
                # Gemini 3.x may spend budget on internal thoughts — keep headroom.
                max_tokens=64,
            )
        )
        text = (chat.text or "").strip()
    except Exception as exc:  # noqa: BLE001 — report without secrets
        chat_error = type(exc).__name__
    print(f"chat_chars={len(text)} chat_preview={text[:80]!r} chat_error={chat_error or 'none'}")
    real = (
        (not emb_res.stub)
        or (not clf_res.stub and bool(clf_res.raw_text))
        or bool(text)
    )
    print(f"smoke_real={real}")
    print(f"smoke_ok={real}")
    return 0 if real else 1





def cmd_evals_list(_: argparse.Namespace) -> int:
    from double_miroir.resources import resource_path, PACKAGE
    directory = resource_path("evals")
    if directory == PACKAGE / "_resources" / "evals":
        from double_miroir._resources.evals.harness import load_cases
    else:
        sys.path.insert(0, str(directory.parent))
        from evals.harness import load_cases

    cases = load_cases()
    if not cases:
        raise SystemExit("No evaluation cases found; installation incomplete")
    for case in cases:
        print(f"{case.kind}\t{case.id}\t{case.title}")
    return 0


def cmd_migrate(args: argparse.Namespace) -> int:
    from double_miroir.adapters.persistence.postgres import apply_migrations

    applied = apply_migrations(args.database_url)
    if not applied:
        print("No pending migrations.")
    else:
        for name in applied:
            print(f"Applied {name}")
    return 0


def cmd_mission_worker(args: argparse.Namespace) -> int:
    import json
    import os
    import time
    from double_miroir.app.compose import compose_service
    from double_miroir.app.run.missions import MissionService
    from double_miroir.app.run.mission_scheduler import schedule_page

    dsn = args.database_url or os.environ.get("DATABASE_URL")
    if not dsn:
        print("DATABASE_URL is required for mission-worker")
        return 2
    if not 0.1 <= args.poll_seconds <= 3600 or not 1 <= args.page_size <= 100 or not 1 <= args.max_runs <= 16:
        print("Invalid mission-worker limits")
        return 2
    app = compose_service(database_url=dsn)
    svc = MissionService(app)
    cursor = None
    try:
        while True:
            cursor, reports = schedule_page(svc, after=cursor, limit=args.page_size,
                                            max_runs=args.max_runs)
            print(json.dumps({"missions": reports, "next_cursor": str(cursor) if cursor else None}),
                  flush=True)
            if cursor is None:
                if args.once:
                    return 0
                time.sleep(args.poll_seconds)
    except KeyboardInterrupt:
        return 0
    finally:
        svc.pg.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dm", description="Double-Miroir CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_version = sub.add_parser("version", help="Print package version")
    p_version.set_defaults(func=cmd_version)

    p_demo = sub.add_parser("demo-run", help="Run an in-memory orchestrator smoke path")
    p_demo.set_defaults(func=cmd_demo_run)

    p_chat = sub.add_parser("demo-chat", help="Conversational slice with mock provider")
    p_chat.set_defaults(func=cmd_demo_chat)

    p_read = sub.add_parser(
        "demo-read",
        help="Phase-3 read tools, artefacts, and context builder smoke path",
    )
    p_read.set_defaults(func=cmd_demo_read)

    p_exec = sub.add_parser(
        "demo-exec",
        help="Phase-4 sandbox execution, Git review, and push approval smoke path",
    )
    p_exec.set_defaults(func=cmd_demo_exec)

    p_memory = sub.add_parser(
        "demo-memory",
        help="Phase-5 memory taxonomy/ACL and connector sync/revoke smoke path",
    )
    p_memory.set_defaults(func=cmd_demo_memory)

    p_research = sub.add_parser(
        "demo-research",
        help="Phase-6 deep research, durable workers, and multimodal stubs smoke path",
    )
    p_research.set_defaults(func=cmd_demo_research)

    p_ops = sub.add_parser(
        "demo-ops",
        help="Phase-7 provider rotation, collaboration ACL, quotas/export smoke path",
    )
    p_ops.set_defaults(func=cmd_demo_ops)

    p_serve = sub.add_parser("serve", help="Start the HTTP + SSE API")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8080)
    p_serve.add_argument(
        "--tls",
        action="store_true",
        help="Serve HTTPS (requires --ssl-certfile/--ssl-keyfile)",
    )
    p_serve.add_argument("--ssl-certfile", default=None)
    p_serve.add_argument("--ssl-keyfile", default=None)
    p_serve.set_defaults(func=cmd_serve)

    p_tui = sub.add_parser("tui", help="Interactive text-only authenticated chat")
    p_tui.add_argument("--url",default="https://127.0.0.1:8443")
    p_tui.add_argument("--ca",default=None,help="Trusted server certificate")
    p_tui.add_argument("--email",default=None)
    def tui(args):
        from double_miroir.adapters.terminal import interactive
        return interactive(args.url,args.ca,args.email)
    p_tui.set_defaults(func=tui)

    p_seed = sub.add_parser("seed-admin", help="Bootstrap a local admin account")
    p_seed.add_argument("--email", default="admin@localhost")
    p_seed.add_argument("--password", default=None, help="Prefer DM_ADMIN_PASSWORD or the interactive prompt")
    p_seed.add_argument("--display-name", default="Admin")
    p_seed.add_argument("--database-url", default=None)
    p_seed.set_defaults(func=cmd_seed_admin)

    p_smoke = sub.add_parser(
        "smoke-gemini",
        help="Real Gemini smoke (embedding/classify/chat); never prints the key",
    )
    p_smoke.set_defaults(func=cmd_smoke_gemini)

    p_evals = sub.add_parser("evals", help="Evaluation helpers")
    eval_sub = p_evals.add_subparsers(dest="evals_command", required=True)
    p_list = eval_sub.add_parser("list", help="List reference and adversarial cases")
    p_list.set_defaults(func=cmd_evals_list)
    def campaign_module():
        from double_miroir.resources import resource_path, PACKAGE
        directory = resource_path("evals")
        if directory == PACKAGE / "_resources" / "evals":
            from double_miroir._resources.evals import campaign
        else:
            sys.path.insert(0, str(directory.parent))
            from evals import campaign
        return campaign
    p_campaign = eval_sub.add_parser("campaign", help="Run all measurement stages in an isolated CLI process")
    p_campaign.add_argument("--config", type=str, help="JSON configuration of exact provider/model targets")
    p_campaign.add_argument("--live", action="store_true", help="Explicitly authorize real inference")
    p_campaign.add_argument("--plan", action="store_true", help="Validate and print the plan without inference")
    p_campaign.add_argument("--report", type=str, help="New append-only JSONL receipt")
    p_campaign.add_argument("--repeats", type=int)
    p_campaign.add_argument("--max-calls", type=int, help="Global hard cap on outgoing inference requests")
    p_campaign.add_argument("--budget-usd", type=float, help="Global estimated reservation ceiling in USD")
    p_campaign.add_argument("--deadline-seconds", type=int)
    p_campaign.add_argument("--output-limit", type=int)
    p_campaign.add_argument("--context-mode", choices=["adaptive","full"], default=None,
                            help="Prompt policy for ordinary campaign arms")
    p_campaign.add_argument("--stages", nargs="+", choices=["paired","memory","cognition","research","context","cognition_complex"], default=None,
                            help="Coarse switch; default paired memory cognition research")
    p_campaign.add_argument("--series", nargs="+", help="Select exact stage or stage:case_id (see --list-series)")
    p_campaign.add_argument("--list-series", action="store_true", help="List all series and arms without inference")
    p_campaign.add_argument("--resume", type=str, help="Resume an existing locked JSONL journal; preserve completed pairs")
    p_campaign.add_argument("--retry-uncertain", action="store_true", help="Explicitly allow a fresh attempt of an interrupted arm; previous charge retained")
    p_campaign.add_argument("--progress", action="store_true", help="Print durable progress events to stderr")
    p_campaign.add_argument("--tmux", nargs="?", const="dm-campaign", help="Launch in a dedicated detached tmux session")
    p_campaign.set_defaults(func=lambda args: campaign_module().run_cli(args))
    p_status = eval_sub.add_parser("status", help="Read current campaign progress without inference")
    p_status.add_argument("report", type=str)
    p_status.set_defaults(func=lambda args: campaign_module().status_cli(args))
    p_report = eval_sub.add_parser("report", help="Inspect a campaign receipt and detect incomplete runs")
    p_report.add_argument("report", type=str)
    p_report.set_defaults(func=lambda args: campaign_module().report_cli(args))

    p_worker = sub.add_parser("mission-worker", help="Run the opt-in durable DAG scheduler")
    p_worker.add_argument("--database-url", default=None)
    p_worker.add_argument("--once", action="store_true", help="Process one scan of scheduled missions")
    p_worker.add_argument("--poll-seconds", type=float, default=2.0)
    p_worker.add_argument("--page-size", type=int, default=16)
    p_worker.add_argument("--max-runs", type=int, default=4, help="Maximum streams per mission per scan")
    p_worker.set_defaults(func=cmd_mission_worker)

    p_migrate = sub.add_parser("migrate", help="Apply PostgreSQL migrations")
    p_migrate.add_argument(
        "--database-url",
        default=None,
        help="Override DATABASE_URL",
    )
    p_migrate.set_defaults(func=cmd_migrate)

    return parser



def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    code = args.func(args)
    raise SystemExit(code)


if __name__ == "__main__":
    main()
