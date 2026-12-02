import json
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO

import httpx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

from backend.app.db import database_connection
from backend.app.kb.chunking import make_chunks
from backend.app.kb.tokenizer import token_offsets
from backend.app.kb.types import ChunkSettings
from backend.app.knowledge_documents import extract_document
from backend.app.main import create_app
from backend.app.routes import knowledge_bases
from tests.test_kb_index_lifecycle import wait_for_index


CHUNKS = {'strategy': 'fixed', 'chunk_tokens': 12, 'overlap_tokens': 3, 'separators': []}
TEXT = ('第一行：分块预览应该与正式索引一致。\nAnother line about real token counts and overlap.\n' * 12).encode()


@pytest.fixture
def library(tmp_path):
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data')
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Preview'}).json()
        yield client, f"/api/knowledge-bases/{base['id']}", app


def preview(client, root, name, data, chunks=CHUNKS):
    return client.post(root + '/documents/chunk-preview', files={'file': (name, data)},
                       data={'chunk_settings': json.dumps(chunks)})


def test_previews_real_chunks_without_persisting_or_indexing(library, monkeypatch):
    client, root, app = library
    def not_called(*args, **kwargs):
        pytest.fail('Preview must not resolve an embedding or schedule indexing')
    monkeypatch.setattr(app.state.knowledge_embedding, 'binding', not_called)
    monkeypatch.setattr(app.state.knowledge_indexer, 'schedule', not_called)
    before = client.get(root).json()
    result = preview(client, root, 'sample.txt', TEXT)
    assert result.status_code == 200, result.text
    data = result.json()
    source = extract_document('sample.txt', TEXT)
    expected = make_chunks(source, ChunkSettings(**CHUNKS), token_offsets)
    assert data['filename'] == 'sample.txt' and data['has_more'] and len(data['chunks']) == 8
    for i, actual in enumerate(data['chunks']):
        chunk = expected[i]
        overlap = source.text[chunk.start:expected[i - 1].end] if i else ''
        assert actual == {'ordinal': i, 'locator': chunk.locator, 'token_count': len(token_offsets(chunk.body)),
                          'overlap_text': overlap, 'text': chunk.body[len(overlap):], 'text_truncated': False}
    assert any(chunk['overlap_text'] for chunk in data['chunks'])
    assert client.get(root).json() == before
    assert not (app.state.data_dir / 'knowledge-bases').exists()
    with database_connection(app.state.database_path) as db:
        for table in ('knowledge_documents', 'kb_index_jobs', 'kb_chunks', 'kb_vectors'):
            assert db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0


def test_symbol_boundaries_can_have_no_overlap(library):
    client, root, _ = library
    result = preview(client, root, 'symbols.txt', b'One.---Two.---Three.',
                     {**CHUNKS, 'strategy': 'symbols', 'separators': ['---']})
    assert result.status_code == 200, result.text
    assert [row['text'] for row in result.json()['chunks']] == ['One.---', 'Two.---', 'Three.']
    assert all(not row['overlap_text'] for row in result.json()['chunks'])


def test_preview_reports_no_text_on_a_pdf_page(library):
    client, root, _ = library
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    data = BytesIO()
    writer.write(data)
    assert preview(client, root, 'scan.pdf', data.getvalue()).json() == {
        'filename': 'scan.pdf', 'unsearchable_pages': 1, 'has_more': False, 'chunks': [],
    }
    assert preview(client, root, 'blank.txt', b' \n  ').json()['chunks'] == []


def test_preview_truncates_display_but_counts_the_full_chunk(library):
    client, root, _ = library
    body = 'word ' * 1400
    result = preview(client, root, 'long.txt', body.encode(), {**CHUNKS, 'chunk_tokens': 8192})
    assert result.status_code == 200, result.text
    data = result.json()
    assert not data['has_more']
    chunk, = data['chunks']
    assert chunk['text_truncated'] and chunk['text'] == body[:6000]
    assert chunk['token_count'] == len(token_offsets(body))


@pytest.mark.parametrize('name,data,chunks', [
    ('sample.txt', TEXT, {**CHUNKS, 'overlap_tokens': CHUNKS['chunk_tokens']}),
    ('sample.txt', TEXT, {**CHUNKS, 'neighbor_blocks': 2}),
    ('sample.exe', TEXT, CHUNKS),
    ('sample.pdf', b'not a PDF', CHUNKS),
])
def test_preview_rejects_invalid_input(library, name, data, chunks):
    client, root, _ = library
    assert preview(client, root, name, data, chunks).status_code == 422


def first_import(client, root, files, settings=None):
    return client.post(root + '/documents/first-import', files=[('files', item) for item in files],
                       data={'index_settings': json.dumps({'vector_mode': 'off', **CHUNKS} if settings is None else settings)})


def test_first_batch_locks_settings_and_uses_the_previewed_chunks(library):
    client, root, app = library
    shown = preview(client, root, 'sample.txt', TEXT).json()['chunks']
    result = first_import(client, root, [('sample.txt', TEXT), ('other.txt', b'second document')])
    assert result.status_code == 200, result.text
    payload = result.json()
    assert not payload['failures'] and len(payload['documents']) == 2
    state = client.get(root).json()
    assert state['settings_configured'] and state['index_settings_locked']
    assert state['search_modes'] == ['lexical']
    assert {key: state['settings'][key] for key in CHUNKS} == CHUNKS
    wait_for_index(client)
    final = client.post(root + '/search', json={'query': 'Another line'}).json()
    assert final['effective_mode'] == 'lexical' and final['groups']
    with database_connection(app.state.database_path) as db:
        chunks = db.execute('SELECT ordinal,body,locator_json FROM kb_chunks WHERE document_id=? ORDER BY ordinal',
                            (payload['documents'][0]['id'],)).fetchall()
        assert db.execute("SELECT count(*) FROM kb_index_jobs WHERE phase='embed'").fetchone()[0] == 0
    assert len(chunks) > len(shown)
    for actual, expected in zip(chunks, shown):
        assert (actual['ordinal'], actual['body'], json.loads(actual['locator_json'])) == (
            expected['ordinal'], expected['overlap_text'] + expected['text'], expected['locator'])
    for doc in payload['documents']:
        assert client.delete(root + '/documents/' + doc['id']).status_code == 204
    assert client.get(root).json()['index_settings_locked']
    assert first_import(client, root, [('late.txt', TEXT)]).status_code == 409
    assert preview(client, root, 'late.txt', TEXT).status_code == 409
    assert client.post(root + '/documents', files={'files': ('late.txt', TEXT)}).status_code == 201


