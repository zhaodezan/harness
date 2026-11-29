from fastapi.testclient import TestClient

from backend.app.db import database_connection
from backend.app.main import create_app


def wait_for_index(client):
    client.portal.call(client.app.state.knowledge_indexer.wait_idle)


def test_processing_failure_still_keeps_original(tmp_path):
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data')
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        root = f'/api/knowledge-bases/{base}/documents'
        upload = client.post(root, files={'files': ('broken.pdf', b'not-a-pdf')})
        assert upload.status_code == 201
        doc = upload.json()[0]['id']
        wait_for_index(client)
        assert client.get(root).json()[0]['status'] == 'failed'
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
        prefix = f'/api/knowledge-bases/{base}'
        doc = client.post(f'{prefix}/documents', files={'files': ('note.txt', b'one two three four five six seven')}).json()[0]['id']
        wait_for_index(client)
        original = client.get(prefix).json()['active_generation']
        embedder.fail = True
        client.patch(f'{prefix}/settings', json={'chunk_tokens': 4, 'overlap_tokens': 1})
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


def test_settings_keep_active_generation_for_query_only_changes(tmp_path):
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data')
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Docs'}).json()['id']
        prefix = f'/api/knowledge-bases/{base}'
        upload = client.post(f'{prefix}/documents', files={'files': ('note.txt', b'An exact identifier: LEX-42')})
        doc = upload.json()[0]['id']
        wait_for_index(client)
        original = client.get(prefix).json()['active_generation']
        only_query = client.patch(f'{prefix}/settings', json={'neighbor_blocks': 2})
        assert only_query.json()['rebuild'] is False
        assert client.get(prefix).json()['active_generation'] == original
        new_chunks = client.patch(f'{prefix}/settings', json={'chunk_tokens': 4, 'overlap_tokens': 1})
        assert new_chunks.json()['rebuild'] is True
        wait_for_index(client)
        assert client.get(prefix).json()['active_generation'] > original
        assert client.delete(f'{prefix}/documents/{doc}').status_code == 204
        with database_connection(app.state.database_path) as db:
            assert db.execute('SELECT count(*) FROM kb_chunks WHERE document_id=?', (doc,)).fetchone()[0] == 0
