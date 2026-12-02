import json

import httpx
import pytest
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


def retrieval_traces(response):
    return [event for frame in response.text.split('\n\n') if frame.startswith('event: trace\n')
            if (event := json.loads(frame.split('\ndata: ', 1)[1]))['event_type'] == 'knowledge_retrieval']


def test_knowledge_is_explicit_and_only_cited_metadata_is_persisted(tmp_path):
    requests = []
    passage = 'ERR-42 fixture-private-passage ' + 'sample ' * 640 + chr(0x2028) + 'trace-tail'

    async def provider(request):
        data = json.loads(await request.aread())
        requests.append(data)
        if any(item['role'] == 'tool' for item in data['messages']):
            tool = json.loads(data['messages'][-1]['content'])
            assert tool['excerpts'][0]['passages'] == [passage]
            assert not {'tool_details', 'returned_passages', 'sources'} & tool.keys()
            return _sse({'content': 'See [1].'})
        tools = [t['function']['name'] for t in data.get('tools', []) if 'knowledge' in t['function']['name']]
        if tools:
            return _sse({'tool_calls': [{'index': 0, 'id': 'ref-call', 'function': {
                'name': tools[0], 'arguments': '{"query":"  ERR-42  "}'}}]})
        return _sse({'content': 'No lookup.'})

    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', http_transport=httpx.MockTransport(provider), secret_store=Secrets())
    with TestClient(app) as client:
        kb = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        assert client.patch(f'/api/knowledge-bases/{kb}' + '/settings', json={'confirm': True, 'chunk_tokens': 2048}).status_code == 200
        client.post(f'/api/knowledge-bases/{kb}/documents', files={'files': ('kb.txt', passage.encode())})
        wait_for_index(client)
        agent = create_test_agent(client, {'name': 'Knowledge', 'selected_knowledge_bases': [kb]}).json()
        session = client.post('/api/sessions', json={'agent_id': agent['id']}).json()['id']
        url = f'/api/sessions/{session}/messages'
        first = client.post(url, json={'content': 'Look up troubleshooting'})
        assert first.status_code == 200 and not retrieval_traces(first)
        assert 'fixture-private-passage' not in json.dumps(requests[0])
        second = client.post(url, json={'content': 'Find the relevant document', 'knowledge_base_id': kb, 'knowledge_search_mode': 'lexical'})
        assert second.status_code == 200 and 'event: knowledge_sources' in second.text
        assert chr(0x2028) not in second.text
        event, = retrieval_traces(second)
        details = event['tool_details']
        assert details['knowledge_output'] == json.loads(requests[-1]['messages'][-1]['content'])
        assert details['knowledge_output']['excerpts'][0]['passages'][0].endswith('trace-tail')
        assert details['tool_name'] == 'search_knowledge_base'
        assert json.loads(details['input']['text']) == {'query': 'ERR-42', 'knowledge_base_id': kb, 'requested_mode': 'lexical'}
        output = json.loads(details['output']['text'])
        assert output == {'status': 'completed', 'effective_mode': 'lexical', 'reason': None,
                          'returned_groups': 1, 'returned_passages': 1,
                          'sources': [{'cite': '[1]', 'file': 'kb.txt', 'locator': {'line': 1, 'line_end': 2}, 'passage_count': 1}]}
        assert 'ERR-42' not in event['summary']
        logs = client.get('/api/logs', params={'session_id': session}).json()
        history = next(row for row in logs if row['id'] == event['id'])
        assert 'tool_details' not in history and 'ERR-42' not in json.dumps(history)
        assert 'fixture-private-passage' not in json.dumps(logs) and 'trace-tail' not in json.dumps(logs)
        saved = client.get(url).json()[-1]
        assert saved['knowledge_sources'][0]['filename'] == 'kb.txt'
        assert 'fixture-private-passage' not in json.dumps(saved)
        source = saved['knowledge_sources'][0]['url']
        assert client.get(source).content == passage.encode()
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
        assert client.patch(f'/api/knowledge-bases/{kb}' + '/settings', json={'confirm': True}).status_code == 200
        agent = create_test_agent(client, {'name': 'Debug'}).json()
        response = client.post(f'/api/agents/{agent["id"]}/debug', json={
            'config': {'model_config_id': agent['model_config_id'], 'selected_knowledge_bases': [kb]},
            'messages': [{'role': 'user', 'content': 'Test'}], 'knowledge_base_id': kb,
        })
        assert response.status_code == 403


