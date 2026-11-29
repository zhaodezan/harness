import asyncio
import json
import math
from collections import Counter, OrderedDict, defaultdict

import numpy as np

from backend.app.db import database_connection
from backend.app.kb.chunking import lexical_terms
from backend.app.kb.embedding import EmbeddingUnavailable
from backend.app.kb.storage import get_state, original_path
from backend.app.kb.types import ChunkSettings

_TOP_K = 20
_CONTEXT = 12000


class UnknownKnowledgeBase(LookupError):
    pass


def reciprocal_ranking(lexical, semantic, lexical_weight):
    scores = defaultdict(float)
    for ranks, weight in ((lexical, lexical_weight), (semantic, 100 - lexical_weight)):
        for rank, chunk_id in enumerate(dict.fromkeys(ranks), 1):
            scores[chunk_id] += weight / (60 + rank)
    return sorted(scores, key=lambda i: (-scores[i], i))


def neighbor_range(ordinal: int, count: int, each_side: int) -> range:
    return range(max(0, ordinal - each_side), min(count, ordinal + each_side + 1))


def _bm25(rows, query):
    terms = set(lexical_terms(query))
    if not rows or not terms:
        return []
    average = sum(row['term_count'] for row in rows) / len(rows) or 1
    indexed = [(row, {term: count for term, count in json.loads(row['terms_json']).items() if term in terms}) for row in rows]
    df = Counter(term for _, matches in indexed for term in matches)
    idf = {term: math.log1p((len(rows) - count + .5) / (count + .5)) for term, count in df.items()}
    scores = []
    for row, matches in indexed:
        denominator = 1.5 * (.25 + .75 * row['term_count'] / average)
        score = sum(idf[term] * count * 2.5 / (count + denominator) for term, count in matches.items())
        if score > 0:
            scores.append((score, row['id']))
    return [i for _, i in sorted(scores, key=lambda item: (-item[0], item[1]))[:_TOP_K]]


def _budgeted_groups(rows, direct, lexical, semantic, neighbors, max_chars, data_dir):
    by_doc = defaultdict(list)
    by_id = {}
    for row in rows:
        by_doc[row['document_id']].append(row)
        by_id[row['id']] = row
    lex_rank = {i: rank for rank, i in enumerate(lexical, 1)}
    sem_rank = {i: rank for rank, i in enumerate(semantic, 1)}
    used = defaultdict(list)
    pieces = defaultdict(list)
    remaining = max_chars

    def add(row, direct_hit):
        nonlocal remaining
        if remaining <= 0:
            return
        doc = row['document_id']
        start, stop = row['start_offset'], row['end_offset']
        uncovered = [(start, stop)]
        for a, b in used[doc]:
            uncovered = [piece for x, y in uncovered for piece in (
                [(x, y)] if b <= x or y <= a else [(l, r) for l, r in ((x, min(y, a)), (max(x, b), y)) if l < r])]
        if direct_hit and not uncovered:
            # A higher-ranked overlapping window may already cover every character.
            # Keep this hit's rank and source coordinates without repeating its text.
            pieces[doc].append((start, start, row, True, ''))
        for a, b in uncovered:
            end = min(b, a + remaining)
            if end <= a:
                break
            pieces[doc].append((a, end, row, direct_hit, row['body'][a-start:end-start]))
            used[doc].append((a, end))
            remaining -= end - a

    for i in direct:
        add(by_id[i], True)
    for distance in range(1, neighbors + 1):
        if remaining <= 0:
            break
        for i in direct:
            row = by_id[i]
            siblings = by_doc[row['document_id']]
            for ordinal in (row['ordinal'] - distance, row['ordinal'] + distance):
                if 0 <= ordinal < len(siblings):
                    add(siblings[ordinal], False)

    groups = []
    for doc, segments in pieces.items():
        ordered = sorted(segments, key=lambda item: item[0])
        # Non-contiguous windows in the same file need distinct references.
        windows = []
        for segment in ordered:
            if not windows or segment[2]['ordinal'] > windows[-1][-1][2]['ordinal'] + 1:
                windows.append([])
            windows[-1].append(segment)
        for window in windows:
            hits = [item[2] for item in window if item[3]]
            if not hits:
                continue
            row = min(hits, key=lambda item: direct.index(item['id']))
            path = original_path(data_dir, row['knowledge_base_id'], row['stored_path'])
            source = {key: row[key] for key in ('knowledge_base_id', 'document_id', 'document_revision', 'filename')}
            locator = json.loads(row['locator_json'])
            source.update(base_id=source.pop('knowledge_base_id'), locator=locator, original_available=bool(path and path.is_file()))
            groups.append((direct.index(row['id']), {'source': source, 'segments': [
                {'chunk_id': item['id'], 'ordinal': item['ordinal'], 'text': text, 'direct_hit': hit,
                 'locator': json.loads(item['locator_json']),
                 'lexical_rank': lex_rank.get(item['id']), 'semantic_rank': sem_rank.get(item['id'])}
                for _, _, item, hit, text in window]}))
    return [group for _, group in sorted(groups, key=lambda pair: pair[0])]


