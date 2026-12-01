"""Light coverage for phase-5 memory taxonomy, ACL, connectors."""

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from double_miroir.app.connectors import ConnectorService, MINIMAL_SCOPES
from double_miroir.app.context import ContextBuilder
from double_miroir.app.memory import MemoryService
from double_miroir.domain.entities import (
    ConnectorKind,
    MemoryKind,
    MemoryStatus,
    PreferenceOrigin,
    Profile,
    Project,
)
from double_miroir.domain.errors import IsolationError, PolicyDeniedError


def test_explicit_vs_inferred_preferences_remain_distinct():
    mem = MemoryService()
    profile = uuid4()
    explicit = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="Prefer concise answers",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key="pref:style",
    ).item
    inferred = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="Seems to like bullet lists",
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key="pref:bullets",
    ).item
    assert explicit.preference_origin == PreferenceOrigin.EXPLICIT
    assert inferred.preference_origin == PreferenceOrigin.INFERRED
    assert explicit.explicit is True
    assert inferred.explicit is False


def test_contradiction_versions_instead_of_silent_overwrite():
    mem = MemoryService()
    profile = uuid4()
    first = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.EPISODIC,
        content="Decision: use Postgres",
        subject_key="decision:db",
    ).item
    result = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.EPISODIC,
        content="Decision: use SQLite for demos",
        subject_key="decision:db",
    )
    assert result.pending_resolution is True
    assert result.contradicted is not None
    assert result.contradicted.id == first.id
    assert first.status == MemoryStatus.CONTRADICTED or mem.get(
        first.id, actor=profile
    ).status == MemoryStatus.CONTRADICTED
    assert result.item.status == MemoryStatus.PENDING_RESOLUTION
    assert result.item.version == first.version + 1
    # Original content preserved
    assert mem.get(first.id, actor=profile).content == "Decision: use Postgres"
    winner = mem.resolve_contradiction(actor=profile, winner_id=result.item.id)
    assert winner.status == MemoryStatus.ACTIVE
    assert mem.get(first.id, actor=profile).status == MemoryStatus.SUPERSEDED


def test_memory_acl_blocks_cross_profile_and_cross_project():
    mem = MemoryService()
    alice, bob = uuid4(), uuid4()
    project_a, project_b = uuid4(), uuid4()
    mem.write(
        actor=alice,
        profile_id=alice,
        kind=MemoryKind.PROJECT,
        content="Alice secret project note",
        project_id=project_a,
        subject_key="proj:note",
    )
    mem.write(
        actor=bob,
        profile_id=bob,
        kind=MemoryKind.SEMANTIC,
        content="Bob preference",
        subject_key="pref:bob",
    )
    with pytest.raises(IsolationError):
        mem.search(actor=bob, profile_id=alice, query="secret")
    # Alice searching her profile without project must not see project-scoped row.
    assert mem.search(actor=alice, profile_id=alice, query="secret") == []
    hits = mem.search(
        actor=alice, profile_id=alice, project_id=project_a, query="secret"
    )
    assert len(hits) == 1
    # Wrong project filter → empty (no leak).
    assert (
        mem.search(actor=alice, profile_id=alice, project_id=project_b, query="secret")
        == []
    )


def test_forget_expire_export_and_purge():
    mem = MemoryService()
    profile = uuid4()
    soon = datetime.now(timezone.utc) - timedelta(seconds=1)
    live = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.WORKING,
        content="scratch pad",
        subject_key="work:1",
    ).item
    expired = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.EPISODIC,
        content="old episode",
        expires_at=soon,
        subject_key="ep:old",
    ).item
    mem.expire_due()
    assert mem.get(expired.id, actor=profile).status == MemoryStatus.EXPIRED
    assert expired.id not in {m.id for m in mem.search(actor=profile, profile_id=profile)}
    mem.forget(live.id, actor=profile)
    assert mem.search(actor=profile, profile_id=profile) == []
    exported = mem.export(actor=profile, profile_id=profile, include_forgotten=True)
    assert any(row["id"] == str(live.id) for row in exported)
    mem.purge(live.id, actor=profile)
    with pytest.raises(Exception):
        mem.get(live.id, actor=profile)


