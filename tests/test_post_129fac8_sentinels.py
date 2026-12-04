"""Sentinelles non-régression des acquis tip 129fac8.

Délègue aux recettes déjà présentes — pas de réimplémentation métier.
Échoue si une cible disparaît ou si une recette sans fixture régresse.
"""

from __future__ import annotations

import importlib.util
import inspect
from pathlib import Path

import pytest

from double_miroir.app.artifacts.code_canvas import preview_payload

_TESTS = Path(__file__).resolve().parent

# (module file, function name, label)
ACQUIS: list[tuple[str, str, str]] = [
    (
        "test_contre_audit_lot2_rail_sse.py",
        "test_sciences_personnel_thread_stays_in_project",
        "fils-proprietaire-2-docs",
    ),
    (
        "test_contre_audit_lot2_rail_sse.py",
        "test_app_js_force_new_keeps_active_project",
        "selection-projet",
    ),
    (
        "test_contre_audit_lot2_rail_sse.py",
        "test_finish_reasons_map_to_exact_terminals",
        "statuts-terminaux",
    ),
    (
        "test_contre_audit_lot2_rail_sse.py",
        "test_premature_eof_is_cancelled_not_complete",
        "eof-terminal",
    ),
    (
        "test_contre_audit_lot2_rail_sse.py",
        "test_sse_replay_single_inference_two_subscribers",
        "boucle-2-lectures-sse",
    ),
    (
        "test_contre_audit_lot4_memoire.py",
        "test_memory_policy_three_modes_two_projects",
        "rappel-project-inherit-off",
    ),
    (
        "test_realign_sources_durables.py",
        "test_public_source_id_admits_same_passage_chat_and_turns",
        "docs-passages-admission",
    ),
    (
        "test_realign_sources_durables.py",
        "test_pg_two_compositions_shared_volume_survive_restart",
        "docs-passages-apres-recreate-pg",
    ),
    (
        "test_ollama_code_canvas.py",
        "test_artifact_diff_edit_restore",
        "canvas-diff-restore",
    ),
    (
        "test_etape4_memory_attachments_canvas.py",
        "test_canvas_edit_next_turn_injects_chosen_version_and_diff",
        "canvas-versions-diff-inject",
    ),
    (
        "test_lot4_effort_tools.py",
        "test_two_same_tool_calls_get_distinct_observations_openai",
        "outils-dependants-openai",
    ),
    (
        "test_lot4_effort_tools.py",
        "test_two_same_tool_calls_anthropic_and_gemini",
        "outils-dependants-multi",
    ),
    (
        "test_lot2_connections.py",
        "test_two_openai_compat_a_ne_atteint_pas_b",
        "identite-connexions-a-ne-b",
    ),
    (
        "test_lot2_connections.py",
        "test_connections_survive_restart_via_store",
        "identite-connexions-restart",
    ),
    (
        "test_realign_lot_budget.py",
        "test_explicit_32768_capped_to_model_512",
        "plafond-sortie",
    ),
    (
        "test_lot1_quality_ceiling_memory.py",
        "test_completion_outcomes_map_to_distinct_states",
        "statuts-outcome-map",
    ),
    (
        "test_lot1_quality_ceiling_memory.py",
        "test_chat_path_auto_ceiling_and_manifest",
        "plafond-auto-chat",
    ),
    (
        "test_realign_lot_prompts.py",
        "test_adapter_matrix_local_endpoints_capture_bodies",
        "capture-adapter-http",
    ),
    # --- §12 sentinelles mandat ---
    (
        "test_post_129fac8_outils.py",
        "test_sentinel_orphan_tool_missing_call_id",
        "tool-orphelin",
    ),
    (
        "test_post_129fac8_outils.py",
        "test_illegal_wire_name_dropped_from_pack_and_sentinel",
        "wire-illegal",
    ),
    (
        "test_post_129fac8_outils.py",
        "test_dialects_openai_anthropic_gemini_correlate_by_call_id",
        "mauvaise-correlation",
    ),
    (
        "test_post_129fac8_outils.py",
        "test_sentinel_placeholder_differs_from_result",
        "placeholder-neq-resultat",
    ),
    (
        "test_realign_lot_memoire.py",
        "test_alias_oubli_bloque_reintroduction",
        "oubli-reintroduit",
    ),
    (
        "test_contre_audit_lot4_memoire.py",
        "test_memory_policy_three_modes_two_projects",
        "memoire-mal-ciblee",
    ),
    (
        "test_realign_lot_corpus.py",
        "test_witness_48_of_60_never_fake_100",
        "couverture-fausse",
    ),
    (
        "test_realign_lot_corpus.py",
        "test_citations_claim_to_revision_not_auto_consulted",
        "preuve-non-consultee",
    ),
    (
        "test_realign_lot_budget.py",
        "test_explicit_32768_capped_to_model_512",
        "sortie-trop-longue",
    ),
    (
        "test_post_129fac8_outils.py",
        "test_sentinel_duplicate_tool_call_id",
        "effet-duplique",
    ),
    (
        "test_chat_reliability.py",
        "test_unknown_provider_does_not_orphan_user_message",
        "selection-vide-orphan",
    ),
    (
        "test_post_129fac8_canvas_exec.py",
        "test_cancel_run_single_assistant_message",
        "partiel-neq-complet-cancel",
    ),
    (
        "test_lot4_code_executable_assets.py",
        "test_csv_calc_archive_download_receipt_restart",
        "artefact-avec-fichier",
    ),
    (
        "test_post_129fac8_partie_iv_pg.py",
        "test_bootstrap_profile_persists_under_postgres",
        "bootstrap-pg-durable",
    ),
]


