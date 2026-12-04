"""Lot 19: owner-controlled reversible lifecycle and durable isolation."""
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from double_miroir.adapters.http import create_app
from double_miroir.app.conversation.service import ConversationService
from double_miroir.app.memory.service import MemoryService
from double_miroir.domain.entities import MemoryKind, MemoryStatus, PreferenceOrigin, MessageRole
from double_miroir.domain.errors import DomainError, VersionConflictError


def write(mem, owner, **kwargs):
    return mem.write(actor=owner, profile_id=owner, kind=MemoryKind.SEMANTIC,
        content="Lifecycle marker cobalt", subject_key="explicit:profile:fixture:color", **kwargs)


def test_archive_restore_and_move_in_memory():
    mem, owner, project = MemoryService(), uuid4(), uuid4()
    item = write(mem, owner, preference_origin=PreferenceOrigin.EXPLICIT).item
    archived = mem.lifecycle(item.id, actor=owner, version=item.version, action="archive")
    assert archived.status is MemoryStatus.ARCHIVED
    assert mem.search(actor=owner, profile_id=owner) == []
    assert mem.search(actor=owner, profile_id=owner, query="cobalt") == []
    assert not mem.historical_recall_allowed(owner)
    assert write(mem, owner, preference_origin=PreferenceOrigin.INFERRED).blocked
    assert mem.manage(actor=owner, status="archived")[0].id == item.id
    with pytest.raises(VersionConflictError):
        mem.lifecycle(item.id, actor=owner, version=item.version, action="restore")
    restored = mem.lifecycle(item.id, actor=owner, version=archived.version, action="restore")
    assert restored.status is MemoryStatus.ACTIVE
    moved = mem.lifecycle(item.id, actor=owner, version=restored.version, action="move",
                          scope="project", project_id=project)
    assert moved.id == item.id and moved.content == item.content
    assert [e["action"] for e in moved.provenance["lifecycle"]] == ["archive","restore","move"]
    assert mem.search(actor=owner, profile_id=owner) == []
    assert mem.search(actor=owner, profile_id=owner, project_id=project)[0].id == item.id
    assert write(mem, owner, preference_origin=PreferenceOrigin.INFERRED).blocked
    assert mem.manage(actor=owner, project_id=project)[0].id == item.id
    mem.forget(item.id, actor=owner)
    with pytest.raises(DomainError):
        mem.lifecycle(item.id, actor=owner, version=moved.version, action="restore")
    assert mem.manage(actor=owner, project_id=project) == []


def test_management_surface():
    c = TestClient(create_app(ConversationService()))
    page = c.get("/").text
    for marker in ('id="memory-project"', 'id="memory-status"', 'id="memory-thread"',
                   'id="memory-scope"', 'id="threads-archived"'):
        assert marker in page
    assert c.get("/memories?manage=1").status_code in (401,403)


def test_pg_lifecycle_restart_acl_and_source_exclusion(monkeypatch, tmp_path):
    from test_mission_supervisor import setup
    from helpers_ci import require_database_url
    from double_miroir.app.compose import compose_service
    app, owner, token, project, conv, account = setup(monkeypatch, tmp_path)
    other, other_token = account()
    foreign = app.create_project(owner_profile_id=other.id, name="foreign")
    auth = {"Authorization":"Bearer "+token}
    foreign_auth = {"Authorization":"Bearer "+other_token}
    client = TestClient(create_app(app))
    item = write(app.memory, owner.id, preference_origin=PreferenceOrigin.EXPLICIT).item
    path = f"/memories/{item.id}/lifecycle"
    def action(client, action, version, **kw):
        return client.post(path, headers=auth, json={"action":action,"version":version,**kw})
    assert client.post(path, headers=foreign_auth,
        json={"action":"archive","version":item.version}).status_code == 403
    assert action(client,"move",item.version,scope="project",project_id=str(foreign.id)).status_code == 403
    result = action(client,"archive",item.version)
    assert result.status_code == 200, result.text
    archived = result.json()["item"]
    assert archived["status"] == "archived"
    # Independent service sees the exclusion, not a process-local flag.
    app2 = compose_service(database_url=require_database_url())
    c2 = TestClient(create_app(app2))
    assert app2.memory.search(actor=owner.id,profile_id=owner.id,query="cobalt") == []
    assert not app2.memory.historical_recall_allowed(owner.id)
    assert write(app2.memory,owner.id,preference_origin=PreferenceOrigin.INFERRED).blocked
    rows = c2.get("/memories?manage=1&status=archived",headers=auth).json()["memories"]
    assert [m["id"] for m in rows] == [str(item.id)]
    assert action(c2,"restore",item.version).status_code == 409
    restored = action(c2,"restore",archived["version"])
    assert restored.status_code == 200, restored.text
    moved = action(c2,"move",restored.json()["item"]["version"],scope="project",project_id=str(project.id))
    assert moved.status_code == 200,moved.text
    m = moved.json()["item"]
    assert m["project_id"] == str(project.id) and m["id"] == str(item.id)
    assert app.memory.search(actor=owner.id,profile_id=owner.id) == []
    assert app.memory.search(actor=owner.id,profile_id=owner.id,project_id=project.id)[0].id == item.id
    assert write(app.memory,owner.id,preference_origin=PreferenceOrigin.INFERRED).blocked
    assert c2.get(f"/memories?manage=1&project_id={project.id}",headers=foreign_auth).status_code == 403
    # A user-authored memory can be narrowed to the owner's thread.
    moved2 = action(c2,"move",m["version"],scope="thread",conversation_id=str(conv.id))
    assert moved2.status_code == 200,moved2.text
    assert app.memory.search(actor=owner.id,profile_id=owner.id,project_id=project.id) == []
    assert app.memory.search(actor=owner.id,profile_id=owner.id,project_id=project.id,conversation_id=conv.id)[0].id == item.id
    # Conversation archive is reversible; no message deletion or model call.
    app.workspace.append_message(conversation_id=conv.id,actor=owner.id,role=MessageRole.USER,content="archive witness")
    thread_path=f"/conversations/{conv.id}/lifecycle"
    ar = c2.post(thread_path,headers=auth,json={"action":"archive","revision":conv.lifecycle_revision})
    assert ar.status_code == 200, ar.text
    assert ar.json()["archived"] is True
    assert str(conv.id) not in [c["id"] for c in client.get("/conversations",headers=auth).json()["conversations"]]
    assert str(conv.id) in [c["id"] for c in client.get("/conversations?archived=1",headers=auth).json()["conversations"]]
    assert app.workspace.list_messages(conv.id,actor=owner.id)[0].content == "archive witness"
    with pytest.raises(DomainError):
        app.send_message(actor=owner.id,conversation_id=conv.id,content="blocked",start_executor=False)
    assert c2.post(thread_path,headers=foreign_auth,json={"action":"restore","revision":ar.json()["lifecycle_revision"]}).status_code in (403,400)
    rr=c2.post(thread_path,headers=auth,json={"action":"restore","revision":ar.json()["lifecycle_revision"]})
    assert rr.status_code == 200,rr.text
    assert app.workspace.get_conversation(conv.id,actor=owner.id).archived is False
