import json
import time
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.db import database_connection
from backend.app.main import create_app


class MemorySecrets:
    def __init__(self):
        self.values = {}

    def get(self, name):
        return self.values.get(name)

    def set(self, name, value):
        self.values[name] = value

    def delete(self, name):
        self.values.pop(name, None)


@pytest.fixture
def env(tmp_path):
    calls = []
    failures = []

    def provider(request):
        body = json.loads(request.content)
        assert not body.get('tools')
        msg = json.loads(body['messages'][-1]['content'])
        calls.append(msg)
        if failures:
            return httpx.Response(failures.pop(0))
        operation, data = msg['operation'], msg['data']
        if operation == 'boundary':
            output = {'boundaries': [dict(first=u['id'], last=u['id'], label='可读原文') for u in data['units']]}
        elif operation == 'organize':
            output = {'sections': [dict(key='main', parent_key=None, label='语义区'),
                                   dict(key='sub', parent_key='main', label='细分区')],
                      'assignments': [dict(block_number=u['id'], section_key='sub') for u in data['items']]}
        elif operation == 'theme':
            output = {'kind': 'new', 'label': '可靠性'}
        elif operation == 'recommend':
            output = {'items': [{'block_id': x['block_id'], 'reason': '解释该概念'} for x in data['candidates']]}
        else:
            raise AssertionError(operation)
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(output)}}]})

    secrets = MemorySecrets()
    model_id = uuid4().hex
    secrets.set(f'model:{model_id}:api_key', 'not-a-real-key')
    app = create_app(tmp_path / 'db.sqlite3', data_dir=tmp_path / 'data', secret_store=secrets,
                     http_transport=httpx.MockTransport(provider))
    with TestClient(app) as client:
        with database_connection(app.state.database_path) as db:
            db.execute('INSERT INTO model_configs(id,name,base_url,model,last_tested_at) VALUES(?,?,?,?,CURRENT_TIMESTAMP)',
                       (model_id, 'fake', 'https://map-model.invalid/v1', 'deterministic'))
        root = '/api/knowledge-maps/' + client.post('/api/knowledge-maps', json={'name': '系统地图'}).raise_for_status().json()['id']
        yield client, root, model_id, calls, failures


def queued(client, root, model_id, filename, content, doc=None):
    route = root + ('/documents' if doc is None else f'/documents/{doc}/versions')
    job = client.post(route, files={'file': (filename, content)}, data={'model_id': model_id})
    assert job.status_code == 202, job.text
    return job.json()


def job_path(root, job):
    return root + '/jobs/' + job['id']


def start(client, path):
    notice = client.get(path + '/consent').raise_for_status().json()
    assert notice['service'] == 'https://map-model.invalid/v1' and notice['scope']
    client.post(path + '/start', json={'token': notice['token']}).raise_for_status()


def wait(client, path):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = client.get(path).raise_for_status().json()
        if job['status'] in ('ready', 'failed'):
            return job
        time.sleep(.02)
    pytest.fail('document job timed out')


def children(client, root, parent=None):
    query = {'parent_id': parent} if parent else {}
    return client.get(root + '/layer', params=query).raise_for_status().json()['children']


def test_consent_preview_publishes_source_only_after_confirmation(env):
    client, root, model_id, calls, _ = env
    job = queued(client, root, model_id, 'a.txt', '原文 🧭\n仲裁条件\n'.encode())
    path = job_path(root, job)
    assert job['status'] == 'awaiting_confirmation' and not calls
    assert client.post(path + '/start', json={'token': 'unissued'}).status_code == 409
    assert not calls and children(client, root) == []
    start(client, path)
    assert wait(client, path)['status'] == 'ready'
    assert [c['operation'] for c in calls] == ['boundary', 'organize', 'theme']
    draft = client.get(path + '/draft').raise_for_status().json()
    assert draft['blocks'][0]['body'] == '原文 🧭\n'
    assert draft['theme_suggestion'] == {'kind': 'new', 'label': '可靠性'}
    assert children(client, root) == []
    client.post(path + '/publish', json={'theme': {'kind': 'unclassified'}}).raise_for_status()
    theme = children(client, root)[0]
    assert theme['label'] == '未归类'
    doc = children(client, root, theme['id'])[0]
    level = children(client, root, doc['id'])[0]
    sub = children(client, root, level['id'])[0]
    block = children(client, root, sub['id'])[0]
    body = client.get(root + '/blocks/' + block['id']).raise_for_status().json()
    assert [node['kind'] for node in body['path']] == ['theme', 'document', 'semantic', 'semantic', 'block']
    assert body['body'] == '原文 🧭\n'
    original = f'{root}/documents/{job["document_id"]}/versions/{job["version_id"]}/original'
    assert client.get(original).content == '原文 🧭\n仲裁条件\n'.encode()


