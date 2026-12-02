import httpx
from fastapi.testclient import TestClient

from backend.app.db import database_connection, initialize_database
from backend.app.main import create_app
from tests.test_kb_index_lifecycle import wait_for_index


def test_default_setup_uses_only_bm25_even_with_a_working_embedder(tmp_path):
    calls = []

    class Embedder:
        space_id = 'unused'

        async def encode(self, texts, *, kind):
            calls.append(kind)
            return [[1, 0] for _ in texts]

    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', knowledge_embedder=Embedder())
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Default'}).json()
        assert base['vector_mode'] == 'off'
        assert base['search_modes'] == ['lexical']
        root = f"/api/knowledge-bases/{base['id']}"
        assert client.patch(root + '/settings', json={'confirm': True}).status_code == 200
        assert client.post(root + '/documents', files={'files': ('a.txt', b'BM25 fixture')}).status_code == 201
        wait_for_index(client)
        result = client.post(root + '/search', json={'query': 'fixture'}).json()
        assert result['effective_mode'] == 'lexical' and result['groups']
        assert not calls
        with database_connection(app.state.database_path) as db:
            assert db.execute("SELECT count(*) FROM kb_index_jobs WHERE phase='embed'").fetchone()[0] == 0


def test_first_saved_document_locks_index_policy_even_after_deletion(tmp_path):
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data')
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()
        root = '/api/knowledge-bases/' + base['id']
        assert not base['settings_configured']
        assert client.post(root + '/documents', files={'files': ('a.txt', b'abc')}).status_code == 409
        assert client.patch(root + '/settings', json={'confirm': True, 'vector_mode': 'off'}).status_code == 200
        assert client.post(root + '/documents', files={'files': ('bad.exe', b'abc')}).status_code == 422
        assert not client.get(root).json()['index_settings_locked']
        uploaded = client.post(root + '/documents', files={'files': ('a.txt', b'abc')})
        assert uploaded.status_code == 201
        wait_for_index(client)
        doc = uploaded.json()[0]['id']
        assert client.delete(root + '/documents/' + doc).status_code == 204
        assert client.patch(root + '/settings', json={'vector_mode': 'local', 'neighbor_blocks': 2}).status_code == 409
        assert client.patch(root + '/settings', json={'chunk_tokens': 128}).status_code == 409
        assert client.get(root).json()['settings']['neighbor_blocks'] == 0
        assert client.patch(root + '/settings', json={'neighbor_blocks': 2}).json()['index_settings_locked']
        assert client.get(root).json()['active_generation'] == base['active_generation']


def test_remote_base_keeps_its_provider_when_global_default_changes(tmp_path):
    calls = []
    class Secrets:
        def __init__(self): self.values = {}
        def get(self, key): return self.values.get(key)
        def set(self, key, value): self.values[key] = value
        def delete(self, key): self.values.pop(key, None)
    def handler(request):
        import json
        inputs = json.loads(request.content)['input']
        calls.append((request.url.host, request.headers.get('authorization'), inputs))
        return httpx.Response(200, json={'data': [{'index': i, 'embedding': [1, 0]} for i in range(len(inputs))]})
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', http_transport=httpx.MockTransport(handler), secret_store=Secrets())
    with TestClient(app) as client:
        def remote(host, key):
            response = client.patch('/api/embedding', json={'provider': 'remote', 'base_url': f'https://{host}/v1', 'model': 'embed', 'api_key': key, 'consent': True})
            assert response.status_code == 200
            return response.json()['profile_id']
        def base(name):
            return '/api/knowledge-bases/' + client.post('/api/knowledge-bases', json={'name': name}).json()['id']
        profile = remote('first.example', 'first')
        first = base('Remote')
        assert client.patch(first + '/settings', json={'confirm': True, 'vector_mode': 'remote', 'profile_id': profile, 'remote_consent': True}).is_success
        other = base('Full text')
        assert client.patch(other + '/settings', json={'confirm': True, 'vector_mode': 'off'}).is_success
        second_profile = remote('second.example', 'second')
        assert client.patch(first + '/settings', json={'confirm': True, 'vector_mode': 'remote', 'profile_id': profile, 'remote_consent': True}).status_code == 200
        stale = base('Stale choice')
        assert client.patch(stale + '/settings', json={'confirm': True, 'vector_mode': 'remote', 'profile_id': profile, 'remote_consent': True}).status_code == 409
        second = base('Second remote')
        assert client.patch(second + '/settings', json={'confirm': True, 'vector_mode': 'remote', 'profile_id': second_profile, 'remote_consent': True}).is_success
        for root in (first, other, second):
            assert client.post(root + '/documents', files={'files': ('a.txt', b'Policy test document')}).status_code == 201
        wait_for_index(client)
        assert client.post(first + '/search', json={'query': 'Policy', 'mode': 'semantic'}).json()['effective_mode'] == 'semantic'
        count = len(calls)
        assert client.post(other + '/search', json={'query': 'Policy', 'mode': 'hybrid'}).json()['effective_mode'] == 'lexical'
        assert client.post(other + '/search', json={'query': 'Policy', 'mode': 'semantic'}).json()['status'] == 'unavailable'
        assert len(calls) == count
        assert client.post(second + '/search', json={'query': 'Policy', 'mode': 'semantic'}).json()['effective_mode'] == 'semantic'
        assert sorted((host, key) for host, key, texts in calls if texts != ['Knowledge search connection test']) == [
            ('first.example', 'Bearer first'), ('first.example', 'Bearer first'),
            ('second.example', 'Bearer second'), ('second.example', 'Bearer second'),
        ]


