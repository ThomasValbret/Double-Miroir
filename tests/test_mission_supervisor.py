"""Lot 15: authenticated inspection, browser supervisor and actual artifact."""
from __future__ import annotations

import os
import shutil
import socket
import threading
import time
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http import create_app
from double_miroir.app.run.missions import MissionService, MissionSpec, Objective


def test_embedded_mission_surface():
    from double_miroir.app.conversation import ConversationService
    client = TestClient(create_app(ConversationService()))
    page = client.get("/")
    assert page.status_code == 200
    assert 'id="btn-mission-from-chat"' in page.text
    assert 'data-panel="missions"' in page.text
    assert 'src="/assets/missions.js"' in page.text
    script = client.get("/assets/missions.js")
    assert script.status_code == 200 and "window.DMMissions" in script.text
    assert client.get("/missions").status_code == 401


def setup(monkeypatch, tmp_path):
    from helpers_ci import require_database_url
    from double_miroir.app.compose import compose_service
    dsn = require_database_url()
    monkeypatch.setenv("DM_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("DM_ALLOW_PLAIN_PASSWORD", "1")
    app = compose_service(database_url=dsn)
    def account():
        acc, profile, token = app.auth.register(email=f"supervisor-{uuid4()}@localhost",
            display_name="Supervisor", password="fixture-password123")
        app.workspace.ensure_account_profile(acc, profile)
        return profile, token
    owner, token = account()
    project = app.create_project(owner_profile_id=owner.id, name="UI fixture")
    conv = app.create_conversation(profile_id=owner.id, project_id=project.id)
    return app, owner, token, project, conv, account


def test_postgres_inspection_is_read_only_and_mission_scoped(monkeypatch, tmp_path):
    app, owner, token, project, conv, account = setup(monkeypatch, tmp_path)
    svc = MissionService(app)
    spec = MissionSpec(conversation_id=conv.id, goal="inspect", provider="mock-alpha",
        max_cost_usd=1, objectives=[Objective(task="task", criterion="criterion", worker_mode="text")])
    m = svc.create(owner.id, spec)
    m = svc.tick(owner.id, m.id, launch=False)
    another = svc.create(owner.id, spec)
    rid = m.active_run_id
    def forbidden(*args, **kwargs):
        pytest.fail("A GET must never start an executor")
    monkeypatch.setattr(app, "ensure_executor", forbidden)
    client = TestClient(create_app(app))
    auth = {"Authorization": f"Bearer {token}"}
    path = f"/missions/{m.id}/runs/{rid}"
    data = client.get(path, headers=auth)
    assert data.status_code == 200, data.text
    assert data.json()["run_id"] == str(rid) and data.json()["candidate"] is None
    assert svc.get(owner.id, m.id) == m
    summary = client.get(path + "?summary=1", headers=auth).json()
    assert summary["run_id"] == str(rid) and "events" not in summary and "candidate" not in summary
    assert client.get(f"/missions/{another.id}/runs/{rid}", headers=auth).status_code == 404
    assert client.get(path).status_code == 401
    _, other_token = account()
    assert client.get(path, headers={"Authorization": f"Bearer {other_token}"}).status_code in {403,404}
    assert client.get(f"/missions/{m.id}/results", headers=auth).json()["missing_indices"] == [0]


def test_browser_chat_to_document_mission(monkeypatch, tmp_path):
    if os.environ.get("DM_REQUIRE_MISSION_BROWSER") != "1":
        pytest.skip("dedicated Chromium/PostgreSQL job")
    import uvicorn
    from playwright.sync_api import sync_playwright, expect
    from double_miroir.adapters.providers.mock_beta import MockBetaProvider
    from test_mission_production import calls, stream_text
    app, owner, token, project, conv, _ = setup(monkeypatch, tmp_path)
    svc = MissionService(app)
    generated = []
    def worker(self, messages, **kwargs):
        generated.append(messages)
        if len(generated) == 1:
            yield from calls(("workspace.write", {"path":"out/report.md","content":"# Report\nVerified document"}))
        else:
            yield from stream_text("Prepared the file")
    monkeypatch.setattr(MockBetaProvider, "stream", worker)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(app), log_level="error", lifespan="off"))
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(.05)
        assert server.started
        with sync_playwright() as pw:
            chrome = next((p for name in ("google-chrome","google-chrome-stable","chromium","chromium-browser")
                           if (p := shutil.which(name))), None)
            browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
            context = browser.new_context(accept_downloads=True)
            context.add_init_script(f"""localStorage.setItem("dm_token",{token!r});
                localStorage.setItem("dm_project_id",{str(project.id)!r});
                localStorage.setItem("dm_conversation_id",{str(conv.id)!r});""")
            # No third party network is needed for an already authenticated session.
            context.route("https://**/*", lambda route: route.abort())
            page = context.new_page()
            page.on("dialog", lambda d: d.accept())
            requests = []
            page.on("request", lambda req: requests.append((req.method,req.url)))
            page.goto(f"http://127.0.0.1:{port}/")
            page.wait_for_function("document.querySelector('#chat-provider').options.length > 0")
            page.locator("#chat-input").fill("Produce a short report")
            page.locator("#btn-mission-from-chat").click()
            expect(page.locator("#mission-goal")).to_have_value("Produce a short report")
            page.locator("#mission-model").select_option(value=page.locator("#mission-model option[data-provider='mock-beta']").first.get_attribute("value"))
            page.locator("#mission-budget").fill("1")
            objective = page.locator("#mission-objectives > .mission-objective").first
            objective.get_by_label("Critère de réception").fill("deliver report")
            objective.get_by_label("Type d'agent").select_option("document")
            objective.get_by_label("Chemin de sortie").fill("out/report.md")
            objective.get_by_label("Fragments exigés (un par ligne)").fill("# Report")
            page.get_by_role("button", name="Créer sans lancer").click()
            expect(page.locator("#mission-detail")).to_contain_text("Prêt")
            assert not generated
            mission = svc.list(owner.id)[0]
            assert mission.spec.conversation_id == conv.id
            assert not mission.run_ids
            page.wait_for_timeout(2800)
            assert not generated and not svc.get(owner.id, mission.id).run_ids
            page.locator("#mission-detail").get_by_role("button", name="Exécuter", exact=True).click()
            expect(page.locator("#mission-detail")).to_contain_text("À réceptionner", timeout=25000)
            expect(page.locator(".mission-node")).to_have_attribute("data-status","review")
            page.locator(".mission-node").get_by_role("button",name="Inspecter le run").click()
            expect(page.locator("#mission-inspector-content")).to_contain_text("workspace.write")
            expect(page.locator("#mission-inspector-content")).to_contain_text("Prepared the file")
            page.locator(".mission-node textarea").fill("Verified the declared report.")
            page.locator(".mission-node").get_by_role("button",name="Accepter",exact=True).click()
            expect(page.locator(".mission-node")).to_have_attribute("data-status","accepted",timeout=10000)
            page.get_by_text("Contrat de production : pass", exact=True).click()
            page.get_by_role("button", name="Voir v1", exact=True).click()
            expect(page.locator("#mission-inspector-title")).to_contain_text("Artefact accepté")
            expect(page.locator("#mission-inspector-content")).to_have_text("# Report\nVerified document")
            with page.expect_download() as downloaded:
                page.locator("#mission-download").click()
            assert downloaded.value.suggested_filename == "report.md"
            assert downloaded.value.path().read_bytes() == b"# Report\nVerified document"
            final = svc.get(owner.id, mission.id)
            assert final.status == "complete" and len(final.acquired) == 1
            assert len(generated) == 2
            # Polling and inspection must not send advance or SSE requests.
            posts = [url.rsplit("/",1)[-1] for method,url in requests if method=="POST" and "/missions" in url]
            assert posts == ["missions","drive","accept"]
            assert not any("/events" in url for method,url in requests)
            page.locator("#mission-chat").click()
            expect(page.locator("#chat-input")).to_have_value("Produce a short report")
            expect(page.locator("#chat-log")).to_contain_text("Prepared the file")
            browser.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


