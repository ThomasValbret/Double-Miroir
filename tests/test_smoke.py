"""Minimal smoke tests — package boots and demo path completes."""

from uuid import uuid4

from double_miroir import __version__
from double_miroir.app.run import RunOrchestrator
from double_miroir.domain.states import RunState


def test_version_present():
    assert __version__


def test_demo_run_reaches_complete():
    orch = RunOrchestrator()
    run = orch.create_run(
        conversation_id=uuid4(),
        profile_id=uuid4(),
        goal="smoke",
    )
    for state in (
        RunState.CONTEXTUALIZE,
        RunState.PLAN,
        RunState.SYNTHESIZE,
        RunState.FINAL_VERIFY,
        RunState.COMMIT_MEMORY,
        RunState.COMPLETE,
    ):
        orch.advance(run.id, state)

    run = orch.get(run.id)
    assert run.state is RunState.COMPLETE
    assert orch.journal.last_seq(run.id) >= 1
    # Sequence must be strictly monotone.
    seqs = [e.seq for e in orch.journal.list_events(run.id)]
    assert seqs == sorted(seqs)
    assert len(seqs) == len(set(seqs))
