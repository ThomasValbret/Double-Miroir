"""Advanced memory service (Tome §4 + §9.5).

Invariants:
- ACL filters (profile / project) are mandatory on every search path.
- Explicit preferences stay distinct from inferred ones.
- Contradictions version or pending-resolve — never silent overwrite.
- Explicit corrections activate the new value and supersede the old (trace kept).
- Subject keys are independent of the stored value when a separator is present.
- Indexation happens on write; search never re-encodes the whole corpus.
- Forgotten / expired / purged rows are excluded from default retrieval and
  removed from the vector index so they cannot reappear.
- Tombstones cover identity + validated aliases (forget / correct / write).
- Procedural memories are never auto-created from a single success.
- SQL lexical search is filtered (actor/project/status/limit) when a store exists.
"""

from __future__ import annotations

import re
import threading
from functools import wraps
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Sequence
from uuid import UUID

from double_miroir.domain.entities import (
    MemoryClaimType,
    MemoryItem,
    MemoryKind,
    MemoryScope,
    MemoryStatus,
    PreferenceOrigin,
)
from double_miroir.domain.errors import IsolationError, NotFoundError, PolicyDeniedError, VersionConflictError
from double_miroir.app.memory.retrieval import expand_terms, concept_score
from double_miroir.app.embeddings.service import memory_embedding_provider, cosine


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


_TOKEN_RE = re.compile(r"[A-Za-zÀ-ÿ0-9_]{3,}")

# Lightweight French/function-word filter for FTS term extraction.
_SEARCH_STOPWORDS = frozenset(
    {
        "les",
        "des",
        "une",
        "dans",
        "pour",
        "avec",
        "sur",
        "que",
        "qui",
        "est",
        "sont",
        "pas",
        "plus",
        "mais",
        "donc",
        "comme",
        "cette",
        "ces",
        "mon",
        "ma",
        "mes",
        "ton",
        "ta",
        "tes",
        "son",
        "sa",
        "ses",
        "nos",
        "vos",
        "leur",
        "leurs",
        "aux",
        "du",
        "de",
        "la",
        "le",
        "un",
        "et",
        "ou",
        "en",
        "ce",
        "se",
        "ne",
        "je",
        "tu",
        "il",
        "elle",
        "nous",
        "vous",
        "ils",
        "elles",
        "me",
        "te",
        "lui",
        "au",
        "par",
        "si",
        "quand",
        "comment",
        "pourquoi",
        "quoi",
        "dont",
        "où",
        "rappelle",
        "souvenir",
        "mémoire",
        "memoire",
        "dis",
        "dit",
        "dire",
        "moi",
        "peux",
        "pouvez",
        "voudrais",
        "veux",
        "voulez",
        "svp",
        "merci",
        "bonjour",
        "hello",
        "quelle",
        "quel",
        "quels",
        "quelles",
        "préfères",
        "preferes",
        "préfère",
        "prefere",
        "préférés",
        "preferes",
        "préférée",
        "preferee",
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "your",
        "have",
        "what",
        "when",
        "where",
        "please",
        "about",
        "into",
        "than",
        "then",
        "them",
        "they",
        "were",
        "been",
        "being",
    }
)

# Preference / identity cues kept when deriving short recall queries.
_MEMORY_CUES = frozenset(
    {
        "couleur",
        "thème",
        "theme",
        "préférence",
        "preference",
        "langue",
        "ville",
        "fuseau",
        "timezone",
        "indentation",
        "alias",
        "nom",
        "stack",
        "éditeur",
        "editeur",
        "sombre",
        "clair",
        "bleu",
        "rouge",
        "vert",
        "jaune",
        "noir",
        "blanc",
    }
)

_CLAUSE_SPLIT = re.compile(
    r"\s+(?:et|and|puis|then|aussi|also)\s+|[?;…]|\n+",
    re.IGNORECASE,
)


def useful_search_terms(
    query: str,
    *,
    max_terms: int = 8,
    min_len: int = 3,
) -> list[str]:
    """Extract budgeted content terms — never ship a whole natural phrase to FTS."""
    tokens = _TOKEN_RE.findall((query or "").lower())
    out: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        if len(tok) < min_len or tok in _SEARCH_STOPWORDS or tok in seen:
            continue
        seen.add(tok)
        out.append(tok)
        if len(out) >= max_terms:
            break
    return out


def derive_memory_queries(query: str, *, max_queries: int = 4) -> list[str]:
    """Derive short recall queries from a compound user turn.

    Compound questions (« Quelle couleur… et que dit le dossier sur le liège ? »)
    must not drown preference terms under document tokens. Each clause becomes
    its own short query; preference-cue clauses are listed first.
    """
    text = " ".join((query or "").strip().split())
    if not text:
        return []
    parts = [p.strip(" .,?!") for p in _CLAUSE_SPLIT.split(text) if p and p.strip(" .?!")]
    if len(parts) <= 1:
        terms = useful_search_terms(text, max_terms=6)
        return [" ".join(terms)] if terms else ([text] if text else [])

    scored: list[tuple[int, str]] = []
    for part in parts:
        terms = useful_search_terms(part, max_terms=6)
        if not terms:
            continue
        short = " ".join(terms)
        cue_hits = sum(1 for t in terms if t in _MEMORY_CUES)
        scored.append((cue_hits, short))
    # Prefer memory-cue clauses, keep order stable among equals.
    scored.sort(key=lambda x: (-x[0],))
    out: list[str] = []
    seen: set[str] = set()
    for _, short in scored:
        if short in seen:
            continue
        seen.add(short)
        out.append(short)
        if len(out) >= max_queries:
            break
    if not out:
        terms = useful_search_terms(text, max_terms=6)
        if terms:
            out.append(" ".join(terms))
    return out


def stable_subject_key(
    *,
    entity: str,
    attribute: str,
    scope: str = "profile",
    namespace: str = "pref",
) -> str:
    """Canonical subject identity: namespace:scope:entity:attribute."""
    parts = [
        (namespace or "pref").strip().lower() or "pref",
        (scope or "profile").strip().lower() or "profile",
        (entity or "").strip().lower(),
        (attribute or "").strip().lower(),
    ]
    parts = [p.replace(" ", "_")[:48] for p in parts if p]
    return ":".join(parts) if len(parts) >= 3 else ":".join(parts + ["value"])


def subject_from_extracted(
    *,
    typ: str,
    contenu: str,
    scope: str = "profile",
) -> str:
    """Derive a stable key from extractor type + content LHS."""
    text = " ".join((contenu or "").strip().split())
    entity = (typ or "fait").strip().lower() or "fait"
    attr = "value"
    for sep in (":", "="):
        if sep in text:
            left = text.split(sep, 1)[0].strip().lower()
            if left.startswith("[") and "]" in left:
                left = left.split("]", 1)[-1].strip() or left
            if left:
                attr = left[:48]
                break
    if attr == "value":
        # Use first meaningful token of content as attribute hint.
        toks = _TOKEN_RE.findall(text.lower())
        if toks:
            attr = toks[0][:48]
    return stable_subject_key(entity=entity, attribute=attr, scope=scope, namespace="inferred")


def subject_identity_key(subject_key: str) -> str:
    """Namespace-agnostic identity: scope:entity:attribute (last 3 parts)."""
    parts = [p for p in (subject_key or "").split(":") if p]
    if len(parts) >= 3:
        return ":".join(parts[-3:])
    return (subject_key or "").strip().lower()


