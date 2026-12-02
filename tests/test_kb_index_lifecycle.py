import asyncio
from threading import Event

import numpy as np
from fastapi.testclient import TestClient

from backend.app.db import database_connection
from backend.app.kb.embedding import EmbeddingUnavailable
from backend.app.kb.indexer import KnowledgeIndexer
from backend.app.kb.storage import queue_job
from backend.app.kb.types import ChunkSettings
from backend.app.main import create_app


def wait_for_index(client):
    client.portal.call(client.app.state.knowledge_indexer.wait_idle)


def test_processing_failure_still_keeps_original(tmp_path):
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data')
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        assert client.patch(f'/api/knowledge-bases/{base}' + '/settings', json={'confirm': True}).status_code == 200
        root = f'/api/knowledge-bases/{base}/documents'
        upload = client.post(root, files={'files': ('broken.pdf', b'not-a-pdf')})
        assert upload.status_code == 201
        doc = upload.json()[0]['id']
        wait_for_index(client)
        document = client.get(root).json()[0]
        assert document['status'] == 'failed'
        assert document['index_progress'] is None
        assert client.get(f'{root}/{doc}/original').content == b'not-a-pdf'


def test_failed_vector_rebuild_retains_previously_searchable_generation(tmp_path):
    import numpy as np
    from backend.app.kb.embedding import EmbeddingUnavailable

    class Embedder:
        space_id = 'stable-space'
        fail = False
        async def encode(self, texts, *, kind):
            if self.fail and kind == 'document':
                raise EmbeddingUnavailable('offline')
            return np.array([[1, 0] for _ in texts])

    embedder = Embedder()
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', knowledge_embedder=embedder)
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        assert client.patch(f'/api/knowledge-bases/{base}' + '/settings', json={'confirm': True, 'vector_mode': 'local'}).status_code == 200
        prefix = f'/api/knowledge-bases/{base}'
        doc = client.post(f'{prefix}/documents', files={'files': ('note.txt', b'one two three four five six seven')}).json()[0]['id']
        wait_for_index(client)
        original = client.get(prefix).json()['active_generation']
        embedder.fail = True
        with database_connection(app.state.database_path) as db:
            db.execute('UPDATE kb_index_state SET target_generation=?,settings_json=? WHERE base_id=?',
                       (original + 1, ChunkSettings(chunk_tokens=4, overlap_tokens=1).model_dump_json(), base))
            queue_job(db, doc, original + 1, 1)
        client.portal.call(app.state.knowledge_indexer.schedule)
        wait_for_index(client)
        assert client.get(prefix).json()['active_generation'] == original
        assert client.get(prefix).json()['rebuilding'] is True
        assert client.post(f'{prefix}/search', json={'query': 'one', 'mode': 'semantic'}).json()['groups']
        embedder.fail = False
        client.post(f'{prefix}/documents/{doc}/retry')
        wait_for_index(client)
        assert client.get(prefix).json()['active_generation'] > original


def test_slow_embeddings_do_not_block_other_document_lexical_index(tmp_path):
    import asyncio
    import numpy as np

    class Embedder:
        space_id = 'slow'
        entered = False
        released = False
        async def encode(self, texts, *, kind):
            if kind == 'document' and not self.released:
                self.entered = True
                while not self.released:
                    await asyncio.sleep(.01)
            return np.array([[1, 0] for _ in texts])

    embedding = Embedder()
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', knowledge_embedder=embedding)
    with TestClient(app) as client:
        root = '/api/knowledge-bases/' + client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        assert client.patch(root + '/settings', json={'confirm': True, 'vector_mode': 'local'}).status_code == 200
        client.post(f'{root}/documents', files={'files': ('a.txt', b'first')})
        async def entered():
            while not embedding.entered:
                await asyncio.sleep(.01)
        client.portal.call(lambda: asyncio.wait_for(entered(), 3))
        try:
            doc = client.post(f'{root}/documents', files={'files': ('b.txt', b'SECOND-42')}).json()[0]['id']
            async def lexical_ready():
                while True:
                    with database_connection(app.state.database_path) as db:
                        if db.execute('SELECT 1 FROM kb_chunks WHERE document_id=?', (doc,)).fetchone():
                            return
                    await asyncio.sleep(.01)
            client.portal.call(lambda: asyncio.wait_for(lexical_ready(), 2))
            assert client.post(f'{root}/search', json={'query': 'SECOND-42', 'mode': 'lexical'}).json()['groups']
        finally:
            embedding.released = True
        wait_for_index(client)


