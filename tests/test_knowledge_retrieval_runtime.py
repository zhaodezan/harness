import json

import httpx
from fastapi.testclient import TestClient

from backend.app.db import database_connection
from backend.app.main import create_app
from tests.model_test_utils import create_test_agent
from tests.test_kb_index_lifecycle import wait_for_index


class Secrets:
    def get(self, name):
        return 'key'

    def set(self, name, value):
        pass

    def delete(self, name):
        pass


def _sse(delta):
    return httpx.Response(200, text=f'data: {json.dumps({"choices": [{"delta": delta}]})}\n\ndata: [DONE]\n\n')


def test_knowledge_is_explicit_and_only_cited_metadata_is_persisted(tmp_path):
    requests = []
    async def provider(request):
        data = json.loads(await request.aread())
        requests.append(data)
        if any(item['role'] == 'tool' for item in data['messages']):
            assert 'fixture-private-passage' in json.dumps(data['messages'])
            return _sse({'content': 'See [1].'})
        tools = [t['function']['name'] for t in data.get('tools', []) if 'knowledge' in t['function']['name']]
        if tools:
            return _sse({'tool_calls': [{'index': 0, 'id': 'ref-call', 'function': {
                'name': tools[0], 'arguments': '{"query":"ERR-42"}'}}]})
        return _sse({'content': 'No lookup.'})

    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', http_transport=httpx.MockTransport(provider), secret_store=Secrets())
    with TestClient(app) as client:
        kb = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        client.post(f'/api/knowledge-bases/{kb}/documents', files={'files': ('kb.txt', b'ERR-42 fixture-private-passage')})
        wait_for_index(client)
        agent = create_test_agent(client, {'name': 'Knowledge', 'selected_knowledge_bases': [kb]}).json()
        session = client.post('/api/sessions', json={'agent_id': agent['id']}).json()['id']
        url = f'/api/sessions/{session}/messages'
        first = client.post(url, json={'content': 'ERR-42'})
        assert first.status_code == 200
        assert 'fixture-private-passage' not in json.dumps(requests[0])
        second = client.post(url, json={'content': 'ERR-42', 'knowledge_base_id': kb, 'knowledge_search_mode': 'lexical'})
        assert second.status_code == 200 and 'event: knowledge_sources' in second.text
        assert 'fixture-private-passage' not in second.text
        saved = client.get(url).json()[-1]
        assert saved['knowledge_sources'][0]['filename'] == 'kb.txt'
        assert 'fixture-private-passage' not in json.dumps(saved)
        source = saved['knowledge_sources'][0]['url']
        assert client.get(source).content == b'ERR-42 fixture-private-passage'
        client.patch(f'/api/agents/{agent["id"]}', json={'selected_knowledge_bases': []})
        assert client.get(source).status_code == 403
        assert client.post(url, json={'content': 'ERR-42', 'knowledge_base_id': kb}).status_code == 403
    with database_connection(app.state.database_path) as db:
        row = db.execute("SELECT summary FROM run_events WHERE event_type='knowledge_retrieval'").fetchone()
        assert row and 'fixture-private-passage' not in row['summary']


def test_debug_draft_does_not_grant_knowledge_access(tmp_path):
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', secret_store=Secrets())
    with TestClient(app) as client:
        kb = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        agent = create_test_agent(client, {'name': 'Debug'}).json()
        response = client.post(f'/api/agents/{agent["id"]}/debug', json={
            'config': {'model_config_id': agent['model_config_id'], 'selected_knowledge_bases': [kb]},
            'messages': [{'role': 'user', 'content': 'Test'}], 'knowledge_base_id': kb,
        })
        assert response.status_code == 403


def test_debug_search_budget_and_sources(tmp_path):
    queries = ['ERR-42', 'DOC-43', 'THIRD-44']
    requests = []
    async def provider(request):
        data = json.loads(await request.aread())
        requests.append(data)
        calls = [item for item in data['messages'] if item['role'] == 'tool']
        if len(calls) == 3:
            assert 'THIRD-44' not in calls[2]['content']
            assert json.loads(calls[2]['content'])['status'] == 'unavailable'
            return _sse({'content': 'See [1] and [2].'})
        tool = next(t['function']['name'] for t in data['tools'] if 'knowledge' in t['function']['name'])
        return _sse({'tool_calls': [{'index': 0, 'id': f'knowledge-{len(calls)}', 'function': {
            'name': tool, 'arguments': json.dumps({'query': queries[len(calls)]})}}]})
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', http_transport=httpx.MockTransport(provider), secret_store=Secrets())
    with TestClient(app) as client:
        kb = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        client.post(f'/api/knowledge-bases/{kb}/documents', files=[('files', ('one.txt', b'ERR-42 evidence one')), ('files', ('two.txt', b'DOC-43 evidence two')), ('files', ('three.txt', b'THIRD-44 evidence three'))])
        wait_for_index(client)
        agent = create_test_agent(client, {'name': 'Debug', 'selected_knowledge_bases': [kb]}).json()
        response = client.post(f'/api/agents/{agent["id"]}/debug', json={
            'config': {'model_config_id': agent['model_config_id'], 'selected_knowledge_bases': [kb]},
            'messages': [{'role': 'user', 'content': 'Test'}], 'knowledge_base_id': kb, 'knowledge_search_mode': 'lexical',
        })
        assert 'event: knowledge_sources' in response.text
        assert 'evidence one' not in response.text
        assert len(requests) == 4
        assert 'evidence two' in json.dumps(requests[-1]['messages'])
        assert 'evidence three' not in json.dumps(requests[-1]['messages'])


def test_filters_non_citations_and_unknown_numbers():
    from backend.app.runtime.knowledge_tool import cited_source_ids
    assert cited_source_ids('见 [2] 和 [99]，再次参考 [2]。', {1, 2}) == [2]