def _load(filename: str):
    path = _TESTS / filename
    assert path.is_file(), f"acquis manquant: {filename}"
    mod_name = f"_dm_sentinel_{path.stem}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize(
    "filename,fn_name,label",
    ACQUIS,
    ids=[row[2] for row in ACQUIS],
)
def test_acquis_target_exists(filename: str, fn_name: str, label: str):
    """Garde-fou : la recette d'acquis doit rester importable."""
    mod = _load(filename)
    fn = getattr(mod, fn_name, None)
    assert callable(fn), f"{label}: {filename}::{fn_name} absent"


_DIRECT = [
    row
    for row in ACQUIS
    # Skip PG-only / fixture-heavy / parametrized — covered by existence + native suite.
    if row[2]
    not in {
        "docs-passages-admission",
        "docs-passages-apres-recreate-pg",
        "statuts-terminaux",
        "identite-connexions-a-ne-b",
        "boucle-2-lectures-sse",
        "couverture-fausse",  # tmp_path
        "artefact-avec-fichier",  # tmp_path
        "bootstrap-pg-durable",  # DATABASE_URL
        "rappel-project-inherit-off",  # déjà rejoué via suite native / fixtures
        "memoire-mal-ciblee",  # alias du précédent
    }
]


@pytest.mark.parametrize(
    "filename,fn_name,label",
    _DIRECT,
    ids=[row[2] for row in _DIRECT],
)
def test_acquis_recipe_still_passes(filename: str, fn_name: str, label: str):
    """Rejoue les recettes sans fixture (délégation directe)."""
    mod = _load(filename)
    fn = getattr(mod, fn_name)
    params = list(inspect.signature(fn).parameters)
    assert params == [], f"{label}: attendu sans fixture, obtenu {params}"
    fn()


def test_canvas_html_preview_kind_sandbox():
    """Acquis Canvas HTML : preview sandbox sans réécrire le gestionnaire."""
    html = preview_payload(
        content="<html><body>hi</body></html>",
        language="html",
        title="index.html",
    )
    assert html["preview_kind"] == "html"
    assert html["sandbox"] is True
    text = preview_payload(content="x = 1\n", language="python", title="a.py")
    assert text["preview_kind"] == "text"
    assert text["sandbox"] is False
