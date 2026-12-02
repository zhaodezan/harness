import json
from collections import Counter
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.db import database_connection
from backend.app.kb.chunking import lexical_terms
from backend.app.knowledge_maps.store import initialize_map_schema


class MapFixture:
    def __init__(self, db_path):
        self.db_path = db_path
        with database_connection(db_path) as db:
            initialize_map_schema(db)
        self.map_id = self.new_map()
        self.root = f'/api/knowledge-maps/{self.map_id}'
        self.source_doc, self.source_version, (self.source, self.same) = self.add_document([
            '🧭仲裁条件，仲裁条件', '同一文档的仲裁条件',
        ])
        self.target_doc, self.target_version, (self.target, self.unranked) = self.add_document([
            '另一文档的仲裁条件', '一段完全无关的附录',
        ])
        self.foreign_map = self.new_map()
        _, _, (self.foreign,) = self.add_document(['仲裁条件'], map_id=self.foreign_map)
        _, (self.draft,) = self.add_version(self.target_doc, ['仲裁条件'], publish=False)

    def new_map(self):
        map_id = str(uuid4())
        with database_connection(self.db_path) as db:
            db.execute('INSERT INTO km_maps(id,name) VALUES (?,?)', (map_id, '手册'))
        return map_id

    def add_document(self, bodies, *, map_id=None):
        map_id = map_id or self.map_id
        document, region = str(uuid4()), str(uuid4())
        with database_connection(self.db_path) as db:
            db.execute('INSERT INTO km_documents(id,map_id,region_id) VALUES (?,?,?)', (document, map_id, region))
            db.execute('''INSERT INTO km_nodes(id,map_id,document_id,kind,label,slot,ordinal)
                VALUES (?,?,?,'document','文档',0,0)''', (region, map_id, document))
        version, blocks = self.add_version(document, bodies, publish=True)
        return document, version, blocks

    def add_version(self, document, bodies, *, publish):
        version = str(uuid4())
        frozen = '\n'.join(bodies)
        raw = frozen.encode()
        with database_connection(self.db_path) as db:
            db.execute('''INSERT INTO km_versions(id,document_id,filename,extension,sha256,original,extracted_text)
                VALUES (?,?,'manual.txt','.txt',?,?,?)''', (version, document, sha256(raw).hexdigest(), raw, frozen))
            map_id, region = db.execute('SELECT map_id,region_id FROM km_documents WHERE id=?', (document,)).fetchone()
            blocks, cursor = [], 0
            for slot, body in enumerate(bodies):
                block_id = str(uuid4())
                blocks.append(block_id)
                db.execute('''INSERT INTO km_nodes(id,map_id,parent_id,document_id,version_id,kind,label,slot,ordinal)
                    VALUES (?,?,?,?,?,'block','块',?,?)''', (block_id, map_id, region, document, version, slot, slot))
                terms = Counter(lexical_terms(body))
                db.execute('INSERT INTO km_blocks VALUES (?,?,?,?,?,?)', (
                    block_id, cursor, cursor + len(body), json.dumps([{'line': slot + 1}]),
                    json.dumps(terms), sum(terms.values()),
                ))
                cursor += len(body) + 1
            if publish:
                db.execute('UPDATE km_documents SET published_version_id=? WHERE id=?', (version, document))
        return version, blocks

    def selection(self, **changes):
        return {'source_block_id': self.source, 'source_start': 6, 'source_end': 10, **changes}

    def link(self, **changes):
        return self.selection(**{'target_block_id': self.same, **changes})


@pytest.fixture
def demo(tmp_path):
    return MapFixture(tmp_path / 'map.db')


@pytest.fixture
def client(demo):
    from backend.app.routes.map_links import router

    app = FastAPI()
    app.state.database_path = demo.db_path
    app.include_router(router)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def provider(monkeypatch):
    from backend.app.knowledge_maps import model

    config = SimpleNamespace(id='configured', base_url='https://model.invalid/v1', model='fake', fingerprint='v1')
    stub = SimpleNamespace(config=config, calls=[], response={'items': []}, on_call=None)

    def load_model(db, model_id):
        assert model_id == config.id
        return config

    async def ask_model(state, supplied_config, operation, payload):
        stub.calls.append((operation, payload))
        if stub.on_call is not None:
            stub.on_call()
        return stub.response

    monkeypatch.setattr(model, 'load_model', load_model)
    monkeypatch.setattr(model, 'ask_model', ask_model)
    return stub


def test_saves_only_second_occurrence_after_emoji(client, demo):
    response = client.post(demo.root + '/links', json=demo.link())
    assert response.status_code == 201
    link = response.json()
    assert (link['source_start'], link['source_end']) == (6, 10)
    assert link['anchor_json']['source']['text'] == '仲裁条件'
    assert link['anchor_json']['source']['version_id'] == demo.source_version
    assert link['target_block_id'] == demo.same
    assert link['anchor_json']['target']['text'] is None
    with database_connection(demo.db_path) as db:
        from backend.app.knowledge_maps.links import links_for_block

        assert links_for_block(db, demo.map_id, demo.source) == [link]
        assert links_for_block(db, demo.map_id, demo.same) == []


@pytest.mark.parametrize('changes,code', [
    ({'source_start': True}, 422), ({'source_end': 11}, 422), ({'source_start': 5, 'source_end': 6}, 422),
    ({'target_start': 1}, 422), ({'target_start': 1, 'target_end': 0}, 422),
])
def test_invalid_ranges(client, demo, changes, code):
    result = client.post(demo.root + '/links', json=demo.link(**changes))
    assert result.status_code == code
    assert '仲裁' not in result.text


