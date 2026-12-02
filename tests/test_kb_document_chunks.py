import json

import pytest
from fastapi.testclient import TestClient

from backend.app.db import database_connection
from backend.app.kb.storage import publish_generation
from backend.app.kb.tokenizer import token_offsets
from backend.app.main import create_app
from tests.test_kb_index_lifecycle import wait_for_index


TEXT = ('第一行：索引里的分块来自已保存的文档。\nA second line with stored searchable text.\n' * 16).encode()


@pytest.fixture
def library(tmp_path):
    app = create_app(tmp_path / 'db', data_dir=tmp_path / 'data')
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Indexed chunks'}).json()
        root = f"/api/knowledge-bases/{base['id']}"
        assert client.patch(root + '/settings', json={'confirm': True, 'chunk_tokens': 12, 'overlap_tokens': 3}).is_success
        yield app, client, base['id'], root


def upload(client, root, data=TEXT):
    result = client.post(root + '/documents', files={'files': ('sample.txt', data)})
    assert result.status_code == 201, result.text
    wait_for_index(client)
    return result.json()[0]['id']


def test_reads_published_chunks_and_metadata_across_pages(library, monkeypatch):
    app, client, _, root = library
    doc_id = upload(client, root)
    with database_connection(app.state.database_path) as db:
        rows = db.execute('SELECT * FROM kb_chunks WHERE document_id=? ORDER BY ordinal', (doc_id,)).fetchall()

    def not_called(*args, **kwargs):
        pytest.fail('Viewing published chunks must not resolve Embedding or re-read the source')

    monkeypatch.setattr(app.state.knowledge_embedding, 'binding', not_called)
    monkeypatch.setattr(app.state.knowledge_indexer, '_source', not_called)
    path = f'{root}/documents/{doc_id}/chunks'
    response = client.get(path, params={'page': 1})
    assert response.status_code == 200, response.text
    assert response.headers['Cache-Control'] == 'no-store'
    first = response.json()
    assert first['total_chunks'] == len(rows) > 10
    assert first['page'] == 1 and first['page_size'] == len(first['chunks']) == 10
    document = first['document']
    assert document['filename'] == 'sample.txt' and document['extension'] == '.txt'
    assert document['size_bytes'] == len(TEXT) and document['char_count'] == len(TEXT.decode())
    assert document['original_available'] and document['created_at'] and document['updated_at']
    assert 'stored_path' not in document and 'extracted_text' not in document
    assert first['chunk_settings'] == {'strategy': 'fixed', 'chunk_tokens': 12, 'overlap_tokens': 3, 'separators': []}
    second = client.get(path, params={'page': 2, 'snapshot': first['snapshot']}).json()
    assert second['snapshot'] == first['snapshot']
    assert second['chunks'][0]['overlap_text']
    for i, chunk in enumerate(first['chunks'] + second['chunks']):
        row = rows[i]
        overlap = max(0, min(rows[i - 1]['end_offset'], row['end_offset']) - row['start_offset']) if i else 0
        assert chunk == {'id': row['id'], 'ordinal': i, 'locator': json.loads(row['locator_json']),
                         'start_offset': row['start_offset'], 'end_offset': row['end_offset'],
                         'token_count': len(token_offsets(row['body'])),
                         'overlap_text': row['body'][:overlap], 'text': row['body'][overlap:]}
    last = client.get(path, params={'page': (len(rows) + 9) // 10, 'snapshot': first['snapshot']}).json()
    assert last['chunks'][-1]['ordinal'] == len(rows) - 1
    assert client.get(path, params={'page': last['page'] + 1}).status_code == 422
    assert client.get(path, params={'page': 0}).status_code == 422


def test_enforces_document_scope_and_rejects_files_without_chunks(library):
    _, client, _, root = library
    doc_id = upload(client, root, b' \n ')
    path = f'{root}/documents/{doc_id}/chunks'
    assert client.get(path).status_code == 409
    other = client.post('/api/knowledge-bases', json={'name': 'Other'}).json()['id']
    assert client.get(path.replace(root, f'/api/knowledge-bases/{other}')).status_code == 404
    assert client.get(f'{root}/documents/missing/chunks').status_code == 404


def test_ignores_unpublished_generation_and_rejects_an_expired_snapshot(library):
    app, client, base_id, root = library
    doc_id = upload(client, root)
    path = f'{root}/documents/{doc_id}/chunks'
    before = client.get(path).json()
    with database_connection(app.state.database_path) as db:
        new_settings = json.dumps({'chunk_tokens': 48, 'overlap_tokens': 2})
        db.execute('UPDATE kb_index_state SET target_generation=2,settings_json=? WHERE base_id=?', (new_settings, base_id))
        db.execute('''INSERT INTO kb_chunks SELECT 'new',document_id,2,document_revision,0,0,10,
                      'new chunks',locator_json,terms_json,term_count FROM kb_chunks WHERE document_id=? AND ordinal=0''', (doc_id,))
    in_progress = client.get(path).json()
    assert in_progress == before
    with database_connection(app.state.database_path) as db:
        publish_generation(db, base_id)
    expired = client.get(path, params={'page': 2, 'snapshot': before['snapshot']})
    assert expired.status_code == 409 and expired.headers['X-Harness-Error'] == 'knowledge_document_index_changed'
    after = client.get(path).json()
    assert after['snapshot'] != before['snapshot']
    assert after['chunks'][0]['text'] == 'new chunks'
    assert after['chunk_settings']['chunk_tokens'] == 48


def test_replacement_invalidates_snapshot_and_old_chunks_are_not_visible(library):
    _, client, _, root = library
    document = f'{root}/documents/{upload(client, root)}'
    path = document + '/chunks'
    original = client.get(path).json()
    assert client.put(document, files={'file': ('updated.txt', b'Replacement content')}).is_success
    wait_for_index(client)
    expired = client.get(path, params={'snapshot': original['snapshot']})
    assert expired.status_code == 409 and expired.headers['X-Harness-Error'] == 'knowledge_document_index_changed'
    current = client.get(path).json()
    assert current['document']['filename'] == 'updated.txt' and current['document']['content_revision'] == 2
    assert current['total_chunks'] == 1 and current['chunks'][0]['text'] == 'Replacement content'
