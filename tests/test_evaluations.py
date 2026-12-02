import asyncio
import json
import time

import httpx
from fastapi.testclient import TestClient

from backend.app.db import database_connection, initialize_database
from backend.app.main import create_app
from backend.app.tools import ToolDefinition
from tests.model_test_utils import create_test_agent


class MemorySecrets:
    def __init__(self): self.values = {}
    def get(self, name): return self.values.get(name)
    def set(self, name, value): self.values[name] = value
    def delete(self, name): self.values.pop(name, None)


def sse(*events):
    return httpx.Response(200, text=''.join(f'data: {json.dumps(event)}\n\n' for event in events) + 'data: [DONE]\n\n')


def text_event(text):
    return {'choices': [{'delta': {'content': text}}]}


def wait_report(client, run_id):
    for _ in range(300):
        response = client.get(f'/api/evaluations/runs/{run_id}')
        assert response.status_code == 200, response.text
        report = response.json()
        if report['status'] not in {'queued', 'running'}:
            return report
        time.sleep(.02)
    raise AssertionError('Evaluation did not finish')


def test_evaluations_page_can_be_loaded_directly(tmp_path):
    app = create_app(tmp_path / 'app.db', data_dir=tmp_path / 'data', secret_store=MemorySecrets())
    with TestClient(app) as client:
        response = client.get('/evaluations')
        assert response.status_code == client.get('/chat').status_code
        assert 'text/html' in response.headers['content-type']


def test_agent_suite_runs_saved_mode_without_writing_chat_or_workspaces(tmp_path):
    calls = []

    def provider(request):
        data = json.loads(request.content)
        calls.append(data)
        if len(calls) == 1:
            return sse(text_event('1. Answer the question'), {'usage': {'prompt_tokens': 10, 'completion_tokens': 5}})
        return sse(text_event('expected answer'), {'usage': {'prompt_tokens': 20, 'completion_tokens': 2}})

    data_dir = tmp_path / 'data'
    app = create_app(tmp_path / 'app.db', data_dir=data_dir, http_transport=httpx.MockTransport(provider), secret_store=MemorySecrets())
    with TestClient(app) as client:
        agent = create_test_agent(client, {'name': 'Evaluator', 'mode': 'plan_execute', 'system_prompt': 'saved prompt'}).json()
        case = {'name': 'one', 'prompt': 'fixture question', 'checks': [{'kind': 'answer_contains', 'value': 'expected'}]}
        payload = {'agent_id': agent['id'], 'name': 'original', 'cases': [case]}
        suite = client.post('/api/evaluations/suites', json=payload)
        assert suite.status_code == 201, suite.text
        suite_id = suite.json()['id']
        run_data = {'kind': 'agent', 'suite_id': suite_id}
        assert client.post('/api/evaluations/runs', json=run_data).status_code == 422
        response = client.post('/api/evaluations/runs', json={**run_data, 'acknowledged': True})
        assert response.status_code == 202, response.text
        report = wait_report(client, response.json()['id'])
        assert report['status'] == 'completed', report
        assert report['results'][0]['status'] == 'passed'
        assert report['results'][0]['usage'] == {'input_tokens': 30, 'output_tokens': 7}
        assert any(m['content'] == 'saved prompt' for m in calls[0]['messages'])
        assert any('第 1 步' in m['content'] for m in calls[1]['messages'])
        assert client.put(f'/api/evaluations/suites/{suite_id}', json={**payload, 'name': 'changed'}).status_code == 200
        assert client.get(f'/api/evaluations/runs/{report["id"]}').json()['snapshot']['name'] == 'original'
    with database_connection(app.state.database_path) as db:
        assert not db.execute('SELECT 1 FROM sessions').fetchone()
        assert not db.execute('SELECT 1 FROM memories').fetchone()
    assert not (data_dir / 'workspaces').exists()


def test_shutdown_interrupts_agent_run_without_restarting_model_requests(tmp_path):
    calls = []
    async def provider(request):
        calls.append(request)
        await asyncio.Event().wait()

    app = create_app(tmp_path / 'app.db', data_dir=tmp_path / 'data', http_transport=httpx.MockTransport(provider), secret_store=MemorySecrets())
    with TestClient(app) as client:
        agent = create_test_agent(client, {'name': 'Shutdown fixture'}).json()
        suite = client.post('/api/evaluations/suites', json={'agent_id': agent['id'], 'name': 'Shutdown', 'cases': [{
            'name': 'Waiting', 'prompt': 'Wait for shutdown', 'checks': [{'kind': 'answer_contains', 'value': 'done'}],
        }]}).json()
        response = client.post('/api/evaluations/runs', json={'kind': 'agent', 'suite_id': suite['id'], 'acknowledged': True})
        assert response.status_code == 202, response.text
        run_id = response.json()['id']
    with TestClient(app) as client:
        report = wait_report(client, run_id)
        assert report['status'] == 'interrupted'
        assert len(calls) == 1


