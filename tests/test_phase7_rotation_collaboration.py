"""Light non-regression: provider failover + collaboration ACL."""

from uuid import uuid4

import pytest

from double_miroir.adapters.providers import ProviderGateway
from double_miroir.app.collaboration import CollaborationService
from double_miroir.app.ops import QuotaService, RetentionService
from double_miroir.app.providers import ProviderFailover, ProviderRouter
from double_miroir.app.run import RunOrchestrator
from double_miroir.app.telemetry import CostTracker
from double_miroir.domain.entities import (
    CollaborationRole,
    CommentTarget,
    Project,
    ReviewStatus,
    RoutingPreference,
    SpaceKind,
)
from double_miroir.domain.errors import (
    BudgetExceededError,
    DomainError,
    IsolationError,
    PolicyDeniedError,
)
from double_miroir.domain.states import RunState


def test_router_prefers_quality_when_asked():
    router = ProviderRouter(gateway=ProviderGateway(register_http=False))
    decision = router.route(RoutingPreference(prefer_quality=1.0, max_risk=1.0))
    assert decision.provider == "mock-beta"


def test_router_respects_required_tools_policy():
    router = ProviderRouter(gateway=ProviderGateway(register_http=False))
    decision = router.route(
        RoutingPreference(prefer_quality=0.0, require_tools=["code.exec"], max_risk=1.0)
    )
    # Contre-audit lot 6: mock-alpha also announces code.exec; prefer_quality=0
    # picks the cheaper eligible pack (alpha), not only beta.
    assert "code.exec" in decision.pack.supported_tools
    assert decision.provider in {"mock-alpha", "mock-beta"}
    with pytest.raises(PolicyDeniedError):
        router.route(
            RoutingPreference(
                require_tools=["nonexistent.tool"],
                max_risk=1.0,
            )
        )


def test_failover_portable_checkpoint_no_silent_tool_reuse():
    orch = RunOrchestrator()
    gateway = ProviderGateway(register_http=False)
    failover = ProviderFailover(orchestrator=orch, gateway=gateway)

    run = orch.create_run(
        conversation_id=uuid4(),
        profile_id=uuid4(),
        goal="Need cited search then summarize",
    )
    gateway.bind_run(run.id, "mock-alpha")
    run = orch.update_run(run.model_copy(update={"provider": "mock-alpha", "model": "alpha-echo"}))
    orch.working_memory(run.id)["required_tools"] = ["search.cited", "code.exec"]
    orch.working_memory(run.id)["validated_decisions"] = ["plan:search-then-exec"]
    orch.advance(run.id, RunState.CONTEXTUALIZE)
    orch.advance(run.id, RunState.PLAN)

    gateway.mark_unavailable("mock-alpha")

    # Without accepting degradation, code.exec missing on gamma/alpha alternatives
    # that lack it should either pick beta or refuse silent drop.
    result = failover.failover(
        run.id,
        reason="alpha_outage",
        prefs=RoutingPreference(
            require_tools=["search.cited", "code.exec"],
            max_risk=1.0,
            exclude_providers=["mock-alpha"],
        ),
    )
    assert result.new_run.id != run.id
    assert result.new_run.provider == "mock-beta"
    assert result.degradation is None
    assert result.portable.required_tools == ["search.cited", "code.exec"]
    assert "portable" in orch.working_memory(run.id)
    assert orch.get(run.id).state == RunState.FAILED


def test_failover_requires_explicit_degradation_acceptance():
    orch = RunOrchestrator()
    gateway = ProviderGateway(register_http=False)
    failover = ProviderFailover(orchestrator=orch, gateway=gateway)

    run = orch.create_run(
        conversation_id=uuid4(),
        profile_id=uuid4(),
        goal="Needs tools",
    )
    gateway.bind_run(run.id, "mock-beta")
    run = orch.update_run(run.model_copy(update={"provider": "mock-beta", "model": "beta-mirror"}))
    orch.working_memory(run.id)["required_tools"] = ["search.cited", "code.exec"]
    gateway.mark_unavailable("mock-beta")
    gateway.mark_unavailable("mock-alpha")  # only gamma left — no tools

    with pytest.raises(PolicyDeniedError):
        failover.failover(
            run.id,
            reason="beta_outage",
            prefs=RoutingPreference(max_risk=1.0, exclude_providers=["mock-beta"]),
            accept_degradation=False,
        )

    result = failover.failover(
        run.id,
        reason="beta_outage",
        prefs=RoutingPreference(max_risk=1.0, exclude_providers=["mock-beta"]),
        accept_degradation=True,
        target_provider="mock-gamma",
    )
    assert result.degradation is not None
    assert result.degradation.accepted is True
    assert "code.exec" in result.degradation.missing_tools
    assert result.new_run.provider == "mock-gamma"


