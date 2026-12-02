from uuid import uuid4

from fastapi.testclient import TestClient

from backend.app.db import database_connection
from backend.app.main import create_app
from model_test_utils import create_test_agent


def seed_user_message(database_path, session_id, content):
    with database_connection(database_path) as connection:
        connection.execute(
            "INSERT INTO messages(id, session_id, role, content) VALUES (?, ?, 'user', ?)",
            (uuid4().hex, session_id, content),
        )


def test_session_search_finds_matching_message(tmp_path):
    database_path = tmp_path / "search.sqlite3"
    with TestClient(create_app(database_path)) as client:
        agent = create_test_agent(client, {"name": "Helper"}).json()
        session = client.post("/api/sessions", json={"agent_id": agent["id"]}).json()
        seed_user_message(database_path, session["id"], "收集关于海洋保护的资料")
        results = client.get("/api/sessions/search?q=海洋保护").json()

    assert len(results) == 1
    assert results[0]["session_id"] == session["id"]
    assert results[0]["matched_message"] == "收集关于海洋保护的资料"


def test_default_titles_use_first_user_message_in_sidebar_and_search(tmp_path):
    database_path = tmp_path / 'titles.sqlite3'
    with TestClient(create_app(database_path, data_dir=tmp_path / 'data')) as client:
        initial = client.post('/api/sessions', json={}).json()
        empty = client.post('/api/sessions', json={}).json()
        assert empty['created_at']
        seed_user_message(database_path, initial['id'], '\n\t  ')
        seed_user_message(database_path, initial['id'], '\n  整理海洋保护资料\n并列出来源  ')
        seed_user_message(database_path, initial['id'], '后来才出现的搜索词')
        visible = {item['id']: item for item in client.get('/api/sessions?workspace=true').json()}
        assert visible[initial['id']]['title'] == '新对话'
        assert visible[initial['id']]['display_title'] == '整理海洋保护资料 并列出来源'
        assert visible[empty['id']]['display_title'] is None
        hits = client.get('/api/sessions/search', params={'q': '搜索词', 'workspace': True}).json()
        assert hits[0]['display_title'] == visible[initial['id']]['display_title']
        assert client.patch(f'/api/sessions/{initial["id"]}', json={'title': '海洋项目'}).status_code == 200
        renamed = client.get('/api/sessions/search', params={'q': '搜索词'}).json()[0]
        assert renamed['title'] == '海洋项目'
        assert renamed['display_title'] is None


def test_default_agent_and_branch_titles_are_bounded_previews(tmp_path):
    database_path = tmp_path / 'agent-titles.sqlite3'
    with TestClient(create_app(database_path, data_dir=tmp_path / 'data')) as client:
        agent = create_test_agent(client, {'name': 'Helper'}).json()
        initial = client.post('/api/sessions', json={'agent_id': agent['id']}).json()
        seed_user_message(database_path, initial['id'], '原始问题' * 30)
        message = client.get(f'/api/sessions/{initial["id"]}/messages').json()[0]
        fork = client.post(f'/api/sessions/{initial["id"]}/branch', json={'message_id': message['id'], 'content': '调整问题'}).json()
        visible = {item['id']: item for item in client.get('/api/sessions', params={'agent_id': agent['id']}).json()}
        preview = visible[initial['id']]['display_title']
        assert preview.startswith('原始问题') and preview.endswith('…') and len(preview) <= 40
        assert visible[fork['id']]['display_title'] == '调整问题（分支）'


def test_branch_copies_history_without_replaying_tools(tmp_path):
    database_path = tmp_path / "branch.sqlite3"
    with TestClient(create_app(database_path)) as client:
        agent = create_test_agent(client, {"name": "Helper"}).json()
        session = client.post("/api/sessions", json={"agent_id": agent["id"]}).json()
        seed_user_message(database_path, session["id"], "原始问题")
        original_message = client.get(f"/api/sessions/{session['id']}/messages").json()[0]
        branch = client.post(
            f"/api/sessions/{session['id']}/branch",
            json={"message_id": original_message["id"], "content": "修改后的问题"},
        )
        assert branch.status_code == 201
        source = client.get(f"/api/sessions/{session['id']}/messages").json()
        fork = client.get(f"/api/sessions/{branch.json()['id']}/messages").json()

    assert [item["content"] for item in source] == ["原始问题"]
    assert [item["content"] for item in fork] == ["修改后的问题"]
