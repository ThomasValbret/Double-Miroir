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


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from double_miroir.adapters.http import create_app

    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="info")
    return 0


def cmd_evals_list(_: argparse.Namespace) -> int:
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2]))
    from evals.harness import load_cases

    for case in load_cases():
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

    p_serve = sub.add_parser("serve", help="Start the HTTP + SSE API")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8080)
    p_serve.set_defaults(func=cmd_serve)

    p_evals = sub.add_parser("evals", help="Evaluation helpers")
    eval_sub = p_evals.add_subparsers(dest="evals_command", required=True)
    p_list = eval_sub.add_parser("list", help="List reference and adversarial cases")
    p_list.set_defaults(func=cmd_evals_list)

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
