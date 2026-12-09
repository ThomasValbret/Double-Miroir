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
            data = {"profile": {"id": "owner"}}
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
        assert not errors, errors
        browser.close()