def subject_aliases(subject_key: str) -> list[str]:
    """Validated aliases for a subject — same identity under known namespaces."""
    key = (subject_key or "").strip()
    if not key:
        return []
    parts = [p for p in key.split(":") if p]
    aliases = {key}
    if len(parts) >= 3:
        scope, entity, attr = parts[-3], parts[-2], parts[-1]
        for ns in ("inferred", "explicit", "pref", "semantic", "episodic"):
            aliases.add(stable_subject_key(entity=entity, attribute=attr, scope=scope, namespace=ns))
        # Bare identity without namespace (legacy).
        aliases.add(f"{scope}:{entity}:{attr}")
        aliases.add(f"{entity}:{attr}")
    return sorted(aliases)


@dataclass(frozen=True)
class MemoryWriteResult:
    item: MemoryItem
    contradicted: MemoryItem | None = None
    pending_resolution: bool = False
    corrected: bool = False
    blocked: bool = False
    forgotten: bool = False
    proposal_only: bool = False


@dataclass
class MemoryOpResult:
    """Unified result for correct / forget / explicit write."""

    op: str
    write: MemoryWriteResult | None = None
    forgotten: list[MemoryItem] = field(default_factory=list)
    tombstones: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)


def _serialized(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        from contextlib import nullcontext
        import inspect
        actor = inspect.signature(method).bind(self, *args, **kwargs).arguments.get("actor")
        with self._lock:
            outer = not getattr(self._mutation_local, "active", False)
            lock = (self._store.mutation_lock(actor) if outer and actor and self._store is not None
                    and hasattr(self._store,"mutation_lock") else nullcontext())
            with lock:
                self._mutation_local.active = True
                try:
                    return method(self, *args, **kwargs)
                finally:
                    self._mutation_local.active = not outer
    return wrapped


class MemoryService:
    """Memory store with profile/project isolation.

    When ``store`` is set (PostgreSQL), rows and forget-blocks survive restart.
    Process-local dict remains the fallback for tests without DATABASE_URL.
    """

    def __init__(
        self,
        *,
        embeddings: Any | None = None,
        store: Any | None = None,
        relevance_min_overlap: float = 0.34,
    ) -> None:
        self._lock = threading.RLock()
        self._mutation_local = threading.local()
        self._items: dict[UUID, MemoryItem] = {}
        self._blocks: set[tuple[str, str, str]] = set()  # profile, project|-, subject
        self._alias_map: dict[str, set[str]] = {}  # identity → subject keys
        self._proposals: list[Any] = []
        self._store = store
        self._embeddings = embeddings  # EmbeddingService | None
        self._index_ops: int = 0  # observability for "no re-encode on search"
        self._sql_search_calls: int = 0
        self.relevance_min_overlap = relevance_min_overlap
        # Hooks: ConversationService clears compaction checkpoints on forget.
        self._invalidation_hooks: list[Any] = []

    def historical_recall_allowed(self, profile_id: UUID) -> bool:
        """Conservative barrier until redaction of every archival source exists.

        Archival recall must never silently recover a forgotten memory.
        Ordinary memory retrieval continues to work after an exclusion.
        """
        with self._lock:
            if any(key[0] == str(profile_id) for key in self._blocks):
                return False
            if self._store is not None:
                if not hasattr(self._store, "has_memory_exclusions"):
                    return False
                try:
                    if self._store.has_memory_exclusions(profile_id):
                        return False
                except Exception:
                    return False
            return not any(m.profile_id == profile_id and
                           (m.purged or m.forgotten_at is not None or m.status is MemoryStatus.ARCHIVED
                            or bool(m.provenance.get("previous_locations")))
                           for m in self._items.values())

    def bind_embeddings(self, embeddings: Any) -> None:
        if self._embeddings is None:
            self._embeddings = embeddings

    def add_invalidation_hook(self, hook: Any) -> None:
        """Register ``hook(profile_id)`` for forget / correct cache fan-out."""
        if hook is not None and hook not in self._invalidation_hooks:
            self._invalidation_hooks.append(hook)

    def record_proposal(self, proposal: Any) -> None:
        """Keep non-active / doubtful candidates traceable outside ACTIVE memory."""
        self._proposals.append(proposal)

    def list_proposals(self) -> list[Any]:
        return list(self._proposals)

    # --- write path ----------------------------------------------------------

    @_serialized
    def write(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        kind: MemoryKind,
        content: str,
        project_id: UUID | None = None,
        conversation_id: UUID | None = None,
        preference_origin: PreferenceOrigin = PreferenceOrigin.NONE,
        claim_type: MemoryClaimType | str = MemoryClaimType.ASSERTION,
        confidence: float = 1.0,
        expires_at: datetime | None = None,
        subject_key: str = "",
        provenance: dict[str, Any] | None = None,
        allow_procedural_auto: bool = False,
        scope: str | MemoryScope = "",
        origin: str = "",
        passage: str = "",
        source_message_id: UUID | None = None,
        source_span: str = "",
    ) -> MemoryWriteResult:
        """Controlled write. Policy owns the call — models only propose."""
        if actor != profile_id:
            raise IsolationError("Memory writes require actor == profile_id")
        if kind == MemoryKind.PROCEDURAL and not allow_procedural_auto:
            if provenance and provenance.get("auto_from_success"):
                raise PolicyDeniedError(
                    "Procedural memory cannot be created automatically from a single success"
                )

        scope_enum = self._coerce_scope(scope, project_id=project_id, conversation_id=conversation_id)
        if scope_enum in {MemoryScope.THREAD, MemoryScope.TEMP} and conversation_id is None:
            raise PolicyDeniedError("Thread/temporary memory requires conversation_id")
        if scope_enum is MemoryScope.PROJECT and project_id is None:
            raise PolicyDeniedError("Project memory requires project_id")
        claim_enum = self._coerce_claim(claim_type)
        if claim_enum is MemoryClaimType.CORRECTION:
            # Corrections are explicit by nature.
            if preference_origin is PreferenceOrigin.NONE:
                preference_origin = PreferenceOrigin.EXPLICIT

        subject = subject_key.strip() or self._default_subject(
            kind,
            content,
            preference_origin=preference_origin,
            scope=scope_enum.value,
        )
        family=(provenance or {}).get("multi_memory_family")
        if subject.startswith("provider-") or family:
            if not family or not subject.startswith(f"provider-{family}:") or not (provenance or {}).get("run_id") or not source_message_id:
                raise PolicyDeniedError("Provider-scoped memory requires source run and matching family")
        explicit = preference_origin == PreferenceOrigin.EXPLICIT
        origin_text = (origin or "").strip() or (
            preference_origin.value
            if preference_origin != PreferenceOrigin.NONE
            else "none"
        )
        passage_text = (passage or source_span or "").strip()

        # Register identity aliases so forget covers variants.
        self._register_aliases(subject)

        # Durable forget: tombstone consulted on write (identity + aliases).
        if self._is_blocked(profile_id, project_id, subject) and not explicit:
            return MemoryWriteResult(
                item=MemoryItem(
                    profile_id=profile_id,
                    project_id=project_id,
                    conversation_id=conversation_id,
                    kind=kind,
                    content=content,
                    subject_key=subject,
                    status=MemoryStatus.FORGOTTEN,
                    preference_origin=preference_origin,
                    claim_type=claim_enum,
                    scope=scope_enum,
                    origin=origin_text,
                    passage=passage_text,
                    provenance={"blocked_by_forget": True, "tombstone": True},
                ),
                blocked=True,
            )
        if explicit and self._is_blocked(profile_id, project_id, subject):
            self._unblock(profile_id, project_id, subject)

        active = self._active_for_subject(
            profile_id=profile_id, project_id=project_id, subject_key=subject,
            scope=scope_enum, conversation_id=conversation_id,
        )
        suppressed = self._lifecycle_suppressed(profile_id,project_id,scope_enum,conversation_id,subject)
        if suppressed is not None and not explicit:
            return MemoryWriteResult(item=suppressed,blocked=True)
        if suppressed is not None and suppressed.status == MemoryStatus.ARCHIVED:
            raise PolicyDeniedError("Restore the archived memory explicitly before rewriting it")

        prov = dict(provenance or {})
        prov.setdefault("scope", scope_enum.value)
        prov.setdefault("claim_type", claim_enum.value)
        if source_message_id is not None:
            prov.setdefault("source_message_id", str(source_message_id))
        if source_span:
            prov.setdefault("source_span", source_span)
        if conversation_id is not None:
            prov.setdefault("conversation_id", str(conversation_id))
        prov.setdefault("written_at", _utcnow().isoformat())
        prov.setdefault("origin", origin_text)
        if passage_text:
            prov.setdefault("passage", passage_text)

        # Temp scope: short TTL if caller did not set one.
        if scope_enum is MemoryScope.TEMP and expires_at is None:
            from datetime import timedelta

            expires_at = _utcnow() + timedelta(hours=24)

        if active is None:
            item = MemoryItem(
                profile_id=profile_id,
                project_id=project_id,
                conversation_id=conversation_id,
                kind=kind,
                content=content,
                explicit=explicit,
                preference_origin=preference_origin,
                claim_type=claim_enum,
                scope=scope_enum,
                origin=origin_text,
                passage=passage_text,
                confidence=confidence,
                expires_at=expires_at,
                subject_key=subject,
                provenance=prov,
            )
            self._put(item)
            self._index_item(item)
            return MemoryWriteResult(item=item)

        # An older async extraction must not undo a later user statement.
        before = (active.provenance or {}).get("source_message_created_at")
        incoming = prov.get("source_message_created_at")
        if before and incoming and preference_origin == PreferenceOrigin.INFERRED:
            try:
                if datetime.fromisoformat(str(incoming)) < datetime.fromisoformat(str(before)):
                    return MemoryWriteResult(item=active)
            except (ValueError, TypeError):
                pass

        # Same content: keep the canonical identity, but record a newer
        # confirmation so a late extraction cannot undo it.
        if active.content.strip() == content.strip() and active.kind == kind:
            if incoming:
                try:
                    if not before or datetime.fromisoformat(str(incoming)) > datetime.fromisoformat(str(before)):
                        active.provenance = {**(active.provenance or {}),
                            "source_message_created_at": incoming,
                            "last_confirmation_message_id": str(source_message_id) if source_message_id else None}
                        self._put(active)
                except (ValueError, TypeError):
                    pass
            return MemoryWriteResult(item=active)

        # Explicit preference correction: one active value + supersede prior.
        if preference_origin == PreferenceOrigin.EXPLICIT or claim_enum is MemoryClaimType.CORRECTION:
            return self._apply_correction(
                actor=actor,
                profile_id=profile_id,
                project_id=project_id,
                conversation_id=conversation_id,
                kind=kind,
                content=content,
                preference_origin=preference_origin,
                claim_type=claim_enum,
                scope=scope_enum,
                origin=origin_text,
                passage=passage_text,
                confidence=confidence,
                expires_at=expires_at,
                subject=subject,
                provenance=prov,
                prior=active,
            )

        # Negation of an active assertion → supersede with negation claim.
        if claim_enum is MemoryClaimType.NEGATION and active is not None:
            return self._apply_correction(
                actor=actor,
                profile_id=profile_id,
                project_id=project_id,
                conversation_id=conversation_id,
                kind=kind,
                content=content,
                preference_origin=preference_origin,
                claim_type=claim_enum,
                scope=scope_enum,
                origin=origin_text,
                passage=passage_text,
                confidence=confidence,
                expires_at=expires_at,
                subject=subject,
                provenance={**prov, "negation_of": str(active.id)},
                prior=active,
            )

        # Contradiction: version + mark pending — never overwrite in place.
        # Inferred never auto-wins over an explicit active preference.
        if (
            active.preference_origin == PreferenceOrigin.EXPLICIT
            and preference_origin == PreferenceOrigin.INFERRED
        ):
            return MemoryWriteResult(item=active, contradicted=None, pending_resolution=False)

        active.status = MemoryStatus.CONTRADICTED
        self._put(active)
        self._deindex_item(active.id, tenant_id=str(profile_id))
        self._invalidate_caches(profile_id)
        item = MemoryItem(
            profile_id=profile_id,
            project_id=project_id,
            conversation_id=conversation_id,
            kind=kind,
            content=content,
            explicit=explicit,
            preference_origin=preference_origin,
            claim_type=claim_enum,
            scope=scope_enum,
            origin=origin_text,
            passage=passage_text,
            confidence=confidence,
            expires_at=expires_at,
            version=active.version + 1,
            parent_id=active.id,
            status=MemoryStatus.PENDING_RESOLUTION,
            contradiction_of=active.id,
            subject_key=subject,
            provenance=prov,
        )
        self._put(item)
        self._index_item(item)
        return MemoryWriteResult(item=item, contradicted=active, pending_resolution=True)

    @staticmethod
    def _coerce_scope(
        scope: str | MemoryScope,
        *,
        project_id: UUID | None,
        conversation_id: UUID | None,
    ) -> MemoryScope:
        if isinstance(scope, MemoryScope):
            return scope
        text = (scope or "").strip().lower()
        if text in {s.value for s in MemoryScope}:
            return MemoryScope(text)
        if conversation_id is not None:
            return MemoryScope.THREAD
        if project_id is not None:
            return MemoryScope.PROJECT
        return MemoryScope.PROFILE

    @staticmethod
    def _coerce_claim(claim: MemoryClaimType | str) -> MemoryClaimType:
        if isinstance(claim, MemoryClaimType):
            return claim
        text = (claim or "assertion").strip().lower()
        aliases = {
            "fait": MemoryClaimType.ASSERTION,
            "fact": MemoryClaimType.ASSERTION,
            "pref": MemoryClaimType.ASSERTION,
            "préférence": MemoryClaimType.ASSERTION,
            "preference": MemoryClaimType.ASSERTION,
            "exemple": MemoryClaimType.EXAMPLE,
            "hypothese": MemoryClaimType.HYPOTHESIS,
            "hypothèse": MemoryClaimType.HYPOTHESIS,
            "correction": MemoryClaimType.CORRECTION,
            "negation": MemoryClaimType.NEGATION,
            "négation": MemoryClaimType.NEGATION,
            "rapporte": MemoryClaimType.REPORTED,
            "rapporté": MemoryClaimType.REPORTED,
            "reported": MemoryClaimType.REPORTED,
        }
        if text in aliases:
            return aliases[text]
        try:
            return MemoryClaimType(text)
        except ValueError:
            return MemoryClaimType.ASSERTION

    @_serialized
    def correct(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        subject_key: str,
        content: str,
        project_id: UUID | None = None,
        kind: MemoryKind = MemoryKind.SEMANTIC,
        confidence: float = 1.0,
        provenance: dict[str, Any] | None = None,
        source_message_id: UUID | None = None,
        source_span: str = "",
        scope: str = "profile",
    ) -> MemoryWriteResult:
        """Explicit correction: new ACTIVE value; prior ACTIVE → SUPERSEDED (trace kept)."""
        if actor != profile_id:
            raise IsolationError("Memory correct ACL: actor must equal profile_id")
        subject = subject_key.strip()
        if not subject:
            raise PolicyDeniedError("correct() requires a stable subject_key independent of value")
        if subject.startswith("provider-"):
            raise PolicyDeniedError("Correct provider memory in a source-attributed turn, or archive/forget it")
        scope_enum = self._coerce_scope(scope, project_id=project_id, conversation_id=None)
        if scope_enum in {MemoryScope.THREAD, MemoryScope.TEMP}:
            raise PolicyDeniedError("Use scoped write with conversation_id for thread corrections")
        suppressed=self._lifecycle_suppressed(profile_id,project_id,scope_enum,None,subject)
        if suppressed is not None and suppressed.status==MemoryStatus.ARCHIVED:
            raise PolicyDeniedError("Restore the archived memory explicitly before correcting it")
        prior = self._active_for_subject(
            profile_id=profile_id,
            project_id=project_id,
            subject_key=subject, scope=scope_enum,
        )
        prov = dict(provenance or {})
        prov["correction"] = True
        if prior is not None:
            prov["supersedes"] = str(prior.id)
            prov["previous_content"] = prior.content
        scope_enum = self._coerce_scope(scope, project_id=project_id, conversation_id=None)
        return self._apply_correction(
            actor=actor,
            profile_id=profile_id,
            project_id=project_id,
            kind=kind,
            content=content,
            preference_origin=PreferenceOrigin.EXPLICIT,
            claim_type=MemoryClaimType.CORRECTION,
            scope=scope_enum,
            origin=PreferenceOrigin.EXPLICIT.value,
            passage=source_span or "",
            confidence=confidence,
            expires_at=None,
            subject=subject,
            provenance={
                **prov,
                **(
                    {"source_message_id": str(source_message_id)}
                    if source_message_id
                    else {}
                ),
                **({"source_span": source_span} if source_span else {}),
                "scope": scope_enum.value,
                "written_at": _utcnow().isoformat(),
                "origin": PreferenceOrigin.EXPLICIT.value,
            },
            prior=prior,
        )

    def _apply_correction(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID | None,
        kind: MemoryKind,
        content: str,
        preference_origin: PreferenceOrigin,
        confidence: float,
        expires_at: datetime | None,
        subject: str,
        provenance: dict[str, Any],
        prior: MemoryItem | None,
        conversation_id: UUID | None = None,
        claim_type: MemoryClaimType = MemoryClaimType.CORRECTION,
        scope: MemoryScope = MemoryScope.PROFILE,
        origin: str = "",
        passage: str = "",
    ) -> MemoryWriteResult:
        del actor  # ACL already enforced by caller
        if prior is not None and prior.content.strip() == content.strip():
            return MemoryWriteResult(item=prior, corrected=False)

        version = 1
        parent_id = None
        contradicted = None
        if prior is not None:
            prior.status = MemoryStatus.SUPERSEDED
            self._put(prior)
            # Superseded rows stay out of hybrid retrieval; drop derived vectors.
            self._deindex_item(prior.id, tenant_id=str(profile_id))
            version = prior.version + 1
            parent_id = prior.id
            contradicted = prior

        item = MemoryItem(
            profile_id=profile_id,
            project_id=project_id,
            conversation_id=conversation_id or (prior.conversation_id if prior else None),
            kind=kind,
            content=content,
            explicit=preference_origin == PreferenceOrigin.EXPLICIT,
            preference_origin=preference_origin,
            claim_type=claim_type if claim_type != MemoryClaimType.ASSERTION else MemoryClaimType.CORRECTION,
            scope=scope,
            origin=origin or PreferenceOrigin.EXPLICIT.value,
            passage=passage,
            confidence=confidence,
            expires_at=expires_at,
            version=version,
            parent_id=parent_id,
            status=MemoryStatus.ACTIVE,
            contradiction_of=parent_id,
            subject_key=subject,
            provenance=dict(provenance),
        )
        self._put(item)
        self._index_item(item)
        self._invalidate_caches(profile_id)
        return MemoryWriteResult(
            item=item,
            contradicted=contradicted,
            pending_resolution=False,
            corrected=prior is not None,
        )

    @_serialized
    def resolve_contradiction(
        self,
        *,
        actor: UUID,
        winner_id: UUID,
        loser_ids: Sequence[UUID] | None = None,
    ) -> MemoryItem:
        winner = self._require(winner_id, actor=actor)
        if winner.status not in {MemoryStatus.ACTIVE, MemoryStatus.PENDING_RESOLUTION} or winner.forgotten_at:
            raise PolicyDeniedError("Inactive memory cannot be reactivated")
        if self._is_blocked(winner.profile_id, winner.project_id, winner.subject_key):
            raise PolicyDeniedError("Forgotten subject cannot be reactivated")
        losers = list(loser_ids) if loser_ids is not None else []
        if winner.contradiction_of and winner.contradiction_of not in losers:
            losers.append(winner.contradiction_of)
        for lid in losers:
            loser = self._require(lid, actor=actor)
            if (loser.subject_key != winner.subject_key or loser.project_id != winner.project_id
                    or loser.scope != winner.scope
                    or (winner.scope in {MemoryScope.THREAD, MemoryScope.TEMP}
                        and loser.conversation_id != winner.conversation_id)):
                raise PolicyDeniedError("Contradiction resolution requires same subject_key")
            loser.status = MemoryStatus.SUPERSEDED
            self._put(loser)
            self._deindex_item(loser.id, tenant_id=str(loser.profile_id))
        winner.status = MemoryStatus.ACTIVE
        self._put(winner)
        self._index_item(winner)
        self._invalidate_caches(winner.profile_id)
        return winner

    # --- search / ACL --------------------------------------------------------

    @_serialized
    def search(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID | None = None,
        conversation_id: UUID | None = None,
        query: str = "",
        kinds: Sequence[MemoryKind] | None = None,
        include_inferred: bool = True,
        include_history: bool = False,
        include_profile: bool = True,
        include_project: bool = True,
        limit: int = 20,
        hybrid: bool = True,
        embedding_provider: str | None = None,
        statuses: Sequence[str] | None = None,
        diagnostics: dict[str, Any] | None = None,
        provider_family: str | None = None,
        candidate_filter: Any | None = None,
    ) -> list[MemoryItem]:
        """Hybrid retrieval (lexical + embeddings) with mandatory ACL filters.

        When a durable store is present, filtered SQL lexical search runs first
        (actor/project/status/limit) — no full-table hydrate for a turn query.
        Vectors only add hits when they gain something the lexical pass missed.
        """
        if actor != profile_id:
            raise IsolationError("Memory search ACL: actor must equal profile_id")

        now = _utcnow()
        if diagnostics is not None:
            diagnostics.update(backend="local_concept" if hybrid else "lexical",
                               neural_configured=memory_embedding_provider() == "local-semantic",
                               neural_hits=0, candidates=0, results=0)
        q = query.strip().lower()
        kind_set = set(kinds) if kinds else None
        status_filter = {
            MemoryStatus.ACTIVE,
            MemoryStatus.PENDING_RESOLUTION,
        }
        if include_history:
            status_filter = set(MemoryStatus)
        if statuses:
            status_filter = {MemoryStatus(s) for s in statuses}

        # Prefer filtered SQL when querying — avoid loading every row.
        # Chat path uses useful terms (not the whole natural phrase) under budget.
        sql_ids: list[UUID] | None = None
        short_queries = derive_memory_queries(query) or [q]
        search_terms = useful_search_terms(query) if q else []
        if hybrid:
            # Preserve clause-specific concepts; retrieval is not restricted
            # to the first eight words of a compound question.
            search_terms = expand_terms(list(dict.fromkeys(
                search_terms + [t for sq in short_queries for t in useful_search_terms(sq)])))
        sql_query = " ".join(search_terms) if search_terms else query
        if self._store is not None and q and hasattr(self._store, "lexical_search"):
            try:
                status_values = [s.value for s in status_filter] if not include_history else None
                try:
                    sql_ids = list(
                        self._store.lexical_search(
                            profile_id=profile_id,
                            query=sql_query,
                            project_id=project_id,
                            statuses=status_values,
                            limit=max(limit, 32),
                            include_profile_rows=include_profile,
                            include_project_rows=include_project,
                            terms=search_terms or None,
                            conversation_id=conversation_id,
                        )
                    )
                except TypeError:
                    # Older store signature without ``terms``.
                    sql_ids = list(
                        self._store.lexical_search(
                            profile_id=profile_id,
                            query=sql_query,
                            project_id=project_id,
                            statuses=status_values,
                            limit=max(limit, 32),
                            include_profile_rows=include_profile,
                            include_project_rows=include_project,
                        )
                    )
                self._sql_search_calls += 1
                if hybrid:
                    for sq in short_queries:
                        terms = expand_terms(useful_search_terms(sq))
                        if not terms:
                            continue
                        try:
                            sql_ids.extend(self._store.lexical_search(
                                profile_id=profile_id, query=" ".join(terms), terms=terms,
                                project_id=project_id, statuses=status_values,
                                limit=max(limit, 16), include_profile_rows=include_profile,
                                include_project_rows=include_project,
                                conversation_id=conversation_id))
                        except TypeError:
                            break
                    sql_ids = list(dict.fromkeys(sql_ids))
                for mid in sql_ids:
                    # Re-read canonical row even if it is in process cache.
                    got = self._store.get_item(mid)
                    if got is not None:
                        self._items[got.id] = got
                    else:
                        self._items.pop(mid, None)
            except TypeError:
                # Older store signature — fall through to hydrate.
                sql_ids = None
            except Exception:
                sql_ids = None

        if sql_ids is None:
            self._hydrate(profile_id)

        source_items: list[MemoryItem]
        if sql_ids is not None:
            source_items = [self._items[i] for i in sql_ids if i in self._items]
            source_items.extend(m for m in self._items.values() if m.scope is MemoryScope.TEMP
                                and m.profile_id == profile_id and m.conversation_id == conversation_id)
        else:
            source_items = list(self._iter_items(profile_id))

        semantic_scores: dict[UUID, float] = {}
        # A true local neural model may retrieve items missed by SQL entirely.
        # The hash fallback is never considered a semantic signal.
        if hybrid and q and self._embeddings is not None and not include_history:
            provider = memory_embedding_provider()
            if provider == "local-semantic":
                try:
                    query_vec = self._embeddings.embed(query, provider=provider, profile_id=profile_id)
                    if not query_vec.stub and query_vec.provider == provider:
                        if self._store is not None and hasattr(self._store, "search_memory_embeddings"):
                            if hasattr(self._store, "unindexed_memories"):
                                # Bounded migration of preexisting rows, never a full re-encode.
                                for row in self._store.unindexed_memories(
                                        profile_id=profile_id, project_id=project_id,
                                        conversation_id=conversation_id, include_profile=include_profile,
                                        include_project=include_project, model=query_vec.model, limit=16):
                                    self._index_item(row)
                            vector_hits = self._store.search_memory_embeddings(
                                profile_id=profile_id, project_id=project_id,
                                conversation_id=conversation_id, include_profile=include_profile,
                                include_project=include_project, query=query_vec, limit=max(32, limit*4))
                        else:
                            vector_hits = self._embeddings.search(
                                query, tenant_id=str(profile_id), provider=provider, limit=max(32, limit*4))
                        if diagnostics is not None:
                            diagnostics.update(backend="local_neural_hybrid",
                                               neural_model=query_vec.model, neural_dims=query_vec.dims)
                        for hit in vector_hits:
                            if not isinstance(hit, dict) or not hit.get("id"):
                                continue
                            mid = UUID(str(hit["id"]))
                            score = float(hit.get("score") or 0)
                            if score < 0.72:
                                continue
                            row = (self._store.get_item(mid) if self._store is not None
                                   else self._items.get(mid))
                            if row is not None:
                                semantic_scores[mid] = score
                                source_items = [x for x in source_items if x.id != mid]
                                source_items.append(row)
                except Exception:
                    # Local model missing or incompatible: transparent lexical/concept path.
                    semantic_scores.clear()
                    if diagnostics is not None:
                        diagnostics.update(backend="local_concept", neural_status="unavailable")
        candidates: list[MemoryItem] = []
        seen_candidates: set[UUID] = set()
        for item in source_items:
            if item.id in seen_candidates:
                continue
            seen_candidates.add(item.id)
            if item.purged:
                continue
            if item.forgotten_at is not None and not include_history and MemoryStatus.FORGOTTEN not in status_filter:
                continue
            if item.profile_id != profile_id:
                continue
            if item.project_id is not None:
                if not include_project:
                    continue
                if project_id is None or item.project_id != project_id:
                    continue
            else:
                if not include_profile:
                    continue
                if project_id is not None and item.kind == MemoryKind.PROJECT:
                    continue

            # Scope gates: thread rows only in their conversation; temp always
            # checked via expires_at below.
            scope = getattr(item, "scope", MemoryScope.PROFILE) or MemoryScope.PROFILE
            if scope in {MemoryScope.THREAD, MemoryScope.TEMP}:
                if conversation_id is None or item.conversation_id != conversation_id:
                    continue
            if scope is MemoryScope.PROJECT and (project_id is None or item.project_id != project_id):
                continue

            if item.status not in status_filter:
                continue

            if item.expires_at is not None and item.expires_at <= now:
                if item.status == MemoryStatus.ACTIVE:
                    item.status = MemoryStatus.EXPIRED
                    self._put(item)
                    self._deindex_item(item.id, tenant_id=str(profile_id))
                if MemoryStatus.EXPIRED not in status_filter:
                    continue

            if kind_set is not None and item.kind not in kind_set:
                continue
            if (
                not include_inferred
                and item.preference_origin == PreferenceOrigin.INFERRED
            ):
                continue
            # Provider-isolated learned rows never enter ambient/global recall.
            family=(item.provenance or {}).get("multi_memory_family")
            if item.subject_key.startswith("provider-") and not family:
                continue
            if family and family != provider_family:
                continue
            if candidate_filter is not None and not candidate_filter(item):
                continue
            candidates.append(item)

        if diagnostics is not None:
            diagnostics.update(candidates=len(candidates),
                               neural_hits=sum(m.id in semantic_scores for m in candidates))
        if not q:
            # Same ACL/status/expiry filters as a nonempty query.
            candidates.sort(key=lambda m: (m.version, m.created_at), reverse=True)
            result = candidates[: max(0, limit)]
            if diagnostics is not None:
                diagnostics["results"] = len(result)
            return result

        ranked: list[tuple[float, MemoryItem]] = []
        for item in candidates:
            exact = max((self._lexical_score(sq, item) for sq in short_queries), default=0.0)
            relevant = any(self._is_relevant(sq, item) for sq in short_queries)
            concept = (max((concept_score(sq, f"{item.content} {item.subject_key}")
                            for sq in short_queries), default=0.0) if hybrid else 0.0)
            neural = semantic_scores.get(item.id, 0.0)
            if not relevant and concept < 0.67 and neural < 0.72:
                continue
            # Comparable, bounded scores. An exact match wins ties over a
            # dictionary expansion; semantic-only candidates remain eligible.
            score = max(exact if relevant else 0.0, concept * 0.82, neural * 0.95)
            ranked.append((score, item))
        ranked.sort(key=lambda x: (x[0], x[1].preference_origin == PreferenceOrigin.EXPLICIT,
                                   x[1].version, x[1].created_at), reverse=True)
        result = [item for _, item in ranked[:max(0, limit)]]
        if diagnostics is not None:
            diagnostics["results"] = len(result)
            diagnostics["neural_admitted"] = sum(m.id in semantic_scores for m in result)
        return result

    def get(self, memory_id: UUID, *, actor: UUID) -> MemoryItem:
        return self._require(memory_id, actor=actor)

    def list_active(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID | None = None,
        subject_key: str | None = None,
    ) -> list[MemoryItem]:
        rows = self.search(
            actor=actor,
            profile_id=profile_id,
            project_id=project_id,
            query="",
            limit=10_000,
            hybrid=False,
        )
        if subject_key:
            rows = [r for r in rows if r.subject_key == subject_key]
        return rows

    @_serialized
    def manage(self, *, actor: UUID, project_id=None, conversation_id=None,
               scope="", status="", query="", offset=0, limit=50):
        """Management-only rows. Never expose forgotten or temporary content."""
        self._hydrate(actor)
        wanted = MemoryStatus(status) if status else None
        kind = MemoryScope(scope) if scope else None
        q = query.strip().casefold()
        rows = [m for m in self._iter_items(actor)
                if not m.purged and not m.forgotten_at and m.status is not MemoryStatus.FORGOTTEN
                and m.scope is not MemoryScope.TEMP and m.project_id == project_id
                and (conversation_id is None or m.conversation_id == conversation_id)
                and (kind is None or m.scope is kind)
                and (wanted is None or m.status is wanted)
                and (not q or q in (m.content + " " + m.subject_key + " " + m.origin).casefold())]
        rows.sort(key=lambda m:(m.created_at,str(m.id)),reverse=True)
        return rows[max(0,offset):max(0,offset)+min(500,max(1,limit))]

    # --- lifecycle -----------------------------------------------------------

    @staticmethod
    def _location(project_id,scope,conversation_id):
        return {"project_id":str(project_id) if project_id else None,
                "scope":scope.value,"conversation_id":str(conversation_id) if
                conversation_id and scope == MemoryScope.THREAD else None}

    @staticmethod
    def _same_lifecycle_subject(a, b):
        # Extraction can change namespace or canonical scope of a subject.
        a, b = subject_identity_key(a), subject_identity_key(b)
        aa, bb = a.split(":"), b.split(":")
        return a == b or (len(aa) == len(bb) == 3 and aa[-2:] == bb[-2:])

    def _lifecycle_suppressed(self, profile_id, project_id, scope, conversation_id, subject):
        self._hydrate(profile_id)
        location = self._location(project_id,scope,conversation_id)
        for item in self._iter_items(profile_id):
            if not self._same_lifecycle_subject(item.subject_key, subject):
                continue
            here = self._location(item.project_id,item.scope,item.conversation_id)
            if item.status == MemoryStatus.ARCHIVED and (here == location or
                    (here["scope"] == "profile" and here["project_id"] is None)) :
                return item
            if here != location and location in (item.provenance or {}).get("previous_locations",[]):
                return item
        return None

    @_serialized
    def lifecycle(self, memory_id, *, actor, version, action, scope=None,
                  project_id=None, conversation_id=None):
        """Explicit owner operation; preserve identity and source provenance."""
        item = self._require(memory_id,actor=actor)
        if type(version) is not int or item.version != version:
            raise VersionConflictError("Memory changed; reload")
        if item.scope == MemoryScope.TEMP or item.forgotten_at or item.purged:
            raise PolicyDeniedError("Temporary or forgotten memory cannot be restored or moved")
        if item.expires_at and item.expires_at <= _utcnow():
            raise PolicyDeniedError("Expired memory cannot be restored or moved")
        if action == "archive" and item.status == MemoryStatus.ACTIVE:
            updated = item.model_copy(update={"status":MemoryStatus.ARCHIVED})
        elif action == "restore" and item.status == MemoryStatus.ARCHIVED:
            if self._is_blocked(actor,item.project_id,item.subject_key):
                raise PolicyDeniedError("Forgotten subject cannot be restored")
            updated = item.model_copy(update={"status":MemoryStatus.ACTIVE})
        elif action == "move" and item.status in {MemoryStatus.ACTIVE,MemoryStatus.ARCHIVED}:
            target = MemoryScope(scope)
            if target == MemoryScope.TEMP:
                raise PolicyDeniedError("Cannot move durable memory to temporary scope")
            if target == MemoryScope.PROJECT and (project_id is None or conversation_id):
                raise PolicyDeniedError("Project required; no thread")
            if target == MemoryScope.THREAD and conversation_id is None:
                raise PolicyDeniedError("Thread required")
            if target == MemoryScope.PROFILE and (project_id or conversation_id):
                raise PolicyDeniedError("Profile scope has no project or thread")
            if self._is_blocked(actor,project_id,item.subject_key):
                raise PolicyDeniedError("Destination subject was forgotten")
            previous = self._location(item.project_id,item.scope,item.conversation_id)
            provenance = dict(item.provenance or {})
            provenance.setdefault("original_location",previous)
            provenance["previous_locations"] = list(provenance.get("previous_locations",[]))+[previous]
            updated = item.model_copy(update={"scope":target,"project_id":project_id,
                "conversation_id":conversation_id,"provenance":provenance})
        else:
            raise PolicyDeniedError("Invalid memory lifecycle transition")
        self._hydrate(actor)
        for other in self._iter_items(actor):
            if other.id!=item.id and other.status in {MemoryStatus.ACTIVE,MemoryStatus.ARCHIVED,MemoryStatus.PENDING_RESOLUTION} and (
                    other.project_id==updated.project_id and other.scope==updated.scope and
                    (updated.scope!=MemoryScope.THREAD or other.conversation_id==updated.conversation_id) and
                    self._same_lifecycle_subject(other.subject_key,updated.subject_key)):
                raise VersionConflictError("Destination already contains this subject")
        updated.version = item.version+1
        updated.provenance = {**updated.provenance,"lifecycle":list(updated.provenance.get("lifecycle",[]))+[
            {"action":action,"at":_utcnow().isoformat(),"version":updated.version}]}
        if self._store is not None and hasattr(self._store,"update_lifecycle"):
            self._store.update_lifecycle(updated,version)
            self._items[updated.id]=updated
        else:
            self._put(updated)
        self._deindex_item(updated.id,tenant_id=str(actor))
        if updated.status == MemoryStatus.ACTIVE:
            self._index_item(updated)
        self._invalidate_caches(actor)
        return updated


    @_serialized
    def expire_due(self, *, now: datetime | None = None) -> list[MemoryItem]:
        stamp = now or _utcnow()
        expired: list[MemoryItem] = []
        for item in self._items.values():
            if item.purged or item.status in {MemoryStatus.FORGOTTEN, MemoryStatus.ARCHIVED}:
                continue
            if item.expires_at is not None and item.expires_at <= stamp:
                if item.status != MemoryStatus.EXPIRED:
                    item.status = MemoryStatus.EXPIRED
                    self._put(item)
                    self._deindex_item(item.id, tenant_id=str(item.profile_id))
                    expired.append(item)
        return expired

    @_serialized
    def forget(self, memory_id: UUID, *, actor: UUID) -> MemoryItem:
        item = self._require(memory_id, actor=actor)
        item.status = MemoryStatus.FORGOTTEN
        item.forgotten_at = _utcnow()
        self._put(item)
        self._deindex_item(item.id, tenant_id=str(item.profile_id))
        aliases = self._block_with_aliases(
            item.profile_id, item.project_id, item.subject_key, reason="forget"
        )
        item.provenance = {
            **(item.provenance or {}),
            "tombstone_aliases": aliases,
        }
        self._put(item)
        self._invalidate_caches(item.profile_id)
        return item

    @_serialized
    def forget_subject(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        subject_key: str,
        project_id: UUID | None = None,
    ) -> list[MemoryItem]:
        """Forget every non-purged row for a subject + aliases (active + history)."""
        if actor != profile_id:
            raise IsolationError("Memory forget ACL: actor must equal profile_id")
        self._hydrate(profile_id)
        alias_set = set(subject_aliases(subject_key))
        forgotten: list[MemoryItem] = []
        for item in list(self._iter_items(profile_id)):
            if item.purged or item.profile_id != profile_id:
                continue
            if item.project_id != project_id:
                continue
            if item.subject_key not in alias_set and item.subject_key != subject_key:
                # Also match by identity key.
                if subject_identity_key(item.subject_key) != subject_identity_key(
                    subject_key
                ):
                    continue
            if item.status == MemoryStatus.FORGOTTEN:
                continue
            forgotten.append(self.forget(item.id, actor=actor))
        self._block_with_aliases(
            profile_id, project_id, subject_key, reason="forget_subject"
        )
        return forgotten

    def apply_op(
        self,
        *,
        op: str,
        actor: UUID,
        profile_id: UUID,
        subject_key: str = "",
        content: str = "",
        memory_id: UUID | None = None,
        project_id: UUID | None = None,
        scope: str = "profile",
        provenance: dict[str, Any] | None = None,
    ) -> MemoryOpResult:
        """Unified correct / forget / explicit write with versioned result."""
        name = (op or "").strip().lower()
        if name in {"forget", "oublier"}:
            if memory_id is not None:
                item = self.forget(memory_id, actor=actor)
                aliases = subject_aliases(item.subject_key)
                return MemoryOpResult(
                    op="forget",
                    write=MemoryWriteResult(item=item, forgotten=True),
                    forgotten=[item],
                    tombstones=aliases,
                    aliases=aliases,
                )
            rows = self.forget_subject(
                actor=actor,
                profile_id=profile_id,
                subject_key=subject_key,
                project_id=project_id,
            )
            aliases = subject_aliases(subject_key)
            return MemoryOpResult(
                op="forget",
                forgotten=rows,
                tombstones=aliases,
                aliases=aliases,
            )
        if name in {"correct", "corriger"}:
            write = self.correct(
                actor=actor,
                profile_id=profile_id,
                subject_key=subject_key,
                content=content,
                project_id=project_id,
                scope=scope,
                provenance=provenance,
            )
            return MemoryOpResult(
                op="correct",
                write=write,
                aliases=subject_aliases(subject_key),
            )
        if name in {"write", "explicit", "retenir", "remember"}:
            write = self.write(
                actor=actor,
                profile_id=profile_id,
                kind=MemoryKind.SEMANTIC,
                content=content,
                project_id=project_id,
                preference_origin=PreferenceOrigin.EXPLICIT,
                claim_type=MemoryClaimType.ASSERTION,
                subject_key=subject_key,
                scope=scope,
                provenance=provenance,
            )
            return MemoryOpResult(
                op="write",
                write=write,
                aliases=subject_aliases(write.item.subject_key),
            )
        raise PolicyDeniedError(f"Unknown memory op '{op}'")

    def _invalidate_caches(self, profile_id: UUID) -> None:
        try:
            from double_miroir.app.cache.local import EMBED_CACHE, SUMMARY_CACHE

            SUMMARY_CACHE.invalidate_profile(str(profile_id))
            EMBED_CACHE.invalidate_profile(str(profile_id))
        except Exception:
            pass
        for hook in list(self._invalidation_hooks):
            try:
                hook(profile_id)
            except Exception:
                pass

    @_serialized
    def purge(self, memory_id: UUID, *, actor: UUID) -> None:
        """Hard suppression for isolation / deletion demos."""
        item = self._require(memory_id, actor=actor)
        item.status = MemoryStatus.FORGOTTEN
        item.forgotten_at = item.forgotten_at or _utcnow()
        item.purged = True
        item.content = ""
        self._put(item)
        self._deindex_item(item.id, tenant_id=str(item.profile_id))
        self._block(item.profile_id, item.project_id, item.subject_key, reason="purge")
        self._invalidate_caches(item.profile_id)

    def export(
        self,
        *,
        actor: UUID,
        profile_id: UUID,
        project_id: UUID | None = None,
        include_forgotten: bool = False,
    ) -> list[dict[str, Any]]:
        if actor != profile_id:
            raise IsolationError("Memory export ACL: actor must equal profile_id")
        rows = self.search(
            actor=actor,
            profile_id=profile_id,
            project_id=project_id,
            include_history=True,
            limit=10_000,
            hybrid=False,
        )
        if not include_forgotten:
            rows = [
                r
                for r in rows
                if r.status
                not in {
                    MemoryStatus.FORGOTTEN,
                    MemoryStatus.SUPERSEDED,
                    MemoryStatus.CONTRADICTED,
                    MemoryStatus.EXPIRED,
                }
            ]
        return [
            {
                "id": str(m.id),
                "kind": m.kind.value,
                "content": m.content,
                "preference_origin": m.preference_origin.value,
                "explicit": m.explicit,
                "confidence": m.confidence,
                "status": m.status.value,
                "version": m.version,
                "subject_key": m.subject_key,
                "project_id": str(m.project_id) if m.project_id else None,
                "expires_at": m.expires_at.isoformat() if m.expires_at else None,
                "created_at": m.created_at.isoformat(),
                "provenance": m.provenance,
                "parent_id": str(m.parent_id) if m.parent_id else None,
            }
            for m in rows
            if not m.purged
        ]

    # --- indexing ------------------------------------------------------------

    def _index_item(self, item: MemoryItem) -> None:
        if self._embeddings is None:
            return
        if item.status is not MemoryStatus.ACTIVE or item.scope is MemoryScope.TEMP:
            return
        try:
            result = self._embeddings.upsert_memory_vector(
                memory_id=item.id,
                text=item.content,
                tenant_id=str(item.profile_id),
                provider=memory_embedding_provider(),
                metadata={
                    "subject_key": item.subject_key,
                    "status": item.status.value,
                    "kind": item.kind.value,
                },
            )
            if (self._store is not None and hasattr(self._store, "upsert_memory_embedding")
                    and result.provider == "local-semantic" and not result.stub):
                self._store.upsert_memory_embedding(item, result)
            self._index_ops += 1
        except Exception:
            pass

    def _deindex_item(self, memory_id: UUID, *, tenant_id: str) -> None:
        if self._store is not None and hasattr(self._store, "delete_memory_embedding"):
            try:
                self._store.delete_memory_embedding(memory_id, profile_id=UUID(tenant_id))
            except Exception:
                # The canonical row is already inactive; scoped SQL joins fail
                # closed even if cleanup failed. Surface cleanup on next audit.
                pass
        if self._embeddings is None:
            return
        try:
            self._embeddings.delete_memory_vector(memory_id, tenant_id=tenant_id)
        except Exception:
            pass

    # --- internals -----------------------------------------------------------

    def _require(self, memory_id: UUID, *, actor: UUID) -> MemoryItem:
        item = self._items.get(memory_id)
        if self._store is not None and (item is None or item.scope is not MemoryScope.TEMP):
            item = self._store.get_item(memory_id)
            if item is not None:
                self._items[item.id] = item
        if item is None:
            raise NotFoundError(f"Unknown memory {memory_id}")
        if item.purged:
            raise NotFoundError(f"Unknown memory {memory_id}")
        if item.profile_id != actor:
            raise IsolationError("Cross-profile memory access denied")
        return item

    def _active_for_subject(
        self,
        *,
        profile_id: UUID,
        project_id: UUID | None,
        subject_key: str,
        scope: MemoryScope = MemoryScope.PROFILE,
        conversation_id: UUID | None = None,
    ) -> MemoryItem | None:
        self._hydrate(profile_id)
        candidates: list[MemoryItem] = []
        for item in self._iter_items(profile_id):
            if item.purged:
                continue
            if item.profile_id != profile_id:
                continue
            if item.project_id != project_id:
                continue
            if (item.subject_key.startswith("provider-") or subject_key.startswith("provider-")) and item.subject_key != subject_key:
                continue
            if item.scope != scope or (item.subject_key != subject_key and not
                    (item.provenance.get("previous_locations") and
                     self._same_lifecycle_subject(item.subject_key, subject_key))):
                continue
            if scope in {MemoryScope.THREAD, MemoryScope.TEMP} and item.conversation_id != conversation_id:
                continue
            if item.status == MemoryStatus.ACTIVE:
                candidates.append(item)
        if not candidates:
            return None
        candidates.sort(key=lambda m: m.version, reverse=True)
        return candidates[0]

    def _put(self, item: MemoryItem) -> None:
        self._items[item.id] = item
        if self._store is not None and item.scope is not MemoryScope.TEMP:
            self._store.upsert_item(item)

    def _hydrate(self, profile_id: UUID) -> None:
        if self._store is None:
            return
        # Drop stale rows in this process; keep only genuinely volatile temp rows.
        for key in [k for k, item in self._items.items()
                    if item.profile_id == profile_id and item.scope is not MemoryScope.TEMP]:
            self._items.pop(key, None)
        for item in self._store.list_for_profile(profile_id=profile_id):
            self._items[item.id] = item

    def _iter_items(self, profile_id: UUID | None = None):
        if profile_id is None:
            return list(self._items.values())
        return [m for m in self._items.values() if m.profile_id == profile_id]

    def _block_key(
        self, profile_id: UUID, project_id: UUID | None, subject_key: str
    ) -> tuple[str, str, str]:
        return (str(profile_id), str(project_id) if project_id else "-", subject_key)

    def _register_aliases(self, subject_key: str) -> None:
        if not subject_key:
            return
        ident = subject_identity_key(subject_key)
        bucket = self._alias_map.setdefault(ident, set())
        for alias in subject_aliases(subject_key):
            bucket.add(alias)

    def _aliases_for(self, subject_key: str) -> list[str]:
        self._register_aliases(subject_key)
        ident = subject_identity_key(subject_key)
        known = set(subject_aliases(subject_key))
        known |= self._alias_map.get(ident, set())
        return sorted(known)

    def _is_blocked(
        self, profile_id: UUID, project_id: UUID | None, subject_key: str
    ) -> bool:
        for alias in self._aliases_for(subject_key):
            if self._store is not None:
                try:
                    if bool(
                        self._store.is_blocked(
                            profile_id=profile_id,
                            project_id=project_id,
                            subject_key=alias,
                        )
                    ):
                        return True
                except Exception:
                    pass
            if self._block_key(profile_id, project_id, alias) in self._blocks:
                return True
        return False

    def _block(
        self,
        profile_id: UUID,
        project_id: UUID | None,
        subject_key: str,
        *,
        reason: str = "forget",
    ) -> None:
        if not subject_key:
            return
        self._blocks.add(self._block_key(profile_id, project_id, subject_key))
        if self._store is not None:
            try:
                self._store.block_subject(
                    profile_id=profile_id,
                    project_id=project_id,
                    subject_key=subject_key,
                    reason=reason,
                )
            except Exception:
                pass

    def _block_with_aliases(
        self,
        profile_id: UUID,
        project_id: UUID | None,
        subject_key: str,
        *,
        reason: str = "forget",
    ) -> list[str]:
        aliases = self._aliases_for(subject_key)
        for alias in aliases:
            self._block(profile_id, project_id, alias, reason=reason)
        return aliases

    def _unblock(
        self, profile_id: UUID, project_id: UUID | None, subject_key: str
    ) -> None:
        for alias in self._aliases_for(subject_key):
            self._blocks.discard(self._block_key(profile_id, project_id, alias))
            if self._store is not None:
                try:
                    self._store.unblock_subject(
                        profile_id=profile_id,
                        project_id=project_id,
                        subject_key=alias,
                    )
                except Exception:
                    pass

    def _is_relevant(self, query: str, item: MemoryItem) -> bool:
        """Lexical relevance gate — empty result is normal for off-topic queries."""
        q = (query or "").strip().lower()
        if not q:
            return True
        blob = f"{item.content} {item.subject_key}".lower()
        if q in blob:
            return True
        q_tokens = useful_search_terms(q) or [
            t for t in _TOKEN_RE.findall(q) if len(t) >= 3
        ]
        if not q_tokens:
            return False
        hits = sum(1 for t in q_tokens if t in blob)
        return (hits / float(len(q_tokens))) >= float(self.relevance_min_overlap)

    def _lexical_score(self, query: str, item: MemoryItem) -> float:
        """Bounded [0, 1] overlap score for ranking (not a write gate)."""
        terms = useful_search_terms(query)
        if not terms:
            return 0.0
        blob = f"{item.content} {item.subject_key}".lower()
        hits = sum(1 for t in terms if t in blob)
        return min(1.0, hits / float(len(terms)))

    @staticmethod
    def _default_subject(
        kind: MemoryKind,
        content: str,
        *,
        preference_origin: PreferenceOrigin = PreferenceOrigin.NONE,
        scope: str = "profile",
    ) -> str:
        """Stable subject — namespace:scope:entity:attribute (value-independent)."""
        text = " ".join(content.strip().split())
        entity = kind.value
        attr = "value"
        # Strip wrappers like "[préférence] thème: sombre"
        body = text
        if body.startswith("[") and "]" in body:
            inside = body[1 : body.index("]")]
            rest = body[body.index("]") + 1 :].strip()
            if inside:
                entity = inside.lower().replace(" ", "_")[:48]
            body = rest or body
        prefer_lhs = preference_origin in {
            PreferenceOrigin.EXPLICIT,
            PreferenceOrigin.INFERRED,
        } or kind == MemoryKind.SEMANTIC
        if prefer_lhs:
            for sep in (":", "="):
                if sep in body:
                    left = body.split(sep, 1)[0].strip().lower()
                    if left:
                        attr = left[:48]
                        break
        if attr == "value":
            toks = _TOKEN_RE.findall(body.lower())
            attr = (toks[0] if toks else body[:48].lower()) or "value"
        ns = (
            "inferred"
            if preference_origin == PreferenceOrigin.INFERRED
            else ("explicit" if preference_origin == PreferenceOrigin.EXPLICIT else kind.value)
        )
        return stable_subject_key(
            entity=entity, attribute=attr, scope=scope or "profile", namespace=ns
        )
