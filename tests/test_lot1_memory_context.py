"""Lot 1 — mémoire durable, sujets stables, snapshot POST, budget fenêtre."""

from __future__ import annotations

from uuid import UUID, uuid4

from double_miroir.adapters.providers.base import CompatibilityPack, ProviderCapabilities
from double_miroir.adapters.providers.gateway import ProviderGateway
from double_miroir.adapters.providers.mock_alpha import MockAlphaProvider, PACK as ALPHA_PACK
from double_miroir.app.conversation.inference import ChatInferenceConfig
from double_miroir.app.conversation.memory_async import MemoryExtractItem, commit_extracted
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.memory.service import (
    MemoryService,
    stable_subject_key,
    subject_from_extracted,
)
from double_miroir.domain.entities import MemoryKind, MemoryStatus, MessageRole, PreferenceOrigin
from double_miroir.domain.states import RunState


class _FakeMemoryStore:
    """Process-local stand-in for PostgresMemoryStore (restart simulation)."""

    def __init__(self) -> None:
        self.items: dict[UUID, object] = {}
        self.blocks: set[tuple[str, str, str]] = set()

    def upsert_item(self, item) -> None:  # type: ignore[no-untyped-def]
        self.items[item.id] = item.model_copy(deep=True)

    def get_item(self, memory_id: UUID):  # type: ignore[no-untyped-def]
        return self.items.get(memory_id)

    def list_for_profile(self, *, profile_id: UUID, project_id=None, include_purged=False):  # type: ignore[no-untyped-def]
        out = []
        for item in self.items.values():
            if item.profile_id != profile_id:
                continue
            if item.purged and not include_purged:
                continue
            out.append(item)
        return out

    def lexical_search(  # type: ignore[no-untyped-def]
        self,
        *,
        profile_id: UUID,
        query: str,
        limit: int = 32,
        project_id=None,
        statuses=None,
        include_profile_rows: bool = True,
        include_project_rows: bool = True,
        terms=None,
    ):
        term_list = [t.lower() for t in (terms or []) if t]
        if not term_list:
            term_list = [t for t in (query or "").lower().split() if len(t) >= 3][:8]
        hits = []
        for item in self.list_for_profile(profile_id=profile_id):
            if item.project_id is None and not include_profile_rows:
                continue
            if item.project_id is not None:
                if not include_project_rows:
                    continue
                if project_id is not None and item.project_id != project_id:
                    continue
            if statuses and item.status.value not in statuses:
                continue
            blob = f"{item.content} {item.subject_key}".lower()
            if term_list and not any(t in blob for t in term_list):
                continue
            hits.append(item.id)
            if len(hits) >= limit:
                break
        return hits

    def block_subject(self, *, profile_id, subject_key, project_id=None, reason="forget"):  # type: ignore[no-untyped-def]
        pk = str(project_id) if project_id else "00000000-0000-0000-0000-000000000000"
        self.blocks.add((str(profile_id), pk, subject_key))

    def unblock_subject(self, *, profile_id, subject_key, project_id=None):  # type: ignore[no-untyped-def]
        pk = str(project_id) if project_id else "00000000-0000-0000-0000-000000000000"
        self.blocks.discard((str(profile_id), pk, subject_key))

    def is_blocked(self, *, profile_id, subject_key, project_id=None) -> bool:  # type: ignore[no-untyped-def]
        pk = str(project_id) if project_id else "00000000-0000-0000-0000-000000000000"
        return (str(profile_id), pk, subject_key) in self.blocks


def test_stable_subjects_two_prefs_coexist():
    theme = subject_from_extracted(typ="préférence", contenu="thème: sombre")
    indent = subject_from_extracted(typ="préférence", contenu="indentation: 2 espaces")
    assert theme != indent
    assert "thème" in theme or "theme" in theme or "thème" in theme
    assert "indentation" in indent

    mem = MemoryService()
    profile = uuid4()
    a = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] thème: sombre",
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key=theme,
    ).item
    b = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] indentation: 2 espaces",
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key=indent,
    ).item
    active = mem.list_active(actor=profile, profile_id=profile)
    assert {a.id, b.id} <= {m.id for m in active}
    assert a.subject_key != b.subject_key