@pytest.mark.parametrize('second_query,expected_status', [('DOC-43', 'completed'), (f'NOTFOUND{chr(0x2028)}QUERY', 'empty')])
def test_debug_search_budget_and_sources(tmp_path, second_query, expected_status):
    queries = ['ERR-42', second_query, 'THIRD-44']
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
        assert client.patch(f'/api/knowledge-bases/{kb}' + '/settings', json={'confirm': True}).status_code == 200
        client.post(f'/api/knowledge-bases/{kb}/documents', files=[('files', ('one.txt', b'ERR-42 evidence one')), ('files', ('two.txt', b'DOC-43 evidence two')), ('files', ('three.txt', b'THIRD-44 evidence three'))])
        wait_for_index(client)
        agent = create_test_agent(client, {'name': 'Debug', 'selected_knowledge_bases': [kb]}).json()
        response = client.post(f'/api/agents/{agent["id"]}/debug', json={
            'config': {'model_config_id': agent['model_config_id'], 'selected_knowledge_bases': [kb]},
            'messages': [{'role': 'user', 'content': 'Test'}], 'knowledge_base_id': kb, 'knowledge_search_mode': 'lexical',
        })
        assert 'event: knowledge_sources' in response.text
        events = retrieval_traces(response)
        assert [event['status'] for event in events] == ['completed', expected_status, 'unavailable']
        assert all(event['tool_name'] == 'search_knowledge_base' for event in events)
        assert [json.loads(event['tool_details']['input']['text'])['query'] for event in events] == queries
        assert chr(0x2028) not in response.text
        outputs = [json.loads(event['tool_details']['output']['text']) for event in events]
        assert outputs[1]['returned_groups'] == (1 if expected_status == 'completed' else 0)
        assert outputs[2]['returned_passages'] == 0 and '次数已用完' in outputs[2]['reason']
        assert len(requests) == 4
        actual_tool_outputs = [json.loads(item['content']) for item in requests[-1]['messages'] if item['role'] == 'tool']
        assert [event['tool_details']['knowledge_output'] for event in events] == actual_tool_outputs
        assert actual_tool_outputs[0]['excerpts'][0]['passages'] == ['ERR-42 evidence one']
        assert ('evidence two' in json.dumps(requests[-1]['messages'])) == (expected_status == 'completed')
        assert 'evidence three' not in json.dumps(requests[-1]['messages'])


def test_retrieval_trace_keeps_the_full_output_separate_from_the_preview():
    from backend.app.runtime.knowledge_tool import KnowledgeTurn

    turn = KnowledgeTurn(None, None, 'library', 'hybrid', 8000)
    result = {'status': 'degraded', 'effective_mode': 'lexical', 'reason': '向量索引尚未就绪',
              'excerpts': [{'cite': '[4]', 'file': 'example.pdf', 'locator': {'page': 3, 'heading': 'private heading'},
                            'passages': ['', 'private body', 'private neighbor']}]}
    detail = turn.trace_details({'query': 'needle'}, result)
    output = json.loads(detail['output']['text'])
    assert output == {'status': 'degraded', 'effective_mode': 'lexical', 'reason': '向量索引尚未就绪',
                      'returned_groups': 1, 'returned_passages': 2,
                      'sources': [{'cite': '[4]', 'file': 'example.pdf', 'locator': {'page': 3}, 'passage_count': 2}]}
    assert detail['knowledge_output'] == result
    assert 'private' not in detail['output']['text']
    invalid = turn.trace_details({'query': 'private rejected input', 'unrecognized': 'private field'},
                                 {'status': 'unavailable', 'reason': '参数无效'})
    assert json.loads(invalid['input']['text'])['query'] is None
    assert 'private' not in str(invalid)


def test_filters_non_citations_and_unknown_numbers():
    from backend.app.runtime.knowledge_tool import cited_source_ids
    assert cited_source_ids('见 [2] 和 [99]，再次参考 [2]。', {1, 2}) == [2]