def test_publish_then_link_within_and_between_documents_and_restore(env):
    client, root, model_id, calls, _ = env
    manual = '# 运维手册\n## 高可用\n### 切换\n核对仲裁条件，再切换。\n### 配置\n仲裁条件：达到投票数要求。\n'
    report = '发生缓存击穿。\n修复前先核对仲裁条件。\n'
    theme_id = None
    published = []
    for filename, content in (('manual.md', manual), ('incident.txt', report)):
        job = queued(client, root, model_id, filename, content.encode())
        path = job_path(root, job)
        start(client, path)
        assert wait(client, path)['status'] == 'ready'
        theme = {'kind': 'existing', 'id': theme_id} if theme_id else {'kind': 'new', 'label': '可靠性'}
        published.append(client.post(path + '/publish', json={'theme': theme}).raise_for_status().json())
        theme_id = children(client, root)[0]['id']
    assert len(children(client, root, theme_id)) == 2

    def blocks(region):
        pending = [region]
        while pending:
            for child in children(client, root, pending.pop()):
                if child['kind'] == 'block':
                    yield client.get(root + '/blocks/' + child['id']).raise_for_status().json()
                else:
                    pending.append(child['id'])

    manual_blocks = list(blocks(published[0]['region_id']))
    report_blocks = list(blocks(published[1]['region_id']))
    source = next(block for block in manual_blocks if '核对' in block['body'])
    target = next(block for block in manual_blocks if '投票数' in block['body'])
    other = next(block for block in report_blocks if '核对' in block['body'])
    assert [node['label'] for node in source['path'] if node['kind'] == 'section'] == ['运维手册', '高可用', '切换']
    for source_block, scope in ((source, 'document'), (other, 'other')):
        offset = source_block['body'].index('仲裁条件')
        anchor = {'source_block_id': source_block['id'], 'source_start': offset, 'source_end': offset + len('仲裁条件')}
        before = len(calls)
        consent = client.post(root + '/link-recommendations/consent', json={**anchor, 'scope': scope, 'model_id': model_id}).raise_for_status().json()
        assert len(calls) == before
        result = client.post(root + '/link-recommendations', json={'token': consent['token']}).raise_for_status().json()
        assert target['id'] in {item['block_id'] for item in result['items']}
        assert len(calls) == before + 1
        client.post(root + '/links', json={**anchor, 'target_block_id': target['id']}).raise_for_status()
        reloaded = client.get(root + '/blocks/' + source_block['id']).raise_for_status().json()
        assert reloaded['links'][0]['target_block_id'] == target['id']
    before = len(calls)
    backup = client.get(root + '/backup').raise_for_status().content
    restored = client.post('/api/knowledge-maps/restore', files={'file': ('reliability.zip', backup)}).raise_for_status().json()
    links = client.get('/api/knowledge-maps/' + restored['id'] + '/links').raise_for_status().json()
    assert len(links) == 2 and all(link['status'] == 'active' for link in links)
    assert len(calls) == before


def test_failed_update_keeps_previous_version_and_retry_requires_new_consent(env):
    client, root, model_id, calls, failures = env
    job = queued(client, root, model_id, 'a.txt', b'old')
    path = job_path(root, job)
    start(client, path)
    assert wait(client, path)['status'] == 'ready'
    client.post(path + '/publish', json={'theme': {'kind': 'unclassified'}}).raise_for_status()
    failures.append(429)
    other = queued(client, root, model_id, 'a.txt', b'new', doc=job['document_id'])
    other_path = job_path(root, other)
    start(client, other_path)
    assert wait(client, other_path)['error_code'] == 'rate_limit'
    theme = children(client, root)[0]
    doc = children(client, root, theme['id'])[0]
    block = children(client, root, doc['id'])[0]
    assert client.get(root + '/blocks/' + block['id']).json()['body'] == 'old'
    before = len(calls)
    assert client.post(other_path + '/retry').raise_for_status().json()['status'] == 'awaiting_confirmation'
    assert len(calls) == before


def test_consent_is_invalid_after_model_destination_changes(env):
    client, root, model_id, calls, _ = env
    job = queued(client, root, model_id, 'a.txt', b'confidential')
    path = job_path(root, job)
    notice = client.get(path + '/consent').raise_for_status().json()
    with database_connection(client.app.state.database_path) as db:
        db.execute('UPDATE model_configs SET base_url=? WHERE id=?', ('https://new.invalid/v1', model_id))
    assert client.post(path + '/start', json={'token': notice['token']}).status_code == 409
    assert not calls
    renewed = client.get(path + '/consent').raise_for_status().json()
    assert renewed['service'] == 'https://new.invalid/v1'
    assert renewed['token'] != notice['token']
    assert client.delete(path).status_code == 204
    assert client.get(path).json()['status'] == 'canceled'


def test_ready_draft_can_be_discarded_without_publishing(env):
    client, root, model_id, _, _ = env
    job = queued(client, root, model_id, 'a.txt', b'old')
    path = job_path(root, job)
    start(client, path)
    assert wait(client, path)['status'] == 'ready'
    client.post(path + '/publish', json={'theme': {'kind': 'unclassified'}}).raise_for_status()
    draft = queued(client, root, model_id, 'a.txt', b'discard', doc=job['document_id'])
    path = job_path(root, draft)
    start(client, path)
    assert wait(client, path)['status'] == 'ready'
    assert client.delete(path).status_code == 204
    assert client.get(path).json()['status'] == 'canceled'
    assert queued(client, root, model_id, 'a.txt', b'corrected', doc=job['document_id'])['status'] == 'awaiting_confirmation'


def test_standalone_server_serves_map_deep_links(env):
    client, root, _, _, _ = env
    home = client.get('/')
    for url in ('/knowledge-maps', root.removeprefix('/api') + '?node=example'):
        page = client.get(url)
        assert page.status_code == home.status_code
        assert page.text == home.text


def test_themes_keep_stable_slots_and_reject_cycles(env):
    client, root, _, _, _ = env
    parent = client.post(root + '/themes', json={'label': '研发'}).raise_for_status().json()
    child = client.post(root + '/themes', json={'label': '运维', 'parent_id': parent['id']}).raise_for_status().json()
    assert client.patch(root + '/themes/' + parent['id'], json={'parent_id': child['id']}).status_code == 409
    assert client.delete(root + '/themes/' + parent['id']).status_code == 409
    client.patch(root + '/themes/' + parent['id'], json={'label': '工程'}).raise_for_status()
    revised = children(client, root)[0]
    assert revised['slot'] == parent['slot'] and revised['label'] == '工程'