def test_procedural_not_auto_from_single_success():
    mem = MemoryService()
    profile = uuid4()
    with pytest.raises(PolicyDeniedError):
        mem.write(
            actor=profile,
            profile_id=profile,
            kind=MemoryKind.PROCEDURAL,
            content="Always run pytest first",
            provenance={"auto_from_success": True},
        )


def test_connector_oauth_stub_minimal_scopes_sync_revoke_acl():
    conn = ConnectorService()
    profile = uuid4()
    project = uuid4()
    with pytest.raises(PolicyDeniedError):
        conn.connect(
            actor=profile,
            profile_id=profile,
            provider_name="mailstub",
            kind=ConnectorKind.MAIL,
            requested_scopes=["mail.metadata.readonly", "mail.send"],
        )
    c = conn.connect(
        actor=profile,
        profile_id=profile,
        provider_name="mailstub",
        kind=ConnectorKind.MAIL,
        project_id=project,
    )
    assert c.scopes == MINIMAL_SCOPES[ConnectorKind.MAIL]
    assert c.oauth_handle.startswith("oauth-stub:")
    conn.seed_remote_items(
        c.id,
        [
            {"title": "Inbox A", "text": "hello from A"},
            {"title": "Inbox B", "text": "hello from B"},
        ],
        actor=profile,
    )
    sync1 = conn.sync_incremental(c.id, actor=profile)
    assert sync1.items_fetched == 2
    assert sync1.cursor_after == "2"
    # Incremental: no new remote → empty pull.
    sync2 = conn.sync_incremental(c.id, actor=profile)
    assert sync2.items_fetched == 0
    sources = conn.evidence.list_sources()
    assert len(sources) == 2
    assert all(s.profile_id == profile for s in sources)
    assert all(s.project_id == project for s in sources)
    assert all(s.untrusted for s in sources)
    updated = conn.propagate_source_acl(
        c.id, actor=profile, source_acl={"visibility": "project-members"}
    )
    assert len(updated) == 2
    assert updated[0].metadata["acl_propagated"] is True
    removed = conn.delete_synced_data(c.id, actor=profile)
    assert removed == 2
    assert conn.evidence.list_sources() == []
    revoked = conn.revoke(c.id, actor=profile)
    assert revoked.status.value == "revoked"
    assert revoked.oauth_handle == ""
    with pytest.raises(PolicyDeniedError):
        conn.sync_incremental(c.id, actor=profile)


def test_connector_resync_and_isolation():
    conn = ConnectorService()
    alice, bob = uuid4(), uuid4()
    c = conn.connect(
        actor=alice,
        profile_id=alice,
        provider_name="drive",
        kind=ConnectorKind.DRIVE,
    )
    conn.seed_remote_items(
        c.id, [{"title": "Doc", "text": "private"}], actor=alice
    )
    conn.sync_incremental(c.id, actor=alice)
    with pytest.raises(IsolationError):
        conn.sync_incremental(c.id, actor=bob)
    receipt = conn.resync(c.id, actor=alice)
    assert receipt.kind.value == "resync"
    assert receipt.items_fetched == 1


def test_context_builder_includes_memory_with_acl():
    mem = MemoryService()
    alice, bob = uuid4(), uuid4()
    mem.write(
        actor=alice,
        profile_id=alice,
        kind=MemoryKind.SEMANTIC,
        content="Alice likes dark mode",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key="pref:theme",
    )
    mem.write(
        actor=bob,
        profile_id=bob,
        kind=MemoryKind.SEMANTIC,
        content="Bob secret memory",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key="pref:secret",
    )
    profile = Profile(id=alice, account_id=uuid4(), display_name="Alice")
    project = Project(owner_profile_id=alice, name="P")
    assembly = ContextBuilder(memory=mem).build(profile=profile, project=project)
    texts = " ".join(b.content for b in assembly.blocks)
    assert "Alice likes dark mode" in texts
    assert "Bob secret memory" not in texts
    assert any(b.bucket.value == "memory" for b in assembly.blocks)
    assert assembly.assembly_hash