def test_lists_queued_and_running_document_parsing(tmp_path, monkeypatch):
    started, release = Event(), Event()
    prepare = KnowledgeIndexer._prepare

    def pause_first_file(self, doc, settings):
        if doc['filename'] == 'first.txt':
            started.set()
            assert release.wait(10)
        return prepare(self, doc, settings)

    monkeypatch.setattr(KnowledgeIndexer, '_prepare', pause_first_file)
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data')
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        assert client.patch(f'/api/knowledge-bases/{base}' + '/settings', json={'confirm': True}).status_code == 200
        root = f'/api/knowledge-bases/{base}/documents'
        client.post(root, files=[('files', ('first.txt', b'first')), ('files', ('second.txt', b'second'))])
        try:
            assert started.wait(5)
            docs = {doc['filename']: doc for doc in client.get(root).json()}
            assert docs['first.txt']['index_progress'] == {'stage': 'parsing'}
            assert docs['second.txt']['index_progress'] == {'stage': 'queued'}
        finally:
            release.set()
        wait_for_index(client)


def test_vector_progress_counts_only_committed_chunks_until_published(tmp_path):
    started, release = Event(), asyncio.Event()

    class Embedder:
        space_id = 'progress-space'
        batches = 0

        async def encode(self, texts, *, kind):
            self.batches += 1
            if self.batches == 2:
                started.set()
                await release.wait()
            return np.array([[1, 0] for _ in texts])

    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', knowledge_embedder=Embedder())
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        assert client.patch(f'/api/knowledge-bases/{base}' + '/settings', json={'confirm': True, 'vector_mode': 'local'}).status_code == 200
        root = f'/api/knowledge-bases/{base}'
        client.patch(f'{root}/settings', json={'chunk_tokens': 4, 'overlap_tokens': 0})
        client.post(f'{root}/documents', files={'files': ('large.txt', b'one two three four ' * 40)})
        try:
            assert started.wait(5)
            client.post(f'{root}/documents', files={'files': ('small.txt', b'small')})
            async def second_file_queued():
                while True:
                    with database_connection(app.state.database_path) as db:
                        if db.execute("SELECT 1 FROM kb_index_jobs j JOIN knowledge_documents d ON d.id=j.document_id "
                                      "WHERE d.filename='small.txt' AND j.phase='embed' AND j.state='queued'").fetchone():
                            return
                    await asyncio.sleep(.01)
            client.portal.call(lambda: asyncio.wait_for(second_file_queued(), timeout=3))
            docs = {doc['filename']: doc for doc in client.get(f'{root}/documents').json()}
            progress = docs['large.txt']['index_progress']
            assert progress['stage'] == 'vectorizing'
            assert progress['completed_chunks'] == 16
            assert progress['total_chunks'] > 16
            assert docs['large.txt']['search_status'] == 'lexical_only'
            assert docs['small.txt']['index_progress'] == {'stage': 'vector_queued'}
        finally:
            client.portal.call(release.set)
        wait_for_index(client)
        for doc in client.get(f'{root}/documents').json():
            assert doc['index_progress'] is None
            assert doc['search_status'] == 'searchable'


def test_current_index_work_takes_priority_over_a_ready_rebuild(tmp_path):
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data')
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        assert client.patch(f'/api/knowledge-bases/{base}' + '/settings', json={'confirm': True}).status_code == 200
        root = f'/api/knowledge-bases/{base}/documents'
        client.post(root, files={'files': ('note.txt', b'available text')})
        wait_for_index(client)
        with database_connection(app.state.database_path) as db:
            # Simulate a rebuild job finishing before an upload's published-generation job.
            db.execute("UPDATE kb_index_state SET target_generation=2, published_space_id=? WHERE base_id=?",
                       (app.state.knowledge_embedding.space_id, base))
            db.execute("UPDATE kb_chunks SET generation=2")
            db.execute("UPDATE kb_index_jobs SET state='queued' WHERE phase='chunk'")
        doc = client.get(root).json()[0]
        assert doc['search_status'] == 'indexing'
        assert doc['index_progress'] == {'stage': 'queued'}


