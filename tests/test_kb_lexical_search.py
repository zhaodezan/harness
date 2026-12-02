import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app
from tests.test_kb_index_lifecycle import wait_for_index


def library(client, *documents):
    base = client.post('/api/knowledge-bases', json={'name': 'Lexical ranking'}).json()
    root = f"/api/knowledge-bases/{base['id']}"
    settings = {'confirm': True, 'strategy': 'symbols', 'separators': ['\n']}
    assert client.patch(root + '/settings', json=settings).is_success
    response = client.post(root + '/documents', files=[('files', (name, body.encode())) for name, body in documents])
    assert response.status_code == 201, response.text
    wait_for_index(client)
    return root


def search(client, root, query, mode='lexical'):
    response = client.post(root + '/search', json={'query': query, 'mode': mode, 'limit': 5})
    assert response.is_success, response.text
    return response.json()


def direct_hits(result):
    return [(group['source']['filename'], segment) for group in result['groups']
            for segment in group['segments'] if segment['direct_hit']]


@pytest.mark.parametrize('query', ['电影产业促进法 第五十条', '电影产业促进法 第五十条电影产业促进法 第五十条'])
def test_phrase_inside_chinese_chunk_outranks_many_short_bm25_decoys(tmp_path, query):
    # The decoys are short chunks with nearly all the same bigrams; no legal
    # document metadata or formatting is necessary to find the right passage.
    decoys = ['《电影产业促进法》第五十九条。'] * 24
    answer = '根据《电影产业促进法》第五十条的内容，' + '此处补充适用情况和办理说明。' * 15
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data')
    with TestClient(app) as client:
        root = library(client, ('摘录.txt', '\n'.join([*decoys, answer])))
        before = client.get(root).json()
        for mode in ('lexical', 'hybrid'):
            result = search(client, root, query, mode)
            assert result['effective_mode'] == 'lexical'
            _, first = direct_hits(result)[0]
            assert first['locator']['line'] == 25 and '第五十条的内容' in first['text']
            assert len(direct_hits(result)) <= 5
        assert client.get(root).json() == before


def test_phrase_and_proximity_rank_technical_notes_above_scattered_terms(tmp_path):
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data')
    with TestClient(app) as client:
        root = library(client, ('reversed.txt', 'token access'),
                       ('far.txt', 'access ' + 'the reference section ' * 15 + 'token'),
                       ('near.txt', 'access session token ' + 'extra material ' * 20),
                       ('exact.txt', 'access token ' + 'background material ' * 30))
        hits = direct_hits(search(client, root, 'Access token'))
        assert [name for name, _ in hits][:2] == ['exact.txt', 'near.txt']
        assert {name for name, _ in hits} == {'reversed.txt', 'far.txt', 'near.txt', 'exact.txt'}
        assert direct_hits(search(client, root, 'potato')) == []


def test_normalized_identifier_respects_word_boundaries(tmp_path):
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data')
    with TestClient(app) as client:
        root = library(client, ('match.txt', 'Response was ＥＲＲ－１０１.'),
                       ('longer.txt', 'Response was ERR-1010.'), ('prefix.txt', 'Response was X.ERR-101.'),
                       ('repeated.txt', 'Use AB12AB12.'), ('different.txt', 'Use AB12.'))
        for query in ('err-101', 'ＥＲＲ－１０１'):
            assert [name for name, _ in direct_hits(search(client, root, query))] == ['match.txt']
        assert [name for name, _ in direct_hits(search(client, root, 'AB12AB12'))] == ['repeated.txt']


def test_filename_only_recall_adds_at_most_one_chunk_and_keeps_body_results(tmp_path):
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data')
    with TestClient(app) as client:
        root = library(client, ('Quarterly Checklist.txt', 'prepare supplies\ncall customer\napply labels'),
                       ('notes.txt', 'Use the quarterly checklist before closing the work order.'),
                       ('checklist draft.txt', 'A separate checklist for weekly use.'))
        hits = direct_hits(search(client, root, 'quarterly checklist'))
        assert [name for name, _ in hits] == ['notes.txt', 'Quarterly Checklist.txt', 'checklist draft.txt']


def test_general_lexical_ranking_reuses_hybrid_lexical_branch(tmp_path):
    from tests.test_kb_retrieval import ToyEmbedding

    encoder = ToyEmbedding()
    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', knowledge_embedder=encoder)
    with TestClient(app) as client:
        root = library(client, ('ＡＸ－３ .txt', 'Unrelated content'))
        # The other integration tests cover RRF with a ready encoder; the same
        # lexical results must be used when hybrid degrades with no vector space.
        result = search(client, root, 'AX-3', 'hybrid')
        assert result['status'] == 'degraded'
        assert [name for name, _ in direct_hits(result)] == ['ＡＸ－３ .txt']
        assert encoder.queries == []