def test_first_import_rejects_invalid_settings_before_saving(library):
    client, root, app = library
    settings = {'vector_mode': 'off', **CHUNKS, 'neighbor_blocks': 2}
    assert first_import(client, root, [('sample.txt', TEXT)], settings).status_code == 422
    assert not (app.state.data_dir / 'knowledge-bases').exists()
    assert not client.get(root).json()['settings_configured']


def test_all_failed_files_leave_previously_saved_settings_unmodified(library, monkeypatch):
    client, root, _ = library
    assert client.patch(root + '/settings', json={'confirm': True, 'chunk_tokens': 128, 'neighbor_blocks': 2}).is_success
    before = client.get(root).json()

    def fail_save(*args):
        raise OSError('unavailable drive')

    monkeypatch.setattr(knowledge_bases, 'save_original', fail_save)
    result = first_import(client, root, [('bad.exe', TEXT), ('valid.txt', TEXT)])
    assert result.status_code == 200, result.text
    assert result.json()['documents'] == []
    assert [(f['index'], f['filename']) for f in result.json()['failures']] == [(0, 'bad.exe'), (1, 'valid.txt')]
    assert client.get(root).json() == before and not before['index_settings_locked']


def test_later_success_locks_configuration_after_earlier_file_failures(library, monkeypatch):
    client, root, app = library
    save_original = knowledge_bases.save_original

    def save(data_dir, base_id, name, data):
        if data == b'failed write':
            raise OSError('unavailable drive')
        return save_original(data_dir, base_id, name, data)

    monkeypatch.setattr(knowledge_bases, 'save_original', save)
    result = first_import(client, root, [('first.txt', b'failed write'), ('second.txt', TEXT), ('last.exe', TEXT)])
    assert result.status_code == 200, result.text
    assert [doc['filename'] for doc in result.json()['documents']] == ['second.txt']
    assert [failure['index'] for failure in result.json()['failures']] == [0, 2]
    assert client.get(root).json()['index_settings_locked']
    wait_for_index(client)
    with database_connection(app.state.database_path) as db:
        assert db.execute('SELECT count(*) FROM kb_index_jobs').fetchone()[0] == 1


def test_first_import_competitors_cannot_mix_settings_or_upload_into_the_winner(library):
    client, root, _ = library

    def submit(size):
        return first_import(client, root, [(f'{size}.txt', TEXT)], {**CHUNKS, 'vector_mode': 'off', 'chunk_tokens': size})

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(zip((20, 40), executor.map(submit, (20, 40))))
    assert sorted(result.status_code for _, result in results) == [200, 409]
    winner = next(size for size, result in results if result.is_success)
    loser = next(result for _, result in results if not result.is_success)
    assert loser.headers['X-Harness-Error'] == 'knowledge_index_already_locked'
    assert client.get(root).json()['settings']['chunk_tokens'] == winner
    assert [doc['filename'] for doc in client.get(root + '/documents').json()] == [f'{winner}.txt']


def test_first_remote_import_requires_the_intended_profile_and_consent(tmp_path):
    calls = []

    class Secrets:
        def __init__(self): self.values = {}
        def get(self, key): return self.values.get(key)
        def set(self, key, value): self.values[key] = value
        def delete(self, key): self.values.pop(key, None)

    def handler(request):
        inputs = json.loads(request.content)['input']
        calls.append((request.url.host, inputs))
        return httpx.Response(200, json={'data': [{'index': i, 'embedding': [1, 0]} for i in range(len(inputs))]})

    app = create_app(tmp_path / 'db', data_dir=tmp_path / 'data', http_transport=httpx.MockTransport(handler), secret_store=Secrets())
    with TestClient(app) as client:
        def remote(host):
            result = client.patch('/api/embedding', json={'provider': 'remote', 'base_url': f'https://{host}/v1',
                                                           'model': 'embed', 'api_key': 'test-key', 'consent': True})
            assert result.is_success, result.text
            return result.json()['profile_id']

        base = client.post('/api/knowledge-bases', json={'name': 'Remote'}).json()
        root = '/api/knowledge-bases/' + base['id']
        old = remote('old.example')
        current = remote('current.example')
        calls.clear()
        settings = {**CHUNKS, 'vector_mode': 'remote', 'profile_id': current}
        assert preview(client, root, 'remote.txt', TEXT).is_success
        assert first_import(client, root, [('remote.txt', TEXT)], settings).status_code == 422
        assert first_import(client, root, [('remote.txt', TEXT)], {**settings, 'profile_id': old, 'remote_consent': True}).status_code == 409
        assert not calls and not (app.state.data_dir / 'knowledge-bases').exists()
        assert not client.get(root).json()['index_settings_locked']
        result = first_import(client, root, [('remote.txt', b'fixture')], {**settings, 'remote_consent': True})
        assert result.is_success and result.json()['documents']
        wait_for_index(client)
        assert calls == [('current.example', ['fixture'])]