def test_agent_policy_blocks_side_effects_and_cancel_releases_run_slot(tmp_path):
    execution = []

    async def provider(request):
        body = json.loads(request.content)
        assert all(t['function']['name'] != 'example_effect' for t in body.get('tools', []))
        if body['messages'][-1]['content'] == 'long wait':
            await asyncio.Event().wait()
        return sse(text_event('answer'))

    app = create_app(tmp_path / 'app.db', data_dir=tmp_path / 'data', http_transport=httpx.MockTransport(provider), secret_store=MemorySecrets())
    app.state.tool_registry.register(ToolDefinition(name='example_effect', description='test fixture', input_schema={'type': 'object'},
                                                     risk='side_effect', handler=lambda args: execution.append(args)))
    with TestClient(app) as client:
        agent = create_test_agent(client, {'name': 'Evaluator'}).json()
        cases = [
            {'name': 'blocked', 'prompt': 'ordinary', 'checks': [{'kind': 'tool_succeeds', 'value': 'example_effect'}]},
            {'name': 'no usage', 'prompt': 'ordinary', 'checks': [{'kind': 'answer_contains', 'value': 'answer'}]},
            {'name': 'cancel', 'prompt': 'long wait', 'checks': [{'kind': 'answer_contains', 'value': 'answer'}]},
        ]
        suite = client.post('/api/evaluations/suites', json={'agent_id': agent['id'], 'name': 'policy', 'cases': cases}).json()
        start = {'kind': 'agent', 'suite_id': suite['id'], 'acknowledged': True}
        run_id = client.post('/api/evaluations/runs', json=start).json()['id']
        for _ in range(100):
            report = client.get(f'/api/evaluations/runs/{run_id}').json()
            if len(report['results']) >= 2:
                break
            time.sleep(.01)
        assert [item['status'] for item in report['results']] == ['blocked', 'passed']
        assert report['results'][1]['usage'] is None
        assert client.post('/api/evaluations/runs', json=start).status_code == 409
        assert client.post(f'/api/evaluations/runs/{run_id}/cancel').status_code == 200
        report = wait_report(client, run_id)
        assert report['status'] == 'cancelled' and len(report['results']) == 2
        assert not execution


def test_source_checks_use_real_citations_and_usage_is_unknown_when_a_round_is_missing(tmp_path):
    responses = iter([
        {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'fixture-call', 'function': {
            'name': 'search_knowledge_base', 'arguments': '{"query":"REF-42"}',
        }}]}}]},
        text_event('See document [1].'),
    ])
    calls = []

    def provider(request):
        calls.append(json.loads(request.content))
        event = next(responses)
        return sse(event, {'usage': {'prompt_tokens': 10, 'completion_tokens': 2}}) if len(calls) == 1 else sse(event)

    data = tmp_path / 'data'
    app = create_app(tmp_path / 'app.db', data_dir=data, http_transport=httpx.MockTransport(provider), secret_store=MemorySecrets())
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Allowed'}).json()['id']
        assert client.patch(f'/api/knowledge-bases/{base}' + '/settings', json={'confirm': True}).status_code == 200
        docs_url = f'/api/knowledge-bases/{base}/documents'
        original = client.post(docs_url, files={'files': ('one.txt', b'REF-42 report evidence')}).json()[0]['id']
        different = client.post(docs_url, files={'files': ('two.txt', b'unrelated passage')}).json()[0]['id']
        from tests.test_kb_index_lifecycle import wait_for_index
        wait_for_index(client)
        agent = create_test_agent(client, {'name': 'Citation evaluator', 'selected_knowledge_bases': [base]}).json()
        suite = client.post('/api/evaluations/suites', json={'agent_id': agent['id'], 'name': 'Citations', 'cases': [{
            'name': 'Evidence', 'prompt': 'Look up the fixture', 'knowledge_base_id': base, 'knowledge_search_mode': 'lexical',
            'checks': [{'kind': 'source_document', 'value': original}, {'kind': 'source_document', 'value': different},
                       {'kind': 'tool_succeeds', 'value': 'search_knowledge_base'}],
        }]})
        assert suite.status_code == 201, suite.text
        run = client.post('/api/evaluations/runs', json={'kind': 'agent', 'suite_id': suite.json()['id'], 'acknowledged': True})
        case = wait_report(client, run.json()['id'])['results'][0]
        assert case['status'] == 'failed'
        assert [check['passed'] for check in case['checks']] == [True, False, True]
        assert case['sources'][0]['document_id'] == original
        assert case['usage'] is None


