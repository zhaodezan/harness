"""Document-level grading of the production knowledge search results."""
import asyncio
import hashlib
import json
from statistics import mean, median
from time import perf_counter

from fastapi import HTTPException

from backend.app.db import database_connection
from backend.app.kb.retrieval import UnknownKnowledgeBase
from backend.app.kb.storage import get_state

MODE_TIMEOUT = 27


def capture_corpus(db, base_id):
    base = db.execute('SELECT name FROM knowledge_bases WHERE id=?', (base_id,)).fetchone()
    index = get_state(db, base_id)
    if base is None or index is None:
        raise HTTPException(404, '知识库不存在')
    documents = [tuple(row) for row in db.execute('''SELECT id,filename,content_revision,published_revision,status
        FROM knowledge_documents WHERE knowledge_base_id=? ORDER BY id''', (base_id,))]
    index_info = {key: index[key] for key in ('cache_revision', 'published_generation', 'target_generation', 'published_space_id', 'vector_mode', 'remote_authorized')}
    settings = json.loads(index['settings_json'])
    signature = hashlib.sha256(json.dumps([index_info, settings, documents], sort_keys=True).encode()).hexdigest()
    return ({'base_name': base['name'], 'corpus_signature': signature, 'index': index_info, 'retrieval_settings': settings},
            {doc[0]: doc[1] for doc in documents})


def snapshot_cases(cases, documents):
    labeled = []
    for i, case in enumerate(cases, 1):
        ids = case['expected_document_ids']
        if any(doc_id not in documents for doc_id in ids):
            raise HTTPException(422, f'第 {i} 条查询标注的文档已删除或不属于所选知识库')
        labeled.append({**case, 'id': f'rag-{i}', 'name': f'查询 {i}',
                        'expected_documents': [{'document_id': doc, 'filename': documents[doc]} for doc in ids]})
    return labeled


def _still_current(state, snapshot, mode):
    with database_connection(state.database_path) as db:
        db.execute('BEGIN')
        try:
            corpus, _ = capture_corpus(db, snapshot['base_id'])
            space = state.knowledge_embedding.binding(db, get_state(db, snapshot['base_id'])).space_id
        except HTTPException:
            return False
    return (corpus['corpus_signature'] == snapshot['corpus_signature']
            and (mode == 'lexical' or space == snapshot['embedding_space']))


def _unscored(mode, status, reason):
    return {'mode': mode, 'effective_mode': None, 'status': status, 'reason': reason,
            'documents': [], 'missing_document_ids': [], 'metrics': None}


def _changed(mode):
    return _unscored(mode, 'index_changed', '知识库、索引或 Embedding 设置已变更；请在索引稳定后重新运行。')


async def _run_mode(state, snapshot, case, mode):
    if not _still_current(state, snapshot, mode):
        return _changed(mode)
    try:
        async with asyncio.timeout(MODE_TIMEOUT):
            result = await state.knowledge_search.search(base_id=snapshot['base_id'], query=case['query'],
                                                         mode=mode, limit=snapshot['top_k'])
    except UnknownKnowledgeBase:
        return _changed(mode)
    except TimeoutError:
        return _unscored(mode, 'timeout', '检索超时')
    except Exception:
        return _unscored(mode, 'error', '检索出错，请检查索引和 Embedding 设置')
    if not _still_current(state, snapshot, mode):
        return _changed(mode)
    return score_result(mode, result, case['expected_document_ids'])


async def run_rag_case(state, snapshot, case):
    modes = []
    for mode in snapshot['modes']:
        started = perf_counter()
        result = await _run_mode(state, snapshot, case, mode)
        modes.append({**result, 'duration_ms': round((perf_counter() - started) * 1000, 2)})
    valid = [entry['metrics'] for entry in modes if entry['metrics'] is not None]
    status = ('passed' if any(row['hit'] for row in valid) else 'failed') if valid else 'blocked'
    return {'status': status, 'modes': modes}



def score_result(mode, result, expected_ids):
    seen = set()
    documents = []
    for group in result['groups']:
        source = group['source']
        document_id = source['document_id']
        if document_id not in seen and any(segment['direct_hit'] for segment in group['segments']):
            seen.add(document_id)
            documents.append({'document_id': document_id, 'filename': source['filename'], 'rank': len(documents) + 1})
    effective = result['effective_mode']
    status = result['status']
    outcome = {'mode': mode, 'effective_mode': effective, 'status': status, 'reason': result.get('reason'),
               'documents': documents, 'missing_document_ids': [], 'metrics': None}
    if effective != mode or status not in {'completed', 'empty'}:
        return outcome
    expected = set(expected_ids)
    missing = [item for item in expected_ids if item not in seen]
    first_rank = next((doc['rank'] for doc in documents if doc['document_id'] in expected), None)
    return {**outcome, 'missing_document_ids': missing, 'metrics': {
        'hit': int(first_rank is not None), 'recall': len(seen & expected) / len(expected),
        'reciprocal_rank': 1 / first_rank if first_rank else 0, 'first_rank': first_rank,
    }}


def _aggregate(rows, total):
    valid = [row for row in rows if row['metrics'] is not None]
    if not valid:
        return {'valid': 0, 'total': total, 'hit_rate': None, 'recall': None, 'mrr': None, 'median_ms': None}
    return {'valid': len(valid), 'total': total, 'hit_rate': mean(row['metrics']['hit'] for row in valid),
            'recall': mean(row['metrics']['recall'] for row in valid),
            'mrr': mean(row['metrics']['reciprocal_rank'] for row in valid),
            'median_ms': median(row['duration_ms'] for row in valid)}


def summarize(modes, results, *, total):
    by_case = [{entry['mode']: entry for entry in case.get('modes', [])} for case in results]
    common = [row for row in by_case if all(mode in row and row[mode]['metrics'] is not None for mode in modes)]
    return {'modes': {mode: _aggregate([row[mode] for row in by_case if mode in row], total) for mode in modes},
            'common_count': len(common),
            'common': {mode: _aggregate([row[mode] for row in common], len(common)) for mode in modes}}
