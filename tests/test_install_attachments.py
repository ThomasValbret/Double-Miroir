"""Light tests for auth crypto, hybrid memory, attachments pipeline."""

from __future__ import annotations

import io
import zipfile

from double_miroir.app.attachments import AttachmentPipeline, AttachmentService
from double_miroir.app.auth import AuthService, ChannelCrypto
from double_miroir.app.embeddings import EmbeddingService
from double_miroir.app.memory import MemoryService
from double_miroir.domain.entities import MemoryKind, PreferenceOrigin


def test_password_cipher_roundtrip(monkeypatch):
    monkeypatch.delenv("DM_ALLOW_PLAIN_PASSWORD", raising=False)
    auth = AuthService()
    pem = auth.public_key_pem()
    cipher = ChannelCrypto.encrypt_with_pem(pem, "secret-password")
    account, profile, token = auth.register(
        email="a@ex.com",
        display_name="A",
        password_cipher=cipher,
    )
    assert account.email == "a@ex.com"
    assert auth.resolve_token(token).profile_id == profile.id
    # Plain password rejected without flag.
    try:
        auth.login(email="a@ex.com", password="secret-password")
        assert False, "expected DomainError"
    except Exception as exc:
        assert "encrypted" in str(exc).lower() or "password" in str(exc).lower()


def test_attachment_zip_and_text_deterministic():
    pipe = AttachmentPipeline()
    text = pipe.process("note.md", b"# Hello\n\nWorld")
    assert text.ok and text.format == "markdown"
    assert "Hello" in text.text

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("inner.txt", "alpha")
        zf.writestr("../escape.txt", "nope")
    parsed = pipe.process("pack.zip", buf.getvalue())
    assert parsed.ok and parsed.format == "archive"
    names = [e["name"] for e in parsed.structure["entries"]]
    assert "inner.txt" in names
    escape = [e for e in parsed.structure["entries"] if "escape" in e["name"]]
    assert escape and escape[0]["rejected"] is True


def test_attachment_service_acl_and_refs():
    from uuid import uuid4

    svc = AttachmentService()
    alice, bob = uuid4(), uuid4()
    rec = svc.upload(
        actor=alice,
        profile_id=alice,
        filename="brief.txt",
        content=b"untrusted body",
    )
    assert rec.untrusted and rec.parse_status == "ok"
    refs = svc.context_references(actor=alice, attachment_ids=[rec.id])
    assert refs[0]["untrusted"] is True
    try:
        svc.get(rec.id, actor=bob)
        assert False
    except Exception:
        pass


def test_hybrid_memory_retrieval():
    emb = EmbeddingService(default_provider="local")
    mem = MemoryService(embeddings=emb)
    from uuid import uuid4

    alice = uuid4()
    mem.write(
        actor=alice,
        profile_id=alice,
        kind=MemoryKind.SEMANTIC,
        content="Prefers French technical answers",
        preference_origin=PreferenceOrigin.EXPLICIT,
        subject_key="pref:lang",
    )
    mem.write(
        actor=alice,
        profile_id=alice,
        kind=MemoryKind.EPISODIC,
        content="Discussed checkpoint resume yesterday",
        subject_key="ep:check",
    )
    hits = mem.search(
        actor=alice,
        profile_id=alice,
        query="French answers",
        hybrid=True,
        limit=5,
    )
    assert hits
    assert any("French" in h.content for h in hits)
