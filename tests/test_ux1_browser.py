"""Browser regression on the real shipped SPA, with an explicit fixture API.

Run: DM_BROWSER_TESTS=1 pytest -q tests/test_ux1_browser.py
Requires Playwright Chromium. No provider traffic or real account data.
"""
import json
import os
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import pytest

pytestmark = pytest.mark.skipif(os.getenv("DM_BROWSER_TESTS") != "1",
                                reason="opt-in browser qualification")
STATIC = Path(__file__).resolve().parents[1] / "src/double_miroir/adapters/http/static"


def test_navigation_archive_project_and_draft():
    pw = pytest.importorskip("playwright.sync_api")
    rows = [{"id": f"thread-{i}", "title": f"Conversation {i}", "project_id": "project-a" if i % 2 else None,
             "archived": i == 11, "temporary": False, "lifecycle_revision": 0,
             "created_at": f"2026-01-{i+1:02d}", "last_message_at": f"2026-01-{i+1:02d}"}
            for i in range(12)]
    requests = []
    failures = set()
    owner = ["owner"]
    catalog = {"providers": [{"available": True, "provider": "mock-alpha", "model": "fixture"}]}
    def fixture(route):
        req = route.request
        url = urlparse(req.url)
        path = url.path
        if path == "/":
            return route.fulfill(path=STATIC / "index.html", content_type="text/html")
        if path.startswith("/assets/"):
            target = STATIC / path.rsplit("/", 1)[-1]
            return route.fulfill(path=target)
        requests.append((req.method, path))
        if path in failures:
            return route.fulfill(status=503,json={"error":"fixture unavailable"})
        data = {}
        if path == "/auth/me":
            data = {"profile": {"id": owner[0]}}
        elif path == "/auth/pubkey":
            data = {"public_key_pem": "fixture"}
        elif path == "/projects":
            data = {"projects": [{"id": "project-a", "name": "Projet A", "instructions": "Consigne", "memory_policy": "project"}]}
        elif path == "/conversations":
            if req.method == "POST":
                body = req.post_data_json
                row = {"id": "new-" + str(len(rows)), "title": body.get("title", ""),
                       "project_id": body.get("project_id"), "temporary": body.get("temporary", False),
                       "archived": False, "lifecycle_revision": 0, "created_at": "2026-12-06"}
                rows.append(row)
                data = row
            else:
                archived = parse_qs(url.query).get("archived") == ["1"]
                data = {"conversations": [row for row in rows if row["archived"] == archived]}
        elif path == "/conversations/search":
            q = parse_qs(url.query).get("q", [""])[0].lower()
            data = {"hits": [{"conversation_id": row["id"]} for row in rows if q in row["title"].lower()]}
        elif path.endswith("/lifecycle"):
            row = next(r for r in rows if r["id"] == path.split("/")[2])
            row["archived"] = req.post_data_json["action"] == "archive"
            row["lifecycle_revision"] += 1
            data = row
        elif path.endswith("/messages"):
            data = {"messages": []}
        elif path.endswith("/multi-chat"):
            data = {"config": None, "revision": 0}
        elif path == "/providers":
            data = catalog
        elif path == "/connections/aggregator/discover-models":
            data = {"models":["author/cheap","author/other"],"revision":1,
                    "model_details":{"author/cheap":{"prompt_usd_per_million":0.12,"completion_usd_per_million":0.45}}}
        elif path == "/connections/aggregator/discover-routes":
            assert req.post_data_json=={"model":"author/cheap"}
            data={"revision":1,"providers":["host-a","host-b"],"routes":[
                {"provider_id":"host-a","prompt_usd_per_million":0.12,"completion_usd_per_million":0.45},
                {"provider_id":"host-b","prompt_usd_per_million":0.2,"completion_usd_per_million":0.8}]}
        elif path == "/connections/aggregator" and req.method == "PATCH":
            body=req.post_data_json
            assert body["expected_revision"]==1
            assert "author/cheap@host-a~0.125~0.5" in body["models"]
            c=catalog["connections"][0]
            c["models"]=body["models"]
            c["revision"]=2
            catalog["connection_models"]=[{"connection_id":c["id"],"model":m,"available":True} for m in c["models"]]+[
                {"connection_id":"cloud","model":"gemma4:31b","available":True}]
            data={"connection":c}
        elif path.endswith("/usage"):
            data = {"usage": {}}
        elif path.endswith("/preferences"):
            data = {"revision": 0, "defaults": {}}
        route.fulfill(json=data)

    with pw.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.route("http://dm.test/**", fixture)
        page.add_init_script("if(window===window.top){localStorage.setItem('dm_token','fixture');if(!localStorage.getItem('dm_conversation_id'))localStorage.setItem('dm_conversation_id','thread-0');}")
        page.goto("http://dm.test/")
        pw.expect(page.locator("#threads-list li")).to_have_count(11)
        pw.expect(page.locator("#current-chat-title")).to_have_text("Conversation 0")
        assert ("POST", "/conversations") not in requests
        page.locator("#chat-input").fill("Brouillon initial")
        page.locator("#threads-list li button").filter(has_text="Conversation 2").click()
        pw.expect(page.locator("#current-chat-title")).to_have_text("Conversation 2")
        pw.expect(page.locator("#threads-list li.current-thread button").first).to_have_text("Conversation 2")
        page.locator("#threads-list li button").filter(has_text="Conversation 0").click()
        pw.expect(page.locator("#chat-input")).to_have_value("Brouillon initial")
        pw.expect(page.locator("#threads-list li.current-thread button").first).to_have_text("Conversation 0")
        page.reload()
        pw.expect(page.locator("#threads-list li")).to_have_count(11)
        pw.expect(page.locator("#chat-input")).to_have_value("Brouillon initial")
        page.locator("#btn-toggle-threads").click()
        pw.expect(page.locator("#threads-rail")).to_be_hidden()
        page.locator("#btn-toggle-threads").click()
        page.locator("#threads-archived").check()
        pw.expect(page.locator("#threads-list li")).to_have_count(1)
        page.get_by_role("button", name="Restaurer", exact=True).click()
        pw.expect(page.locator("#threads-list li")).to_have_count(12)
        page.locator("#btn-toggle-projects").click()
        pw.expect(page.locator('[data-panel="projects"]')).to_be_visible()
        page.locator("#project-select").select_option("project-a")
        pw.expect(page.locator("#project-instructions")).to_have_value("Consigne")
        page.locator("#project-open-chat").click()
        pw.expect(page.locator("#threads-list li")).to_have_count(6)
        pw.expect(page.locator("#current-chat-title")).to_have_text("Conversation 0")
        assert ("POST", "/conversations") not in requests
        page.evaluate("DMNavigation.show('chat-advanced');DMNavigation.show('citation-panel')")
        pw.expect(page.locator("#chat-advanced")).to_be_hidden()
        pw.expect(page.locator("#citation-panel")).to_be_visible()
        page.set_viewport_size({"width": 390, "height": 800})
        page.locator("#citation-close").click()
        page.locator("#btn-toggle-threads").click()
        pw.expect(page.locator("#threads-rail")).to_be_visible()
        page.keyboard.press("Escape")
        pw.expect(page.locator("#threads-rail")).to_be_hidden()
        # Remove the persisted selection without substituting a different model.
        catalog["providers"] = [{"available": True, "provider": "mock-beta", "model": "replacement"}]
        page.set_viewport_size({"width": 1280, "height": 900})
        page.reload()
        pw.expect(page.locator("#chat-model-warning")).to_be_visible()
        pw.expect(page.locator("#chat-provider")).to_have_value("")
        before = list(requests)
        page.locator("#chat-input").fill("Ne pas transférer ce brouillon")
        page.locator("#btn-send-chat").click()
        pw.expect(page.locator("#chat-error")).to_contain_text("Choisir explicitement")
        pw.expect(page.locator("#chat-input")).to_have_value("Ne pas transférer ce brouillon")
        assert not any(method=="POST" and path.endswith("/messages") for method,path in requests[len(before):])
        page.locator("#chat-provider").select_option("mock-beta::replacement")
        pw.expect(page.locator("#chat-model-warning")).to_be_hidden()
        pw.expect(page.locator("#chat-model")).to_have_value("replacement")
        page.locator("#chat-input").fill("Sujet")
        page.get_by_role("button",name="Recherche web",exact=True).click()
        pw.expect(page.locator("#chat-input")).to_have_value("Recherche sur le web : Sujet")
        page.get_by_role("button",name="Recherche approfondie",exact=True).click()
        pw.expect(page.locator("#chat-input")).to_have_value("Fais une recherche approfondie sur : Sujet")
        page.get_by_role("button",name="Recherche approfondie",exact=True).click()
        pw.expect(page.locator("#chat-input")).to_have_value("Sujet")
        # A failed optional panel must not revoke a valid session or a draft.
        page.locator("#chat-input").fill("Brouillon à préserver")
        failures.update({"/attachments","/providers"})
        page.reload()
        pw.expect(page.locator("#workspace-health")).to_be_visible()
        pw.expect(page.locator("#workspace-health-text")).to_contain_text("bibliothèque")
        pw.expect(page.locator("#view-app")).to_be_visible()
        pw.expect(page.locator("#view-login")).to_be_hidden()
        pw.expect(page.locator("#chat-input")).to_have_value("Brouillon à préserver")
        pw.expect(page.locator("#chat-provider")).to_have_value("")
        assert page.evaluate("localStorage.getItem('dm_token')")=="fixture"
        before=list(requests)
        page.locator("#btn-send-chat").click()
        pw.expect(page.locator("#chat-error")).to_contain_text("Choisir explicitement")
        assert not any(method=="POST" and path.endswith("/messages") for method,path in requests[len(before):])
        failures.clear()
        pw.expect(page.locator("#workspace-retry")).to_be_enabled()
        page.locator("#workspace-retry").click()
        pw.expect(page.locator("#workspace-health")).to_be_hidden()
        pw.expect(page.locator("#chat-provider")).to_have_value("mock-beta::replacement")
        pw.expect(page.locator("#chat-input")).to_have_value("Brouillon à préserver")
        assert ("POST", "/conversations") not in requests
        # UX-4 -> UX-5: exercise the shipped route-price controls, not just
        # their DOM markers, and retain the exact stored identity on reload.
        catalog.update(connection_kinds=["allmodels","ollama","ollama-cloud"],
            connections=[
                {"id":"aggregator","kind":"allmodels","label":"Agrégateur","enabled":True,"configured":True,
                 "authenticated":True,"revision":1,"models":["author/cheap"]},
                {"id":"cloud","kind":"ollama-cloud","label":"Cloud","enabled":True,"configured":True,
                 "authenticated":True,"revision":1,"models":["gemma4:31b"]}],
            connection_models=[
                {"connection_id":"aggregator","model":"author/cheap","available":True},
                {"connection_id":"cloud","model":"gemma4:31b","available":True}])
        page.locator("#btn-settings").click()
        pw.expect(page.locator("#connection-form select[name=kind] option[value=ollama-cloud]")).to_have_text("Ollama Cloud (API distante)")
        page.locator('[data-discover-conn="aggregator"]').click()
        models=page.get_by_role("listbox",name="Modèles découverts")
        pw.expect(models.locator("option")).to_have_count(2)
        pw.expect(models.locator('option[value="author/cheap"]')).to_contain_text("0.12 / 0.45")
        page.get_by_role("button",name="Sélectionner tous les modèles").click()
        assert models.evaluate("el=>el.selectedOptions.length")==2
        models.select_option("author/cheap")
        page.get_by_role("button",name="Choisir le fournisseur du modèle").click()
        page.get_by_label("Fournisseur AllModels",exact=True).select_option("host-a")
        pw.expect(page.get_by_label("Prix maximal entrée ($/M)")).to_have_value("0.12")
        page.get_by_label("Prix maximal entrée ($/M)").fill("0.125")
        page.get_by_label("Prix maximal sortie ($/M)").fill("0.5")
        page.get_by_role("button",name="Ajouter cette route").click()
        pw.expect(page.locator("#connections-list")).to_contain_text("author/cheap@host-a~0.125~0.5")
        page.locator('nav [data-tab="overview"]').click()
        identity="conn:aggregator::author/cheap@host-a~0.125~0.5"
        page.locator("#chat-provider").select_option(identity)
        pw.expect(page.locator("#chat-model")).to_have_value("author/cheap@host-a~0.125~0.5")
        page.reload()
        pw.expect(page.locator("#chat-provider")).to_have_value(identity)
        page.locator("#chat-provider").select_option("conn:cloud::gemma4:31b")
        pw.expect(page.locator("#chat-model")).to_have_value("gemma4:31b")
        assert ("POST","/providers/test") not in requests
        # A new owner cannot reuse the previous profile's selected transport,
        # project or draft, even if a stale browser pointer survived.
        page.locator("#chat-input").fill("Brouillon privé premier profil")
        page.evaluate("localStorage.setItem('dm_project_id','project-a')")
        owner[0]="second-owner"
        rows.clear()
        catalog.update(connections=[],connection_models=[],providers=[
            {"available":True,"provider":"mock-alpha","model":"fixture"}])
        page.reload()
        pw.expect(page.locator("#chat-provider")).to_have_value("mock-alpha::fixture")
        pw.expect(page.locator("#chat-input")).to_have_value("")
        assert page.evaluate("localStorage.getItem('dm_workspace_owner')")=="second-owner"
        assert rows and rows[0]["project_id"] is None
        # The startup guard must not strip an explicitly requested project.
        page.locator("#btn-toggle-projects").click()
        page.locator("#project-select").select_option("project-a")
        pw.expect(page.locator("#project-new-chat")).to_be_enabled()
        page.locator("#project-new-chat").click()
        pw.expect(page.locator("#composer-project-label")).to_have_text("Projet actif : Projet A")
        assert rows[-1]["project_id"]=="project-a"
        page.locator("#btn-new-chat").click()
        pw.expect(page.locator("#composer-project-label")).to_have_text("Projet actif : Projet A")
        pw.expect(page.locator("#btn-new-chat")).to_be_enabled()
        page.wait_for_function("localStorage.getItem('dm_conversation_id') === 'new-2'")
        assert len(rows)==3 and rows[-1]["project_id"]=="project-a"
        assert not errors, errors
        browser.close()