def test_scope_and_published_status_required_for_both_endpoints(client, demo):
    for foreign_or_draft in (demo.foreign, demo.draft, 'absent'):
        for end in ('source', 'target'):
            assert client.post(demo.root + '/links', json=demo.link(**{f'{end}_block_id': foreign_or_draft})).status_code == 404
    assert client.post(demo.root + '/links', json=demo.link(target_block_id=demo.source)).status_code == 422


def test_overlap_does_not_modify_old_link_and_delete_is_map_scoped(client, demo):
    url = demo.root + '/links'
    original = client.post(url, json=demo.link()).json()
    assert client.post(url, json=demo.link(source_start=7, target_block_id=demo.target)).status_code == 409
    assert client.get(url).json() == [original]
    suffix = '/links/' + original['id']
    assert client.delete('/api/knowledge-maps/' + demo.foreign_map + suffix).status_code == 404
    assert client.delete(demo.root + suffix).status_code == 204
    assert client.get(url).json() == []


def test_local_search_and_browse_use_only_other_published_blocks(client, demo, provider):
    url = demo.root + '/link-candidates'
    for scope, ids in [('document', {demo.same}), ('other', {demo.target}), ('all', {demo.same, demo.target})]:
        response = client.post(url, json=demo.selection(scope=scope, query='仲裁条件'))
        assert response.status_code == 200
        assert response.headers['Cache-Control'] == 'no-store'
        assert {item['block_id'] for item in response.json()['items']} == ids
        assert all(item['path'][-1]['id'] == item['block_id'] for item in response.json()['items'])
    options = client.post(url, json=demo.selection(scope='other', browse=True)).json()
    assert {item['block_id'] for item in options['items']} == {demo.target, demo.unranked}
    assert provider.calls == []


def test_manual_browse_can_reach_unranked_targets_on_later_pages(client, demo):
    _, _, extras = demo.add_document(['没有关键词的段落'] * 10)
    url = demo.root + '/link-candidates'
    selection = demo.selection(scope='other', browse=True)
    first = client.post(url, json=selection).json()
    assert len(first['items']) == 8 and first['next_after_id']
    second = client.post(url, json={**selection, 'after_id': first['next_after_id']}).json()
    assert second['next_after_id'] is None
    ids = [item['block_id'] for page in (first, second) for item in page['items']]
    assert sorted(ids) == sorted([demo.target, demo.unranked, *extras])


def test_recommends_only_after_single_use_consent(client, demo, provider):
    url = demo.root + '/link-recommendations'
    response = client.post(url + '/consent', json=demo.selection(scope='other', model_id='configured'))
    assert response.status_code == 200
    notice = response.json()
    assert notice['selection'] == {'text': '仲裁条件', 'before': '🧭仲裁条件，', 'after': ''}
    assert notice['service'] == provider.config.base_url
    assert provider.calls == []
    provider.response = {'items': [{'block_id': demo.target, 'reason': '相关条件'}]}
    response = client.post(url, json={'token': notice['token']})
    assert response.status_code == 200
    assert [(row['block_id'], row['reason']) for row in response.json()['items']] == [(demo.target, '相关条件')]
    assert provider.calls[0][0] == 'recommend'
    assert client.post(url, json={'token': notice['token']}).status_code == 409
    assert len(provider.calls) == 1
    assert client.get(demo.root + '/links').json() == []


def test_recommendation_consent_expires_after_ten_minutes(client, demo, provider, monkeypatch):
    from backend.app.routes import map_links

    clock = [0.0]
    monkeypatch.setattr(map_links, 'monotonic', lambda: clock[0])
    url = demo.root + '/link-recommendations'
    notice = client.post(url + '/consent', json=demo.selection(scope='other', model_id='configured')).json()
    clock[0] = 600.0
    response = client.post(url, json={'token': notice['token']})
    assert response.status_code == 409
    assert provider.calls == []


@pytest.mark.parametrize('change', ['source', 'target', 'model', 'in_flight'])
def test_recommendation_rejects_stale_turn(client, demo, provider, change):
    url = demo.root + '/link-recommendations'
    notice = client.post(url + '/consent', json=demo.selection(scope='other', model_id='configured')).json()
    if change == 'model':
        provider.config.fingerprint = 'v2'
    elif change == 'in_flight':
        provider.on_call = lambda: demo.add_version(demo.target_doc, ['新版仲裁条件'], publish=True)
    else:
        document = demo.source_doc if change == 'source' else demo.target_doc
        demo.add_version(document, ['新版仲裁条件'], publish=True)
    result = client.post(url, json={'token': notice['token']})
    assert result.status_code == 409
    assert len(provider.calls) == int(change == 'in_flight')


@pytest.mark.parametrize('invalid', ['foreign', 'duplicate', 'long', 'extra'])
def test_recommendation_rejects_invalid_model_output(client, demo, provider, invalid):
    url = demo.root + '/link-recommendations'
    notice = client.post(url + '/consent', json=demo.selection(scope='other', model_id='configured')).json()
    good = {'block_id': demo.target, 'reason': '相关'}
    provider.response = {'items': {
        'foreign': [{**good, 'block_id': demo.foreign}], 'duplicate': [good, good],
        'long': [{**good, 'reason': '理' * 201}], 'extra': [{**good, 'text': '私密输出'}],
    }[invalid]}
    result = client.post(url, json={'token': notice['token']})
    assert not result.is_success
    assert result.headers['X-Harness-Error'] == 'invalid_model_output'
    assert '私密输出' not in result.text
