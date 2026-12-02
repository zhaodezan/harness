import json
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from backend.app.db import database_connection
from backend.app.main import create_app

ROOT = '/api/knowledge-maps'


@pytest.fixture
def map_client(tmp_path):
    with TestClient(create_app(tmp_path / 'db.sqlite3', data_dir=tmp_path / 'data')) as client:
        yield client


def test_create_map_and_read_empty_layer(map_client):
    created = map_client.post(ROOT, json={'name': ' 手册 '})
    assert created.status_code == 201
    item = created.json()
    UUID(item['id'])
    assert item['name'] == '手册'
    maps = map_client.get(ROOT)
    assert item in maps.json()
    assert maps.headers['Cache-Control'] == 'no-store'
    layer = map_client.get(f'{ROOT}/{item["id"]}/layer')
    assert layer.json() == {'path': [], 'children': []}
    assert layer.headers['Cache-Control'] == 'no-store'
    assert map_client.get(f'{ROOT}/{item["id"]}/layer', params={'parent_id': 'missing'}).status_code == 404


@pytest.mark.parametrize('payload', [None, {}, {'name': ''}, {'name': ' \t '}, {'name': 'x' * 121}, {'name': 123}])
def test_invalid_map_names_have_fixed_error(map_client, payload):
    response = map_client.post(ROOT, json=payload)
    assert response.status_code == 422
    assert response.headers['X-Harness-Error'] == 'invalid_map_name'
    assert response.json() == {'detail': '地图名称无效'}


def test_reads_only_same_map_published_nodes(map_client):
    map_id = map_client.post(ROOT, json={'name': 'one'}).json()['id']
    other_map = map_client.post(ROOT, json={'name': 'two'}).json()['id']
    theme, region, section, old_section, block, old_block, draft_region, doc, draft_doc, current, old = (
        str(uuid4()) for _ in range(11)
    )
    locators = [{'line': 1}, {'line': 2}]
    with database_connection(map_client.app.state.database_path) as db:
        db.executemany('INSERT INTO km_documents VALUES(?,?,?,?)', [
            (doc, map_id, region, None), (draft_doc, map_id, draft_region, None),
        ])
        db.executemany('INSERT INTO km_versions VALUES(?,?,?,?,?,?,?,?)', [
            (current, doc, '手册.txt', '.txt', 'sha', b'data', '🧭行\n第二行', None),
            (old, doc, '旧版.txt', '.txt', 'sha', b'old', '旧版', None),
        ])
        db.execute('UPDATE km_documents SET published_version_id=? WHERE id=?', (current, doc))
        db.executemany('INSERT INTO km_nodes (id,map_id,parent_id,document_id,version_id,kind,label,slot,ordinal) '
                       'VALUES (?,?,?,?,?,?,?,?,?)', [
            (theme, map_id, None, None, None, 'theme', '甲', 0, 0),
            (region, map_id, theme, doc, None, 'document', '已发布', 0, 0),
            (draft_region, map_id, theme, draft_doc, None, 'document', '未发布', 1, 0),
            (section, map_id, region, doc, current, 'section', '当前章', 0, 0),
            (old_section, map_id, region, doc, old, 'section', '旧章', 0, 0),
            (block, map_id, section, doc, current, 'block', '模型标题', 0, 0),
            (old_block, map_id, old_section, doc, old, 'block', '旧块', 0, 0),
        ])
        db.executemany('INSERT INTO km_blocks VALUES(?,?,?,?,?,?)', [
            (block, 1, 6, json.dumps(locators), '{}', 0), (old_block, 0, 2, '[]', '{}', 0),
        ])
    prefix = f'{ROOT}/{map_id}'
    root = map_client.get(f'{prefix}/layer').json()
    assert root == {'path': [], 'children': [dict(id=theme, parent_id=None, kind='theme', label='甲', slot=0,
                                               document_id=None, has_children=True)]}
    assert [child['id'] for child in map_client.get(f'{prefix}/layer', params={'parent_id': theme}).json()['children']] == [region]
    layer = map_client.get(f'{prefix}/layer', params={'parent_id': region}).json()
    assert [node['id'] for node in layer['path']] == [theme, region]
    assert [child['id'] for child in layer['children']] == [section]
    body = map_client.get(f'{prefix}/blocks/{block}')
    assert body.headers['Cache-Control'] == 'no-store'
    assert body.json() == {'id': block, 'document_id': doc, 'version_id': current, 'body': '行\n第二行',
                           'filename': '手册.txt', 'locator': locators, 'links': [],
                           'path': map_client.get(f'{prefix}/layer', params={'parent_id': block}).json()['path']}
    assert [node['id'] for node in body.json()['path']] == [theme, region, section, block]
    for url in (f'{prefix}/layer?parent_id={old_section}', f'{prefix}/layer?parent_id={draft_region}',
                f'{prefix}/blocks/{old_block}', f'{ROOT}/{other_map}/layer?parent_id={theme}',
                f'{ROOT}/{other_map}/blocks/{block}', f'{prefix}/blocks/{region}', f'{ROOT}/missing/layer'):
        result = map_client.get(url)
        assert result.status_code == 404, url
        assert result.headers['X-Harness-Error'] == 'map_not_found'
        assert result.headers['Cache-Control'] == 'no-store'

    with database_connection(map_client.app.state.database_path) as db:
        db.execute('UPDATE km_documents SET published_version_id=NULL WHERE id=?', (doc,))
    assert map_client.get(f'{prefix}/layer').json()['children'][0]['has_children'] is False