def test_harness_regressions_run_offline_and_compare_against_last_pass(tmp_path, monkeypatch):
    def no_network(request):
        raise AssertionError(f'Unexpected outgoing request to {request.url.host}')

    app = create_app(tmp_path / 'app.db', data_dir=tmp_path / 'data', http_transport=httpx.MockTransport(no_network), secret_store=MemorySecrets())
    with TestClient(app) as client:
        def start():
            result = client.post('/api/evaluations/runs', json={'kind': 'harness'})
            assert result.status_code == 202, result.text
            return wait_report(client, result.json()['id'])

        first = start()
        assert first['status'] == 'completed', first
        assert {case['id'] for case in first['results']} == {
            'tool.authorization', 'tool.approval', 'model.rounds', 'plan.order', 'knowledge.scope', 'runtime.errors',
        }
        assert all(case['status'] == 'passed' for case in first['results']), first['results']
        assert first['comparison']['baseline'] is None

        from backend.app.evaluation import harness
        original = harness.CHECKS['model.rounds']

        async def fail(*args):
            return False, 'fixture observed a third request'

        monkeypatch.setitem(harness.CHECKS, 'model.rounds', fail)
        second = start()
        assert second['comparison']['baseline']['id'] == first['id']
        failure = next(item for item in second['results'] if item['id'] == 'model.rounds')
        assert failure['status'] == 'failed' and failure['regression'] and failure['trend'] == 'new_failure'
        assert failure['actual'] == 'fixture observed a third request'
        assert failure['module'] and failure['recommendation']
        assert next(item for item in start()['results'] if item['id'] == 'model.rounds')['trend'] == 'persistent_failure'
        monkeypatch.setitem(harness.CHECKS, 'model.rounds', original)
        assert next(item for item in start()['results'] if item['id'] == 'model.rounds')['trend'] == 'fixed'
        assert client.get('/api/evaluations/runs?kind=harness').json()[0]['total'] == 6
    with database_connection(app.state.database_path) as db:
        assert not db.execute('SELECT 1 FROM model_configs').fetchone()
        assert not db.execute('SELECT 1 FROM sessions').fetchone()


def test_evaluation_migration_and_recovery(tmp_path):
    path = tmp_path / 'harness.db'
    initialize_database(path)
    with database_connection(path) as db:
        assert db.execute('SELECT 1 FROM schema_migrations WHERE version=29').fetchone()
        db.execute("INSERT INTO evaluation_runs(id,kind,status,snapshot_json) VALUES('old','harness','running','{}')")
    from backend.app.evaluation.store import interrupt_runs, read_run

    interrupt_runs(path)
    assert read_run(path, 'old')['status'] == 'interrupted'


def test_reference_selection_excludes_interruptions_and_other_versions(tmp_path):
    from backend.app.evaluation.store import references_for

    path = tmp_path / 'eval.db'
    initialize_database(path)
    with database_connection(path) as db:
        for run_id, status, version, outcome in [
            ('temporary', 'completed', '1', 'failed'), ('known-good', 'completed', '1', 'passed'),
            ('recent', 'completed', '1', 'failed'), ('partial', 'cancelled', '1', 'passed'),
            ('bad-runner', 'error', '1', 'passed'), ('other-version', 'completed', '2', 'passed'),
        ]:
            db.execute('INSERT INTO evaluation_runs(id,kind,status,snapshot_json,results_json) VALUES(?,\'harness\',?,?,?)',
                       (run_id, status, json.dumps({'suite_version': version}), json.dumps([{'id': 'one', 'status': outcome}])))
        reference = references_for(db, '1')
        assert reference['previous']['id'] == 'recent'
        assert reference['baseline']['id'] == 'known-good'
        assert not reference['provisional']
        assert references_for(db, '2')['baseline']['id'] == 'other-version'
        assert references_for(db, '3')['previous'] is None


def test_baseline_separates_upgrade_from_consecutive_failures():
    from backend.app.evaluation.store import compare_case

    reference = {'baseline': {'id': 'known-good', 'statuses': {'one': 'passed', 'two': 'passed', 'three': 'passed'}},
                 'previous': {'id': 'last', 'statuses': {'one': 'failed', 'two': 'failed', 'three': 'passed'}}}
    assert compare_case(reference, 'one', 'failed') == {'trend': 'persistent_failure', 'regression': True}
    assert compare_case(reference, 'two', 'passed') == {'trend': 'fixed', 'regression': False}
    assert compare_case(reference, 'three', 'failed') == {'trend': 'new_failure', 'regression': True}
    assert compare_case(reference, 'three', 'error') == {'trend': None, 'regression': False}