class KnowledgeSearch:
    def __init__(self, database_path, data_dir, embedding):
        self.database_path, self.data_dir, self.embedding = database_path, data_dir, embedding
        self._matrices = OrderedDict()
        self._matrix_bytes = 0

    def _vectors(self, db, base_id, state, space):
        key = (base_id, state['cache_revision'], space)
        if key in self._matrices:
            self._matrices.move_to_end(key)
            return self._matrices[key]
        rows = db.execute('''SELECT c.id,v.embedding FROM kb_vectors v JOIN kb_chunks c ON c.id=v.chunk_id
            JOIN knowledge_documents d ON d.id=c.document_id WHERE v.space_id=? AND d.knowledge_base_id=?
            AND c.generation=? AND c.document_revision=d.content_revision ORDER BY c.id''',
                          (space, base_id, state['published_generation'])).fetchall()
        ids = [row['id'] for row in rows]
        matrix = np.stack([np.frombuffer(row['embedding'], dtype='<f4') for row in rows]) if rows else np.empty((0, 0), dtype='<f4')
        if matrix.nbytes <= 128 * 1024 * 1024:
            self._matrices[key] = (ids, matrix)
            self._matrix_bytes += matrix.nbytes
            while len(self._matrices) > 4 or self._matrix_bytes > 128 * 1024 * 1024:
                _, (_, removed) = self._matrices.popitem(last=False)
                self._matrix_bytes -= removed.nbytes
        return ids, matrix

    def _snapshot(self, base_id, query, mode, vector, space, reason, limit, max_chars):
        with database_connection(self.database_path) as db:
            db.execute('BEGIN')
            state = get_state(db, base_id)
            if state is None:
                raise UnknownKnowledgeBase(base_id)
            rows = db.execute('''SELECT c.*,d.knowledge_base_id,d.filename,d.stored_path FROM kb_chunks c
                JOIN knowledge_documents d ON d.id=c.document_id WHERE d.knowledge_base_id=?
                AND c.generation=? AND c.document_revision=d.content_revision ORDER BY c.document_id,c.ordinal''',
                              (base_id, state['published_generation'])).fetchall()
            pending = db.execute("SELECT 1 FROM knowledge_documents WHERE knowledge_base_id=? AND (status<>'ready' OR published_revision<>content_revision OR unsearchable_pages>0 OR char_count=0) LIMIT 1", (base_id,)).fetchone()
            semantic = []
            partial = bool(pending) or state['target_generation'] != state['published_generation']
            if mode != 'lexical' and reason is None:
                if space != self.embedding.space_id or (rows and state['published_space_id'] != space):
                    reason = '向量索引尚未就绪'
                elif rows:
                    ids, matrix = self._vectors(db, base_id, state, space)
                    if not len(ids) or matrix.shape[1] != len(vector):
                        reason = '向量索引尚未就绪或维度不匹配'
                    else:
                        scores = matrix @ vector
                        ranking = np.argsort(-scores, kind='stable')[:_TOP_K]
                        semantic = [ids[i] for i in ranking]
                        partial |= len(ids) < len(rows)
                elif pending:
                    reason = '向量索引尚未就绪'
            if mode == 'semantic' and reason:
                return {'requested_mode': mode, 'effective_mode': None, 'status': 'unavailable', 'reason': reason, 'groups': []}
            lexical = _bm25(rows, query) if mode != 'semantic' else []
            settings = ChunkSettings.model_validate_json(state['settings_json'])
            published = ChunkSettings.model_validate_json(state['published_chunk_settings_json'])
            effective = 'lexical' if mode == 'hybrid' and reason else mode
            direct = (lexical if effective == 'lexical' else semantic if effective == 'semantic' else
                      reciprocal_ranking(lexical, semantic, settings.lexical_weight))[:limit]
            status = 'degraded' if reason else 'partial' if partial else 'completed' if direct else 'empty'
            return {'requested_mode': mode, 'effective_mode': effective, 'status': status,
                    'reason': reason or ('部分文件或页面未参与当前索引，或索引正在重建' if partial else None),
                    'groups': _budgeted_groups(rows, direct, lexical, semantic,
                                               settings.neighbor_blocks if published.strategy == 'fixed' else 0,
                                               max_chars, self.data_dir)}

    async def search(self, *, base_id, query, mode='hybrid', limit=5, max_chars=_CONTEXT):
        vector, reason, space = None, None, None
        with database_connection(self.database_path) as db:
            state = get_state(db, base_id)
            if state is None:
                raise UnknownKnowledgeBase(base_id)
        if mode != 'lexical':
            space = self.embedding.space_id
            if not self.embedding.ready:
                reason = 'Embedding 暂不可用'
            elif state['published_space_id'] != space:
                reason = '向量索引尚未就绪'
            else:
                try:
                    vector = (await self.embedding.encode([query], kind='query'))[0]
                except EmbeddingUnavailable:
                    reason = 'Embedding 查询失败'
        # The matrix cache and its SQLite reads stay on the event loop; search returns a
        # current snapshot even if the index changed during the awaited embedding call.
        return self._snapshot(base_id, query, mode, vector, space, reason, min(5, limit), min(_CONTEXT, max_chars))