def test_document_waits_for_vector_publication_while_another_file_is_indexing(tmp_path):
    entered_small, entered_large = Event(), Event()
    release_small, release_large = asyncio.Event(), asyncio.Event()

    class Embedder:
        space_id = 'publication-space'

        async def encode(self, texts, *, kind):
            if texts == ['small']:
                entered_small.set()
                await release_small.wait()
            else:
                entered_large.set()
                await release_large.wait()
            return np.array([[1, 0] for _ in texts])

    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', knowledge_embedder=Embedder())
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        assert client.patch(f'/api/knowledge-bases/{base}' + '/settings', json={'confirm': True, 'vector_mode': 'local'}).status_code == 200
        root = f'/api/knowledge-bases/{base}/documents'
        client.post(root, files={'files': ('small.txt', b'small')})
        try:
            assert entered_small.wait(5)
            client.post(root, files={'files': ('large.txt', b'large')})
            async def both_indexed_lexically():
                while True:
                    with database_connection(app.state.database_path) as db:
                        if db.execute("SELECT count(*) FROM kb_index_jobs WHERE phase='embed'").fetchone()[0] == 2:
                            return
                    await asyncio.sleep(.01)
            client.portal.call(lambda: asyncio.wait_for(both_indexed_lexically(), timeout=3))
            client.portal.call(release_small.set)
            assert entered_large.wait(5)
            docs = {doc['filename']: doc for doc in client.get(root).json()}
            assert docs['small.txt']['search_status'] == 'lexical_only'
            assert docs['small.txt']['index_progress'] == {'stage': 'publishing'}
        finally:
            client.portal.call(release_small.set)
            client.portal.call(release_large.set)
        wait_for_index(client)
        for doc in client.get(root).json():
            assert doc['index_progress'] is None
            assert doc['search_status'] == 'searchable'


def test_vector_failure_finishes_as_lexical_only_without_losing_text(tmp_path):
    class Embedder:
        space_id = 'failure-space'

        async def encode(self, texts, *, kind):
            raise EmbeddingUnavailable('Embedding offline')

    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', knowledge_embedder=Embedder())
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        assert client.patch(f'/api/knowledge-bases/{base}' + '/settings', json={'confirm': True, 'vector_mode': 'local'}).status_code == 200
        root = f'/api/knowledge-bases/{base}/documents'
        client.post(root, files=[('files', ('note.txt', b'usable text')), ('files', ('empty.txt', b'')),
                                 ('files', ('blank.txt', b' \n \t'))])
        wait_for_index(client)
        docs = {doc['filename']: doc for doc in client.get(root).json()}
        note = docs['note.txt']
        assert note['search_status'] == 'lexical_only'
        assert note['index_progress'] is None
        assert note['index_error'] == 'Embedding offline'
        for name in ('empty.txt', 'blank.txt'):
            assert docs[name]['search_status'] == 'no_text'
            assert docs[name]['index_progress'] is None
            assert docs[name]['index_error'] is None


def test_settings_keep_active_generation_for_query_only_changes(tmp_path):
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data')
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        assert client.patch(f'/api/knowledge-bases/{base}' + '/settings', json={'confirm': True}).status_code == 200
        prefix = f'/api/knowledge-bases/{base}'
        upload = client.post(f'{prefix}/documents', files={'files': ('note.txt', b'An exact identifier: LEX-42')})
        doc = upload.json()[0]['id']
        wait_for_index(client)
        original = client.get(prefix).json()['active_generation']
        only_query = client.patch(f'{prefix}/settings', json={'neighbor_blocks': 2})
        assert only_query.json()['rebuild'] is False
        assert client.get(prefix).json()['active_generation'] == original
        new_chunks = client.patch(f'{prefix}/settings', json={'chunk_tokens': 4, 'overlap_tokens': 1})
        assert new_chunks.status_code == 409
        assert client.get(prefix).json()['active_generation'] == original
        assert client.delete(f'{prefix}/documents/{doc}').status_code == 204
        with database_connection(app.state.database_path) as db:
            assert db.execute('SELECT count(*) FROM kb_chunks WHERE document_id=?', (doc,)).fetchone()[0] == 0
