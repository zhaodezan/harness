import json
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.main import create_app
from tests.test_evaluations import MemorySecrets, wait_report
from tests.test_kb_index_lifecycle import wait_for_index

from backend.app.db import database_connection, initialize_database
from backend.app.evaluation.store import initialize_evaluation_schema


def _seed_library(client, *, remote=False):
    base = client.post('/api/knowledge-bases', json={'name': 'RAG fixture'}).json()['id']
    setup = {'confirm': True}
    if remote:
        setup.update(vector_mode='remote', remote_consent=True, profile_id=client.get('/api/embedding').json()['profile_id'])
    assert client.patch(f'/api/knowledge-bases/{base}/settings', json=setup).status_code == 200
    response = client.post(f'/api/knowledge-bases/{base}/documents', files=[
        ('files', ('reference.txt', b'REF-42 golden detail')), ('files', ('other.txt', b'unrelated sample')),
    ])
    assert response.status_code == 201
    document = response.json()[0]['id']
    wait_for_index(client)
    return base, document


def _save_suite(client, base, doc, **options):
    payload = {'base_id': base, 'name': 'Fixture', 'cases': [{'query': 'REF-42', 'expected_document_ids': [doc]}], **options}
    response = client.post('/api/evaluations/rag-suites', json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _run_suite(client, suite, **options):
    response = client.post('/api/evaluations/runs', json={'kind': 'rag', 'suite_id': suite['id'], **options})
    assert response.status_code == 202, response.text
    return wait_report(client, response.json()['id'])


def test_rag_uses_real_retrieval_and_reports_fallback_without_scoring_it(tmp_path):
    def no_network(_):
        pytest.fail('Local RAG did not need any external requests')

    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', secret_store=MemorySecrets(), http_transport=httpx.MockTransport(no_network))
    with TestClient(app) as client:
        base, doc = _seed_library(client)
        invalid = client.post('/api/evaluations/rag-suites', json={'base_id': base, 'name': 'Invalid', 'cases': [
            {'query': 'REF-42', 'expected_document_ids': ['wrong-library-document']},
        ]})
        assert invalid.status_code == 422
        suite = _save_suite(client, base, doc, top_k=1)
        report = _run_suite(client, suite)
        assert report['status'] == 'completed'
        assert report['snapshot']['cases'][0]['expected_documents'] == [{'document_id': doc, 'filename': 'reference.txt'}]
        lexical, semantic, hybrid = report['results'][0]['modes']
        assert lexical['metrics']['hit'] == lexical['metrics']['recall'] == 1
        assert semantic['status'] == 'unavailable' and semantic['metrics'] is None
        assert hybrid['status'] == 'degraded' and hybrid['effective_mode'] == 'lexical' and hybrid['metrics'] is None
        assert report['rag_summary']['common_count'] == 0
        assert 'golden detail' not in json.dumps(report)
        assert client.get('/api/evaluations/runs?kind=rag').json()[0]['id'] == report['id']
    with TestClient(app) as client:
        assert client.get(f'/api/evaluations/runs/{report["id"]}').json()['rag_summary'] == report['rag_summary']


def test_remote_requires_consent_and_index_change_drops_in_flight_result(tmp_path):
    sent = []
    changed_base = None

    def embed(request):
        assert str(request.url) == 'https://fixture.invalid/v1/embeddings'
        texts = json.loads(request.content)['input']
        sent.extend(texts)
        if changed_base and texts == ['REF-42']:
            with database_connection(app.state.database_path) as db:
                db.execute('UPDATE kb_index_state SET cache_revision=cache_revision+1 WHERE base_id=?', (changed_base,))
        return httpx.Response(200, json={'data': [
            {'index': i, 'embedding': [0, 1] if 'unrelated' in text else [1, 0]} for i, text in enumerate(texts)
        ]})

    app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data', secret_store=MemorySecrets(), http_transport=httpx.MockTransport(embed))
    with TestClient(app) as client:
        assert client.patch('/api/embedding', json={'provider': 'remote', 'base_url': 'https://fixture.invalid/v1',
                                                     'model': 'fixture', 'consent': True}).status_code == 200
        base, doc = _seed_library(client, remote=True)
        full = _save_suite(client, base, doc, top_k=1)
        lexical_only = _save_suite(client, base, doc, modes=['lexical'])
        sent.clear()
        assert client.post('/api/evaluations/runs', json={'kind': 'rag', 'suite_id': full['id']}).status_code == 422
        lexical = _run_suite(client, lexical_only)
        assert lexical['rag_summary']['modes']['lexical']['hit_rate'] == 1
        assert sent == []
        complete = _run_suite(client, full, acknowledged=True)
        assert complete['rag_summary']['common_count'] == 1
        assert all(mode['recall'] == 1 for mode in complete['rag_summary']['modes'].values())
        assert sent == ['REF-42', 'REF-42']
        changed_base = base
        sent.clear()
        changed = _run_suite(client, full, acknowledged=True)
        modes = changed['results'][0]['modes']
        assert [mode['status'] for mode in modes] == ['completed', 'index_changed', 'index_changed']
        assert changed['rag_summary']['common_count'] == 0
        assert sent == ['REF-42']


def test_migration_preserves_existing_reports_and_single_run_slot(tmp_path):
    path = tmp_path / 'app.db'
    initialize_database(path)
    with database_connection(path) as db:
        db.execute('DROP TABLE IF EXISTS rag_evaluation_suites')
        db.execute('DROP TABLE evaluation_suites')
        db.execute('DROP TABLE evaluation_runs')
        db.execute('DELETE FROM schema_migrations WHERE version=30')
        initialize_evaluation_schema(db)
        for rowid, kind in [(3, 'harness'), (8, 'agent')]:
            db.execute("INSERT INTO evaluation_runs(rowid,id,kind,status,snapshot_json) VALUES (?,?,?,'completed',?)",
                       (rowid, kind, kind, json.dumps({'original': kind})))
    initialize_database(path)
    with database_connection(path) as db:
        assert db.execute('SELECT 1 FROM schema_migrations WHERE version=30').fetchone()
        assert [(r['rowid'], r['id'], json.loads(r['snapshot_json'])) for r in db.execute('SELECT rowid,* FROM evaluation_runs ORDER BY rowid')] == [
            (3, 'harness', {'original': 'harness'}), (8, 'agent', {'original': 'agent'}),
        ]
        db.execute("INSERT INTO evaluation_runs(id,kind,status,snapshot_json) VALUES ('rag','rag','queued','{}')")
        with pytest.raises(sqlite3.IntegrityError, match='UNIQUE constraint'):
            db.execute("INSERT INTO evaluation_runs(id,kind,status,snapshot_json) VALUES ('agent-2','agent','running','{}')")


def _group(doc_id, direct=True):
    return {'source': {'document_id': doc_id, 'filename': f'{doc_id}.txt'}, 'segments': [{'direct_hit': direct, 'text': 'must not be persisted'}]}


def test_scores_unique_direct_document_results_and_keeps_valid_zeroes():
    from backend.app.evaluation.rag import score_result

    outcome = score_result('lexical', {'effective_mode': 'lexical', 'status': 'completed', 'groups': [
        _group('X'), _group('neighbor', False), _group('A'), _group('A'),
    ]}, ['A', 'B'])
    assert [doc['document_id'] for doc in outcome['documents']] == ['X', 'A']
    assert outcome['missing_document_ids'] == ['B']
    assert outcome['metrics'] == {'hit': 1, 'recall': .5, 'reciprocal_rank': .5, 'first_rank': 2}
    assert 'must not be persisted' not in json.dumps(outcome)
    empty = score_result('lexical', {'effective_mode': 'lexical', 'status': 'empty', 'groups': []}, ['A'])
    assert empty['metrics'] == {'hit': 0, 'recall': 0, 'reciprocal_rank': 0, 'first_rank': None}
    fallback = score_result('hybrid', {'effective_mode': 'lexical', 'status': 'degraded', 'groups': [_group('A')]}, ['A'])
    assert fallback['metrics'] is None and fallback['effective_mode'] == 'lexical'


def test_summary_locks_comparison_to_common_valid_queries():
    from backend.app.evaluation.rag import summarize

    def result(mode, recall):
        return {'mode': mode, 'duration_ms': 24, 'metrics': None if recall is None else {
            'recall': recall, 'reciprocal_rank': recall, 'hit': int(recall > 0), 'first_rank': None,
        }}
    summary = summarize(['lexical', 'semantic'], [
        {'modes': [result('lexical', .5), result('semantic', 1)]},
        {'modes': [result('lexical', 0), result('semantic', None)]},
    ], total=2)
    assert summary['common_count'] == 1
    assert summary['modes']['lexical']['valid'] == 2
    assert summary['modes']['lexical']['recall'] == .25
    assert summary['modes']['lexical']['median_ms'] == 24
    assert summary['common']['lexical']['recall'] == .5
    assert summary['modes']['semantic']['valid'] == 1