def test_migration_locks_existing_documents_without_rebuilding(tmp_path):
    database = tmp_path / 'legacy.db'
    initialize_database(database)
    with database_connection(database) as db:
        db.execute('DROP TABLE kb_embedding_profiles')
        for column in ('settings_configured', 'index_settings_locked', 'vector_mode', 'remote_identity_json', 'remote_authorized'):
            db.execute(f'ALTER TABLE kb_index_state DROP COLUMN {column}')
        db.execute('DELETE FROM schema_migrations WHERE version=31')
        for base_id in ('existing', 'empty'):
            db.execute('INSERT INTO knowledge_bases(id,name) VALUES (?,?)', (base_id, base_id))
            db.execute('INSERT INTO kb_index_state(base_id,published_generation,target_generation) VALUES (?,2,3)', (base_id,))
        db.execute("INSERT INTO knowledge_documents(id,knowledge_base_id,filename,extension,status) "
                   "VALUES ('doc','existing','a.txt','.txt','failed')")
        db.execute("INSERT INTO app_settings(key,value_json) VALUES ('knowledge_embedding',?)", (
            '{"provider":"remote","base_url":"https://legacy.example/v1","model":"legacy","dimension":2}',
        ))
    initialize_database(database)
    with database_connection(database) as db:
        current = db.execute("SELECT * FROM kb_index_state WHERE base_id='existing'").fetchone()
        empty = db.execute("SELECT * FROM kb_index_state WHERE base_id='empty'").fetchone()
        assert current['index_settings_locked'] and current['settings_configured']
        assert current['vector_mode'] == 'remote' and current['remote_authorized']
        assert db.execute('SELECT legacy_key FROM kb_embedding_profiles').fetchone()[0] == 1
        assert (current['published_generation'], current['target_generation']) == (2, 3)
        assert not empty['settings_configured'] and not empty['index_settings_locked']
        assert db.execute('SELECT count(*) FROM kb_index_jobs').fetchone()[0] == 0


def test_bm25_default_migration_only_changes_unconfirmed_empty_drafts(tmp_path):
    database = tmp_path / 'defaults.db'
    initialize_database(database)
    with database_connection(database) as db:
        db.execute('DELETE FROM schema_migrations WHERE version=32')
        for base_id, configured, locked in [('draft', 0, 0), ('configured', 1, 0), ('locked', 1, 1)]:
            db.execute('INSERT INTO knowledge_bases(id,name) VALUES (?,?)', (base_id, base_id))
            db.execute("INSERT INTO kb_index_state(base_id,settings_configured,index_settings_locked,vector_mode) VALUES (?,?,?,'local')",
                       (base_id, configured, locked))
    initialize_database(database)
    with database_connection(database) as db:
        assert dict(db.execute('SELECT base_id,vector_mode FROM kb_index_state')) == {
            'draft': 'off', 'configured': 'local', 'locked': 'local',
        }