def test_forget_blocks_inferred_reextract_allows_explicit():
    store = _FakeMemoryStore()
    mem = MemoryService(store=store)
    profile = uuid4()
    subject = stable_subject_key(
        entity="préférence", attribute="thème", scope="profile", namespace="inferred"
    )
    written = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] thème: sombre",
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key=subject,
    ).item
    mem.forget(written.id, actor=profile)

    # Restart facade sharing the same durable store.
    mem2 = MemoryService(store=store)
    blocked = mem2.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] thème: sombre",
        preference_origin=PreferenceOrigin.INFERRED,
        subject_key=subject,
    )
    assert blocked.blocked is True
    assert mem2.search(actor=profile, profile_id=profile, query="thème") == []

    # Replay of async extract must also be blocked.
    results = commit_extracted(
        mem2,
        actor=profile,
        profile_id=profile,
        project_id=None,
        items=[
            MemoryExtractItem(
                type="préférence",
                contenu="thème: sombre",
                confiance="haute",
                entite="préférence",
                attribut="thème",
                citation="thème: sombre",
            )
        ],
        user_message="Mon thème: sombre",
    )
    assert results == []

    # Explicit rememorize lifts the block.
    again = mem2.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="thème: clair",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key=subject,
    )
    assert again.blocked is False
    assert again.item.status == MemoryStatus.ACTIVE
    hits = mem2.search(actor=profile, profile_id=profile, query="clair")
    assert len(hits) == 1


def test_offtopic_search_injects_zero_memory():
    mem = MemoryService()
    profile = uuid4()
    mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="[préférence] thème: sombre",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key=stable_subject_key(entity="préférence", attribute="thème"),
    )
    # Arithmetic / off-topic must not fall back to unrelated hash hits.
    assert mem.search(actor=profile, profile_id=profile, query="combien font 17+4?") == []
    assert mem.search(actor=profile, profile_id=profile, query="thème") != []


def test_transcript_snapshot_excludes_later_message_b():
    svc = ConversationService(
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        )
    )
    profile, _ = svc.bootstrap_profile(email="snap@ex.com", display_name="S")
    conv = svc.create_conversation(profile_id=profile.id)
    run_a, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="message A",
        provider="mock-alpha",
        start_executor=False,
    )
    # Concurrent B admitted after A's POST, before A's contextualize.
    svc.workspace.append_message(
        conversation_id=conv.id,
        actor=profile.id,
        role=MessageRole.USER,
        content="message B concurrent",
    )
    list(svc.stream_run(run_a.id))
    working = svc.orchestrator.working_memory(run_a.id)
    snap = working["transcript_snapshot"]
    assert "message A" in snap["content"]
    blob = "\n".join(m["content"] for m in working["provider_messages"])
    assert "message B concurrent" not in blob
    assert working["context_assembly_hash"]
    assert svc.get_run(run_a.id).state is RunState.COMPLETE


def test_small_window_caps_main_max_tokens():
    tiny = CompatibilityPack(
        provider="mock-alpha",
        model="alpha-echo",
        capabilities=ProviderCapabilities(
            streaming=True, tools=True, context_tokens=2048
        ),
        prompt_adaptation=ALPHA_PACK.prompt_adaptation,
        tool_dialect=ALPHA_PACK.tool_dialect,
        supported_tools=ALPHA_PACK.supported_tools,
    )
    gateway = ProviderGateway(register_http=False)
    gateway.register(MockAlphaProvider(pack=tiny))
    svc = ConversationService(
        gateway=gateway,
        inference=ChatInferenceConfig(
            enable_intake_aux=False,
            enable_rewrite=False,
            enable_compaction=False,
            enable_async_memory=False,
            enable_async_postprocess=False,
        ),
    )
    # Lot 1: Auto/32768 default — still capped by the 2048 window (no //4).
    assert svc.inference.main.max_tokens == 32_768
    profile, _ = svc.bootstrap_profile(email="win@ex.com", display_name="W")
    conv = svc.create_conversation(profile_id=profile.id)
    run, _ = svc.send_message(
        conversation_id=conv.id,
        actor=profile.id,
        content="bonjour fenêtre courte",
        provider="mock-alpha",
        start_executor=False,
    )
    locked = svc.orchestrator.working_memory(run.id)["locked_inference"]
    assert locked["context_tokens"] == 2048
    # Room = window - input - reserve → well below Auto 32768, and ≠ window//4.
    assert locked["main_max_tokens"] < 32_768
    assert locked["main_max_tokens"] <= 2048 - 256
    assert locked["ceiling_source"] == "auto"
    assert locked.get("window") == 2048
    assert "reserve" in locked
    list(svc.stream_run(run.id))
    assert svc.get_run(run.id).state is RunState.COMPLETE


def test_restart_hydrates_memories_from_store():
    store = _FakeMemoryStore()
    mem = MemoryService(store=store)
    profile = uuid4()
    item = mem.write(
        actor=profile,
        profile_id=profile,
        kind=MemoryKind.SEMANTIC,
        content="ville: Lyon",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key=stable_subject_key(entity="identité", attribute="ville"),
    ).item
    # New process: empty local dict, same SQL store.
    mem2 = MemoryService(store=store)
    hits = mem2.search(actor=profile, profile_id=profile, query="Lyon")
    assert len(hits) == 1
    assert hits[0].id == item.id
