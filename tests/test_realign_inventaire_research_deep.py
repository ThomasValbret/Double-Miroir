"""Inventaire Partie III — research.deep allowlist + announce vs auto-run."""

from __future__ import annotations

from double_miroir.adapters.providers.packs import openai_pack
from double_miroir.app.conversation.intake import IntentRoute
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.tools.execution_allowlist import CHAT_SUPPORTED_TOOLS


def test_research_deep_in_chat_supported_tools():
    assert "research.deep" in CHAT_SUPPORTED_TOOLS
    assert "research.status" in CHAT_SUPPORTED_TOOLS
    assert "research.evidence" in CHAT_SUPPORTED_TOOLS
    assert "search.cited" in CHAT_SUPPORTED_TOOLS


def test_simple_web_autorun_is_search_cited_only():
    intent = IntentRoute(recherche_web=True, conversationnelle=False, urgence_outils="haute")
    assert intent.tool_names() == ["search.cited"]
    announced = intent.announced_tool_names()
    assert "research.deep" in announced
    assert "research.status" in announced
    assert "research.evidence" in announced
    assert "search.cited" in announced


def test_documentary_reason_autoruns_research_deep():
    intent = IntentRoute(
        recherche_web=True,
        conversationnelle=False,
        urgence_outils="haute",
        reason="deep research documentaire",
    )
    assert intent.tool_names() == ["research.deep"]
    assert "search.cited" in intent.announced_tool_names()


def test_pack_filter_keeps_research_deep_announced():
    svc = ConversationService()
    intent = IntentRoute(recherche_web=True, conversationnelle=False, urgence_outils="haute")
    pack = openai_pack(model="gpt-4o-mini")
    announced = svc._resolve_announced_tools(intent, pack=pack)
    assert "research.deep" in announced
    assert "search.cited" in announced
    # Auto-run subset survives pack ∩ announced.
    auto = [n for n in intent.tool_names() if n in set(announced)]
    assert auto == ["search.cited"]
