import asyncio
import json
import logging
from collections import Counter
from dataclasses import asdict

from backend.app.db import database_connection
from backend.app.kb.chunking import lexical_terms, make_chunks
from backend.app.kb.embedding import EmbeddingUnavailable
from backend.app.kb.storage import get_state, original_path, publish_generation, queue_job
from backend.app.kb.tokenizer import token_offsets
from backend.app.kb.types import ChunkSettings, ExtractedDocument, SourceSpan
from backend.app.knowledge_documents import DocumentParseError, extract_document

_LOG = logging.getLogger(__name__)


class KnowledgeIndexer:
    def __init__(self, database_path, data_dir, embedding):
        self.database_path = database_path
        self.data_dir = data_dir
        self.embedding = embedding
        self.wake = {phase: asyncio.Event() for phase in ('chunk', 'embed')}
        self.idle = asyncio.Event()
        self.workers = {}
        self.busy_phases = set()

    def start(self):
        with database_connection(self.database_path) as db:
            db.execute("UPDATE kb_index_jobs SET state='queued' WHERE state='running'")
            db.execute("INSERT OR IGNORE INTO kb_index_state(base_id,vector_mode) SELECT id,'off' FROM knowledge_bases")
            db.execute("""INSERT OR IGNORE INTO kb_index_jobs(document_id,generation,document_revision,phase,target_key)
                SELECT d.id,s.target_generation,d.content_revision,'chunk','' FROM knowledge_documents d
                JOIN kb_index_state s ON s.base_id=d.knowledge_base_id
                WHERE d.published_revision=0 AND (d.stored_path<>'' OR d.extracted_text<>'')""")
        self.workers = {phase: asyncio.create_task(self._run(phase)) for phase in self.wake}
        self.refresh_vectors(retry_failed=False)

    def schedule(self):
        self.idle.clear()
        for event in self.wake.values():
            event.set()

    async def wait_idle(self):
        await asyncio.wait_for(self.idle.wait(), timeout=20)

    async def close(self):
        for worker in self.workers.values():
            worker.cancel()
        await asyncio.gather(*self.workers.values(), return_exceptions=True)

    def _claim(self, phase):
        with database_connection(self.database_path) as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT rowid AS job_id,* FROM kb_index_jobs WHERE state='queued' AND phase=? ORDER BY rowid LIMIT 1", (phase,)).fetchone()
            if row:
                db.execute("UPDATE kb_index_jobs SET state='running',error_code=NULL WHERE rowid=?", (row['job_id'],))
            return row

    async def _run(self, phase):
        wake = self.wake[phase]
        while True:
            await wake.wait()
            wake.clear()
            self.busy_phases.add(phase)
            while job := self._claim(phase):
                try:
                    await self._process(job)
                except Exception:
                    _LOG.error('Knowledge index background job failed')
                    self._finish(job, error='知识库索引任务失败')
            with database_connection(self.database_path) as db:
                db.execute('BEGIN IMMEDIATE')
                for row in db.execute('SELECT base_id FROM kb_index_state WHERE target_generation<>published_generation').fetchall():
                    publish_generation(db, row['base_id'])
                    self._publish_space(db, row['base_id'])
            self.busy_phases.discard(phase)
            if not self.busy_phases and not any(event.is_set() for event in self.wake.values()):
                self.idle.set()

    def refresh_vectors(self, *, retry_failed=True, base_id=None, vector_mode=None, space_id=None):
        with database_connection(self.database_path) as db:
            db.execute('BEGIN IMMEDIATE')
            for state in db.execute('SELECT * FROM kb_index_state WHERE (? IS NULL OR base_id=?) '
                                    'AND (? IS NULL OR vector_mode=?)', (base_id, base_id, vector_mode, vector_mode)).fetchall():
                binding = self.embedding.binding(db, state)
                if space_id is not None and binding.space_id != space_id:
                    continue
                target, current_base = binding.space_id, state['base_id']
                if not binding.ready:
                    continue
                db.execute('''INSERT OR IGNORE INTO kb_index_jobs(document_id,generation,document_revision,phase,target_key)
                    SELECT DISTINCT c.document_id,c.generation,c.document_revision,'embed',? FROM kb_chunks c
                    JOIN knowledge_documents d ON d.id=c.document_id AND d.content_revision=c.document_revision
                    LEFT JOIN kb_vectors v ON v.chunk_id=c.id AND v.space_id=?
                    WHERE d.knowledge_base_id=? AND v.chunk_id IS NULL''', (target, target, current_base))
                if retry_failed:
                    db.execute("UPDATE kb_index_jobs SET state='queued',error_code=NULL WHERE phase='embed' AND target_key=? "
                               "AND state='failed' AND document_id IN (SELECT id FROM knowledge_documents WHERE knowledge_base_id=?)",
                               (target, current_base))
                self._publish_space(db, current_base, binding)
        self.schedule()

    def _publish_space(self, db, base_id, binding=None):
        if binding is None:
            state = get_state(db, base_id)
            if state is None:
                return
            binding = self.embedding.binding(db, state)
        if not binding.ready:
            return
        space = binding.space_id
        db.execute("""UPDATE kb_index_state AS s SET published_space_id=?,cache_revision=cache_revision+1
            WHERE s.base_id=? AND coalesce(s.published_space_id,'')<>? AND NOT EXISTS (
                SELECT 1 FROM kb_chunks c JOIN knowledge_documents d ON d.id=c.document_id
                LEFT JOIN kb_vectors v ON v.chunk_id=c.id AND v.space_id=?
                WHERE d.knowledge_base_id=s.base_id AND c.generation=s.published_generation
                AND c.document_revision=d.content_revision AND v.chunk_id IS NULL)""", (space, base_id, space, space))

    def _source(self, doc):
        if doc['source_spans_json'] is not None:
            return ExtractedDocument(doc['extracted_text'], tuple(SourceSpan(**span) for span in json.loads(doc['source_spans_json'])),
                                     doc['unsearchable_pages'])
        path = original_path(self.data_dir, doc['knowledge_base_id'], doc['stored_path'])
        if path and path.is_file():
            return extract_document(doc['filename'], path.read_bytes())
        return ExtractedDocument(doc['extracted_text'])

    def _prepare(self, doc, settings):
        source = self._source(doc)
        chunks = make_chunks(source, settings, token_offsets)
        return source, [(chunk, Counter(lexical_terms(chunk.body))) for chunk in chunks]

    async def _process(self, job):
        with database_connection(self.database_path) as db:
            doc = db.execute('SELECT * FROM knowledge_documents WHERE id=?', (job['document_id'],)).fetchone()
            state = get_state(db, doc['knowledge_base_id']) if doc else None
        if not state or not self._valid(job, doc, state):
            self._finish(job)
            return
        if job['phase'] == 'embed':
            await self._embed(job, doc)
            return
        config = (state['settings_json'] if job['generation'] == state['target_generation']
                  else state['published_chunk_settings_json'])
        try:
            source, chunks = await asyncio.to_thread(self._prepare, doc, ChunkSettings.model_validate_json(config))
        except DocumentParseError as error:
            self._finish(job, error=str(error))
        else:
            self._finish(job, source, chunks)

    async def _embed(self, job, doc):
        space = job['target_key']
        with database_connection(self.database_path) as db:
            state = get_state(db, doc['knowledge_base_id'])
            if state is None:
                return
            binding = self.embedding.binding(db, state)
            chunks = db.execute('SELECT id,body FROM kb_chunks WHERE document_id=? AND generation=? AND document_revision=? ORDER BY ordinal',
                                (doc['id'], job['generation'], job['document_revision'])).fetchall()
        if not binding.ready or binding.space_id != space:
            self._finish(job, error='当前 Embedding 不可用')
            return
        try:
            for start in range(0, len(chunks), 16):
                with database_connection(self.database_path) as db:
                    current = db.execute('SELECT * FROM knowledge_documents WHERE id=?', (doc['id'],)).fetchone()
                    active = get_state(db, doc['knowledge_base_id'])
                    if not current or not active or not self._valid(job, current, active):
                        return
                batch = chunks[start:start + 16]
                vectors = await binding.encode([chunk['body'] for chunk in batch], kind='document')
                if len(vectors) != len(batch):
                    raise EmbeddingUnavailable('Embedding 返回数量不匹配')
                with database_connection(self.database_path) as db:
                    db.execute('BEGIN IMMEDIATE')
                    current = db.execute('SELECT * FROM knowledge_documents WHERE id=?', (doc['id'],)).fetchone()
                    active = get_state(db, doc['knowledge_base_id'])
                    if not current or not active or not self._valid(job, current, active):
                        return
                    for chunk, vector in zip(batch, vectors, strict=True):
                        db.execute('INSERT OR REPLACE INTO kb_vectors SELECT id,?,?,? FROM kb_chunks WHERE id=?',
                                   (space, len(vector), vector.tobytes(), chunk['id']))
                    db.execute('UPDATE kb_index_state SET cache_revision=cache_revision+1 WHERE base_id=?', (doc['knowledge_base_id'],))
        except EmbeddingUnavailable as error:
            self._finish(job, error=str(error))
        else:
            self._finish(job)

    @staticmethod
    def _valid(job, doc, state):
        return (doc['content_revision'] == job['document_revision'] and
                job['generation'] in (state['published_generation'], state['target_generation']))

    def _finish(self, job, source=None, chunks=(), error=None):
        with database_connection(self.database_path) as db:
            db.execute('BEGIN IMMEDIATE')
            # A concurrent settings change/delete may remove or replace a claimed job.
            exists = db.execute('SELECT * FROM kb_index_jobs WHERE rowid=?', (job['job_id'],)).fetchone()
            keys = ('document_id', 'generation', 'document_revision', 'phase', 'target_key')
            if not exists or any(exists[key] != job[key] for key in keys):
                return
            db.execute('UPDATE kb_index_jobs SET state=?,error_code=? WHERE rowid=?',
                       ('failed' if error else 'done', error, job['job_id']))
            doc = db.execute('SELECT * FROM knowledge_documents WHERE id=?', (job['document_id'],)).fetchone()
            state = get_state(db, doc['knowledge_base_id']) if doc else None
            if not state or not self._valid(job, doc, state):
                return
            base_id, generation, revision = doc['knowledge_base_id'], job['generation'], doc['content_revision']
            if source is not None:
                for chunk, terms in chunks:
                    chunk_id = f"{doc['id']}:{revision}:{generation}:{chunk.ordinal}"
                    db.execute('INSERT INTO kb_chunks VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                               (chunk_id, doc['id'], generation, revision, chunk.ordinal, chunk.start, chunk.end, chunk.body,
                                json.dumps(chunk.locator, ensure_ascii=False), json.dumps(terms, ensure_ascii=False), sum(terms.values())))
                db.execute("UPDATE knowledge_documents SET extracted_text=?,char_count=?,source_spans_json=?,unsearchable_pages=?,"
                           "published_revision=?,status='ready',error=NULL,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                           (source.text, len(source.text), json.dumps([asdict(span) for span in source.spans], ensure_ascii=False),
                            source.unsearchable_pages, revision, doc['id']))
                db.execute('UPDATE kb_index_state SET cache_revision=cache_revision+1, '
                           'published_space_id=CASE WHEN published_generation=? AND ? THEN NULL ELSE published_space_id END WHERE base_id=?',
                           (generation, bool(chunks), base_id))
                binding = self.embedding.binding(db, state)
                if chunks and binding.ready:
                    queue_job(db, doc['id'], generation, revision, 'embed', binding.space_id)
                    self.wake['embed'].set()
            elif error and job['phase'] == 'chunk' and (generation == state['published_generation'] or doc['status'] == 'processing'):
                db.execute("UPDATE knowledge_documents SET status='failed',error=?,updated_at=CURRENT_TIMESTAMP WHERE id=?", (error, doc['id']))
            publish_generation(db, base_id)
            self._publish_space(db, base_id)
