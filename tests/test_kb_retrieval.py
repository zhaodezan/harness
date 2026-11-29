import numpy as np
from fastapi.testclient import TestClient

from backend.app.kb.retrieval import neighbor_range, reciprocal_ranking
from backend.app.main import create_app
from tests.test_kb_index_lifecycle import wait_for_index


class ToyEmbedding:
    space_id = 'fixture-space'

    def __init__(self):
        self.queries = []
        self.fail = False

    async def encode(self, texts, *, kind):
        if kind == 'query':
            self.queries.extend(texts)
            if self.fail:
                from backend.app.kb.embedding import EmbeddingUnavailable
                raise EmbeddingUnavailable('offline')
            return np.array([[1, 0]])
        return np.array([[1, 0] if 'semantic' in text else [0, 1] for text in texts])


def test_rank_fusion_and_neighbor_bounds():
    assert reciprocal_ranking(['a', 'b'], ['c', 'b'], 50) == ['b', 'a', 'c']
    assert list(neighbor_range(7, 10, 0)) == [7]
    assert list(neighbor_range(7, 10, 2)) == [5, 6, 7, 8, 9]
    assert list(neighbor_range(0, 3, 2)) == [0, 1, 2]


def test_neighbor_expansion_keeps_document_boundary_and_deduplicates(tmp_path):
    from backend.app.db import database_connection
    from backend.app.kb.retrieval import _budgeted_groups
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data')
    with TestClient(app) as client:
        kb = client.post('/api/knowledge-bases', json={'name': 'Neighbors'}).json()['id']
        root = f'/api/knowledge-bases/{kb}'
        client.patch(f'{root}/settings', json={'chunk_tokens': 3, 'overlap_tokens': 1, 'neighbor_blocks': 2})
        client.post(f'{root}/documents', files={'files': ('note.txt', b'one two three four five six seven eight nine ten eleven twelve')})
        wait_for_index(client)
        with database_connection(app.state.database_path) as db:
            rows = db.execute('SELECT c.*,d.filename,d.stored_path,d.knowledge_base_id FROM kb_chunks c JOIN knowledge_documents d ON d.id=c.document_id ORDER BY ordinal').fetchall()
        group = _budgeted_groups(rows, [rows[2]['id']], [], [], 2, 12000, app.state.data_dir)[0]
        assert [p['ordinal'] for p in group['segments']] == [0, 1, 2, 3, 4]
        assert sum(p['direct_hit'] for p in group['segments']) == 1
        assert ''.join(p['text'] for p in group['segments']) == 'one two three four five six seven eight nine ten eleven'


def test_mode_controls_retrieval_and_failure_does_not_fake_semantic_results(tmp_path):
    encoder = ToyEmbedding()
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', knowledge_embedder=encoder)
    with TestClient(app) as client:
        base = client.post('/api/knowledge-bases', json={'name': 'Matches'}).json()['id']
        root = f'/api/knowledge-bases/{base}'
        upload = client.post(f'{root}/documents', files=[('files', ('kw.txt', b'Contains ERR-101')),
                                                        ('files', ('meaning.txt', b'Related semantic document'))])
        wait_for_index(client)

        def search(mode):
            return client.post(f'{root}/search', json={'query': 'ERR-101', 'mode': mode}).json()

        lexical = search('lexical')
        assert lexical['effective_mode'] == 'lexical'
        assert [g['source']['filename'] for g in lexical['groups']] == ['kw.txt']
        assert encoder.queries == []
        semantic = search('semantic')
        assert semantic['effective_mode'] == 'semantic'
        assert semantic['groups'][0]['source']['filename'] == 'meaning.txt'
        assert all(s['lexical_rank'] is None for g in semantic['groups'] for s in g['segments'])
        hybrid = search('hybrid')
        assert hybrid['effective_mode'] == 'hybrid'
        assert {g['source']['filename'] for g in hybrid['groups']} == {'kw.txt', 'meaning.txt'}
        semantic_id = upload.json()[1]['id']
        client.delete(f'{root}/documents/{semantic_id}')
        assert [g['source']['filename'] for g in search('semantic')['groups']] == ['kw.txt']
        encoder.fail = True
        unavailable = search('semantic')
        assert unavailable['status'] == 'unavailable' and unavailable['effective_mode'] is None
        assert unavailable['groups'] == []
        fallback = search('hybrid')
        assert fallback['status'] == 'degraded' and fallback['effective_mode'] == 'lexical'