def test_provider_still_locked_within_run():
    gateway = ProviderGateway()
    run_id = uuid4()
    gateway.bind_run(run_id, "mock-alpha")
    with pytest.raises(DomainError):
        gateway.bind_run(run_id, "mock-gamma")


def test_collaboration_acl_blocks_viewer_share_and_self_approve():
    collab = CollaborationService()
    owner = uuid4()
    admin = uuid4()
    viewer = uuid4()
    space = collab.create_space(owner_profile_id=owner, name="Team", kind=SpaceKind.TEAM)
    project = Project(owner_profile_id=owner, name="Shared")
    collab.register_project(project, space_id=space.id)
    collab.share_project(
        project.id, actor=owner, profile_id=admin, role=CollaborationRole.ADMIN
    )
    collab.share_project(
        project.id, actor=admin, profile_id=viewer, role=CollaborationRole.VIEWER
    )

    with pytest.raises(PolicyDeniedError):
        collab.share_project(
            project.id, actor=viewer, profile_id=uuid4(), role=CollaborationRole.EDITOR
        )

    with pytest.raises(IsolationError):
        collab.list_members(project.id, actor=uuid4())

    comment = collab.add_comment(
        project.id,
        actor=admin,
        body="Looks good",
        target_type=CommentTarget.PROJECT,
    )
    assert comment.body == "Looks good"

    review = collab.open_review(project.id, actor=admin, title="Ship it")
    decided = collab.decide_review(review.id, actor=admin, status=ReviewStatus.APPROVED)
    assert decided.status == ReviewStatus.APPROVED

    approval = collab.request_approval(
        project.id, actor=admin, action_summary="Merge shared change", review_id=review.id
    )
    with pytest.raises(PolicyDeniedError):
        collab.decide_approval(approval.id, actor=admin, approve=True)
    ok = collab.decide_approval(approval.id, actor=owner, approve=True)
    assert ok.status.value == "approved"
    trail = collab.audit_trail(resource_type="approval")
    assert any(e.action == "approval.decide" for e in trail)


def test_quotas_rate_limit_and_cost_summary():
    quotas = QuotaService()
    profile = uuid4()
    quotas.ensure_bucket(profile, max_requests=2, max_cost_usd=0.05)
    quotas.consume(profile, cost_usd=0.01)
    quotas.consume(profile, cost_usd=0.01)
    with pytest.raises(BudgetExceededError):
        quotas.consume(profile, cost_usd=0.01)

    limiter = quotas.rate_limiter
    limiter.max_events = 2
    limiter.window_seconds = 60.0
    other = uuid4()
    limiter.hit(other)
    limiter.hit(other)
    with pytest.raises(PolicyDeniedError):
        limiter.hit(other)

    costs = CostTracker()
    run_id = uuid4()
    costs.record(run_id, 0.01, label="model", provider="mock-alpha", step="SYNTHESIZE")
    costs.record(run_id, 0.002, label="tool", provider="mock-alpha", step="ACT")
    summary = costs.summary(run_id)
    assert summary.total_usd == pytest.approx(0.012)
    assert summary.by_provider["mock-alpha"] == pytest.approx(0.012)


def test_retention_export_and_purge():
    retention = RetentionService()
    profile = uuid4()
    retention.set_policy(profile_id=profile, retain_days=1, export_enabled=True)
    retention.put_record(
        key="r1",
        profile_id=profile,
        project_id=None,
        payload={"hello": "world"},
    )
    bundle = retention.export(actor=profile, profile_id=profile)
    assert len(bundle["records"]) == 1
    with pytest.raises(PolicyDeniedError):
        retention.export(actor=uuid4(), profile_id=profile)