def test_postgres_operator_rejection_blocks_only_its_branch(monkeypatch, tmp_path):
    app, owner, token, project, conv, _ = setup(monkeypatch, tmp_path)
    svc = MissionService(app)
    plan = [Objective(task="first", criterion="criterion", worker_mode="text"),
            Objective(task="independent", criterion="criterion", worker_mode="text"),
            Objective(task="dependent", criterion="criterion", worker_mode="text", depends_on=[0])]
    spec = MissionSpec(conversation_id=conv.id, goal="reject", provider="mock-alpha",
        max_cost_usd=1, objectives=plan, dag_parallelism=2)
    m = svc.create(owner.id, spec)
    m = svc.drive(owner.id, m.id, max_runs=2)
    assert [s.status for s in m.dag_slots] == ["review","review","ready"]
    client = TestClient(create_app(app))
    auth = {"Authorization": f"Bearer {token}"}
    path = f"/missions/{m.id}/reject"
    assert client.post(path, headers=auth, json={"revision":m.revision-1,"note":"reject","objective_index":0}).status_code == 409
    res = client.post(path, headers=auth, json={"revision":m.revision,"note":"Insufficient","objective_index":0})
    assert res.status_code == 200, res.text
    rejected = svc.get(owner.id, m.id)
    assert rejected.dag_slots[0].status == "blocked" and rejected.dag_slots[1].status == "review"
    assert rejected.dag_slots[0].detail == "operator_rejected: Insufficient"
    accepted = svc.accept(owner.id, m.id, rejected.revision, "checked", objective_index=1)
    assert accepted.status == "blocked" and len(accepted.acquired) == 1
    assert svc.tick(owner.id, m.id) == accepted
    assert len(accepted.run_ids) == 2
