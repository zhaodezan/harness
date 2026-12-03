import asyncio
import json
import time
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.db import database_connection
from backend.app.main import create_app
from tests.model_test_utils import create_test_agent, create_test_model
from tests.test_evaluations import MemorySecrets, sse, text_event

ROOT = '/api/evaluations/tasks'
DATASETS = '/api/evaluations/datasets'
DIMENSIONS = '/api/evaluations/dimensions'


def fixture_task(client):
    agent = create_test_agent(client, {'name': '客服 Agent', 'system_prompt': '已保存的 Agent 指令'}).raise_for_status().json()
    judge = create_test_model(client, base_url='https://judge.test/v1', name='评分模型', model='judge')
    dataset = client.post(DATASETS, json={'name': '售后测评集', 'cases': [
        {'input': '问题一', 'reference_output': '期望一'},
        {'input': '问题二', 'reference_output': '期望二'},
    ]}).raise_for_status().json()
    first = client.get(DIMENSIONS).raise_for_status().json()[0]
    second = client.post(DIMENSIONS, json={'name': '完整性', 'scenario_type': '售后', 'description': '是否覆盖要点',
                                          'prompt': '按要点覆盖打分'}).raise_for_status().json()
    options = client.get(ROOT + '/options').raise_for_status().json()
    agent_option = next(item for item in options['agents'] if item['id'] == agent['id'])
    judge_option = next(item for item in options['models'] if item['id'] == judge)
    return {'name': '售后任务', 'agent_id': agent['id'], 'agent_revision': agent_option['revision'],
            'judge_model_id': judge, 'judge_revision': judge_option['revision'], 'dataset_id': dataset['id'],
            'dimension_ids': [first['id'], second['id']], 'acknowledged': True}


def wait_task(client, task_id):
    for _ in range(300):
        task = client.get(f'{ROOT}/{task_id}').raise_for_status().json()
        if task['status'] not in {'queued', 'running'}:
            return task
        time.sleep(.015)
    raise AssertionError('Task did not finish')


@pytest.mark.parametrize('judge_fails_second_case', [False, True])
def test_task_uses_snapshots_and_scores_only_successful_cases(tmp_path, judge_fails_second_case):
    calls = []

    def provider(request):
        body = json.loads(request.content)
        calls.append((request.url.host, body))
        if request.url.host == 'example.test':
            assert body['stream'] is True
            assert body['messages'][0]['content'] == '已保存的 Agent 指令'
            question = body['messages'][-1]['content']
            assert question in ('问题一', '问题二')
            assert not body.get('tools')
            return sse(text_event('实际' + question[-1]))
        assert request.url.host == 'judge.test' and body['stream'] is False and 'tools' not in body
        data = json.loads(body['messages'][1]['content'])
        index = data['input'][-1]
        assert data['reference_output'] == '期望' + index and data['actual_output'] == '实际' + index
        assert data['dimensions'][1]['prompt'] == '按要点覆盖打分'
        values = [5, 3] if index == '一' else [1, True if judge_fails_second_case else 5]
        scores = [{'dimension_id': item['id'], 'score': value, 'reason': '评分依据'}
                  for item, value in zip(data['dimensions'], values)]
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps({'scores': scores})}}]})

    app = create_app(tmp_path / 'app.db', data_dir=tmp_path / 'data', http_transport=httpx.MockTransport(provider),
                     secret_store=MemorySecrets())
    with TestClient(app) as client:
        payload = fixture_task(client)
        assert client.get(ROOT).raise_for_status().json() == []
        assert client.post(ROOT, json={**payload, 'acknowledged': False}).status_code == 422
        assert client.post(ROOT, json={**payload, 'judge_revision': '0' * 64}).status_code == 409
        assert not calls
        response = client.post(ROOT, json=payload)
        assert response.status_code == 202, response.text
        task_id = response.json()['id']
        task = wait_task(client, task_id)
        assert task['status'] == ('error' if judge_fails_second_case else 'completed'), task
        assert [host for host, _ in calls] == ['example.test', 'judge.test'] * 2
        report = task['report']
        assert report['average_score'] == (4 if judge_fails_second_case else 3.5)
        assert (report['total_score'], report['max_score'], report['scored'], report['expected']) == (
            (8, 10, 2, 4) if judge_fails_second_case else (14, 20, 4, 4))
        assert [entry['average_score'] for entry in report['dimensions']] == ([5, 3] if judge_fails_second_case else [3, 4])
        [item] = client.get(ROOT).raise_for_status().json()
        assert (item['name'], item['agent_name'], item['dataset_name'], item['finished']) == ('售后任务', '客服 Agent', '售后测评集', 2)
        assert client.get('/api/evaluations/runs').raise_for_status().json() == []
        assert client.get(f'/api/evaluations/runs/{task_id}').status_code == 404
        assert client.delete(f'/api/evaluations/runs/{task_id}').status_code == 404
        assert client.delete(f'{DATASETS}/{payload["dataset_id"]}').status_code == 204
        assert client.delete(f'{DIMENSIONS}/{payload["dimension_ids"][1]}').status_code == 204
        assert client.get(f'{ROOT}/{task_id}').raise_for_status().json()['report'] == report
    with TestClient(app) as client:
        assert client.get(f'{ROOT}/{task_id}').raise_for_status().json()['report'] == report
        assert client.delete(f'{ROOT}/{task_id}').status_code == 204
        assert client.get(f'{ROOT}/{task_id}').status_code == 404
    with database_connection(app.state.database_path) as db:
        assert not db.execute('SELECT 1 FROM sessions').fetchone()
        assert not db.execute('SELECT 1 FROM memories').fetchone()


def test_active_task_can_be_cancelled_but_not_deleted_or_cancelled_through_legacy_api(tmp_path):
    started = Event()

    async def provider(request):
        assert request.url.host == 'example.test'
        started.set()
        await asyncio.Event().wait()

    app = create_app(tmp_path / 'app.db', data_dir=tmp_path / 'data', http_transport=httpx.MockTransport(provider),
                     secret_store=MemorySecrets())
    with TestClient(app) as client:
        payload = fixture_task(client)
        task_id = client.post(ROOT, json=payload).raise_for_status().json()['id']
        assert started.wait(5)
        path = f'{ROOT}/{task_id}'
        assert client.get(path).raise_for_status().json()['status'] == 'running'
        assert client.delete(path).status_code == 409
        assert client.post(f'/api/evaluations/runs/{task_id}/cancel').status_code == 404
        assert client.post(ROOT, json=payload).status_code == 409
        assert client.post(f'{path}/cancel').raise_for_status().json() == {'cancelled': True}
        stopped = wait_task(client, task_id)
        assert stopped['status'] == 'cancelled'
        assert stopped['report']['average_score'] is None and stopped['report']['scored'] == 0
        assert client.delete(path).status_code == 204
