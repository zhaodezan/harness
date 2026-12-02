import json
import os
import re
import tempfile
from pathlib import Path

from backend.app.kb.types import ChunkSettings

_SCHEMA = (
    """CREATE TABLE kb_index_state (
        base_id TEXT PRIMARY KEY REFERENCES knowledge_bases(id) ON DELETE CASCADE,
        settings_json TEXT NOT NULL DEFAULT '{}', published_chunk_settings_json TEXT NOT NULL DEFAULT '{}',
        published_generation INTEGER NOT NULL DEFAULT 1, target_generation INTEGER NOT NULL DEFAULT 1,
        cache_revision INTEGER NOT NULL DEFAULT 0, published_space_id TEXT
    )""",
    """CREATE TABLE kb_chunks (
        id TEXT PRIMARY KEY, document_id TEXT NOT NULL REFERENCES knowledge_documents(id) ON DELETE CASCADE,
        generation INTEGER NOT NULL, document_revision INTEGER NOT NULL, ordinal INTEGER NOT NULL,
        start_offset INTEGER NOT NULL, end_offset INTEGER NOT NULL, body TEXT NOT NULL,
        locator_json TEXT NOT NULL, terms_json TEXT NOT NULL, term_count INTEGER NOT NULL,
        UNIQUE(document_id,generation,document_revision,ordinal)
    )""",
    """CREATE TABLE kb_vectors (
        chunk_id TEXT NOT NULL REFERENCES kb_chunks(id) ON DELETE CASCADE,
        space_id TEXT NOT NULL, dimension INTEGER NOT NULL, embedding BLOB NOT NULL,
        PRIMARY KEY(chunk_id, space_id)
    )""",
    """CREATE TABLE kb_index_jobs (
        document_id TEXT NOT NULL REFERENCES knowledge_documents(id) ON DELETE CASCADE,
        generation INTEGER NOT NULL, document_revision INTEGER NOT NULL,
        phase TEXT NOT NULL CHECK (phase IN ('chunk','embed')), target_key TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','done','failed')),
        error_code TEXT, PRIMARY KEY(document_id,generation,document_revision,phase,target_key)
    )""",
    'CREATE INDEX kb_jobs_state ON kb_index_jobs(state, phase)',
)


def initialize_index_schema(db):
    for column in ('content_revision INTEGER NOT NULL DEFAULT 1', 'published_revision INTEGER NOT NULL DEFAULT 0',
                   'size_bytes INTEGER', 'source_spans_json TEXT', 'unsearchable_pages INTEGER NOT NULL DEFAULT 0'):
        db.execute(f'ALTER TABLE knowledge_documents ADD COLUMN {column}')
    for statement in _SCHEMA:
        db.execute(statement)
    db.execute('INSERT INTO kb_index_state(base_id) SELECT id FROM knowledge_bases')


def original_path(data_dir: Path, base_id: str, stored_path: str) -> Path | None:
    if not re.fullmatch(r'[0-9a-f]{32}', base_id):
        return None
    path = Path(stored_path)
    if path.parent.as_posix() != f'knowledge-bases/{base_id}/files':
        return None
    if not re.fullmatch(r'[0-9a-f]{32}(?:-\d+)?\.[a-z]+', path.name):
        return None
    target = data_dir.joinpath(*path.parts)
    if any(p.is_symlink() or (hasattr(p, 'is_junction') and p.is_junction()) for p in (target, target.parent, target.parent.parent, target.parent.parent.parent)):
        return None
    return target


def save_original(data_dir: Path, base_id: str, name: str, data: bytes) -> tuple[str, Path]:
    relative = f'knowledge-bases/{base_id}/files/{name}'
    target = original_path(data_dir, base_id, relative)
    if target is None:
        raise ValueError('知识库存储路径无效')
    target.parent.mkdir(parents=True, exist_ok=True)
    if original_path(data_dir, base_id, relative) is None:
        raise ValueError('知识库存储路径无效')
    fd, temp = tempfile.mkstemp(prefix='.upload-', dir=target.parent)
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
        if target.exists():
            raise FileExistsError('知识库原件已存在')
        os.replace(temp, target)
    finally:
        Path(temp).unlink(missing_ok=True)
    return relative, target


def get_state(db, base_id: str):
    return db.execute('SELECT * FROM kb_index_state WHERE base_id=?', (base_id,)).fetchone()


def queue_job(db, document_id: str, generation: int, revision: int, phase='chunk', target_key=''):
    db.execute('INSERT OR IGNORE INTO kb_index_jobs(document_id,generation,document_revision,phase,target_key) VALUES (?,?,?,?,?)',
               (document_id, generation, revision, phase, target_key))


def queue_document(db, base_id, document_id, revision):
    state = get_state(db, base_id)
    for generation in {state['published_generation'], state['target_generation']}:
        queue_job(db, document_id, generation, revision)


def update_settings(db, base_id, overrides):
    state = get_state(db, base_id)
    previous = ChunkSettings.model_validate_json(state['settings_json'])
    desired = ChunkSettings.model_validate({**previous.model_dump(), **overrides})
    index_fields = ('strategy', 'chunk_tokens', 'overlap_tokens', 'separators')
    if state['index_settings_locked'] and any(getattr(previous, field) != getattr(desired, field) for field in index_fields):
        raise IndexSettingsLocked('文件已入库，分块设置不可更改；请新建知识库')
    db.execute('UPDATE kb_index_state SET settings_json=? WHERE base_id=?', (desired.model_dump_json(), base_id))
    if not state['index_settings_locked']:
        db.execute('UPDATE kb_index_state SET published_chunk_settings_json=? WHERE base_id=?', (desired.model_dump_json(), base_id))


class IndexSettingsLocked(ValueError):
    pass


def publish_generation(db, base_id):
    state = get_state(db, base_id)
    if not state or state['target_generation'] == state['published_generation']:
        return
    active, target = state['published_generation'], state['target_generation']
    if db.execute("""SELECT 1 FROM kb_index_jobs j JOIN knowledge_documents d ON d.id=j.document_id
                  WHERE d.knowledge_base_id=? AND j.generation=? AND j.document_revision=d.content_revision
                  AND (j.state IN ('queued','running') OR
                    (j.phase='chunk' AND j.state='failed' AND EXISTS(SELECT 1 FROM kb_chunks c WHERE c.document_id=d.id
                        AND c.generation=? AND c.document_revision=d.content_revision)) OR
                    (j.phase='embed' AND j.state='failed' AND j.target_key=?)) LIMIT 1""",
                  (base_id, target, active, state['published_space_id'])).fetchone():
        return
    db.execute('UPDATE kb_index_state SET published_generation=target_generation, published_chunk_settings_json=settings_json, '
               'published_space_id=NULL, cache_revision=cache_revision+1 WHERE base_id=?', (base_id,))
    for table in ('kb_index_jobs', 'kb_chunks'):
        db.execute(f'DELETE FROM {table} WHERE generation<>? AND document_id IN '
                   '(SELECT id FROM knowledge_documents WHERE knowledge_base_id=?)', (target, base_id))


def read_chunk_page(db, document_id, generation, revision, offset, page_size):
    key = (document_id, generation, revision)
    scope = 'document_id=? AND generation=? AND document_revision=?'
    total = db.execute(f'SELECT count(*) FROM kb_chunks WHERE {scope}', key).fetchone()[0]
    if offset >= total:
        return total, 0, []
    previous = db.execute(f'SELECT end_offset FROM kb_chunks WHERE {scope} AND ordinal=?', (*key, offset - 1)).fetchone() if offset else None
    rows = db.execute(f'''SELECT id, ordinal, start_offset, end_offset, body, locator_json
                         FROM kb_chunks WHERE {scope} AND ordinal>=? ORDER BY ordinal LIMIT ?''',
                      (*key, offset, page_size)).fetchall()
    return total, previous['end_offset'] if previous else 0, rows


def list_document_responses(db, base_id, space_id):
    # Read jobs, published state and counts from one snapshot. Only a running
    # vector job needs chunk counts; idle libraries incur no chunk scans.
    rows = db.execute("""SELECT d.*, s.published_space_id, c.state AS chunk_state,
        e.state AS vector_state, e.error_code AS vector_error,
        EXISTS(SELECT 1 FROM kb_chunks k WHERE k.document_id=d.id
               AND k.generation=s.published_generation AND k.document_revision=d.content_revision) AS has_chunks,
        CASE WHEN e.state='done' AND s.published_space_id IS NOT e.target_key THEN EXISTS(
            SELECT 1 FROM knowledge_documents p JOIN kb_index_jobs j ON j.document_id=p.id
            WHERE p.knowledge_base_id=d.knowledge_base_id AND j.generation=s.published_generation
                AND j.document_revision=p.content_revision AND j.phase='embed' AND j.target_key=e.target_key
                AND j.state IN ('queued','running')
        ) END AS waiting_for_publication,
        CASE WHEN e.state='running' THEN (
            SELECT count(*) FROM kb_chunks k WHERE k.document_id=e.document_id
                AND k.generation=e.generation AND k.document_revision=e.document_revision
        ) END AS total_chunks,
        CASE WHEN e.state='running' THEN (
            SELECT count(*) FROM kb_chunks k JOIN kb_vectors v ON v.chunk_id=k.id AND v.space_id=e.target_key
            WHERE k.document_id=e.document_id AND k.generation=e.generation AND k.document_revision=e.document_revision
        ) END AS completed_chunks
        FROM knowledge_documents d JOIN kb_index_state s ON s.base_id=d.knowledge_base_id
        LEFT JOIN kb_index_jobs c ON c.document_id=d.id AND c.generation=s.published_generation
            AND c.document_revision=d.content_revision AND c.phase='chunk' AND c.target_key=''
        LEFT JOIN kb_index_jobs e ON e.document_id=d.id AND e.generation=s.published_generation
            AND e.document_revision=d.content_revision AND e.phase='embed' AND e.target_key=?
        WHERE d.knowledge_base_id=? ORDER BY d.created_at DESC,d.rowid DESC""", (space_id, base_id))
    result = []
    for row in rows:
        progress, index_error = None, None
        if row['chunk_state'] in ('queued', 'running'):
            progress = {'stage': 'parsing' if row['chunk_state'] == 'running' else 'queued'}
        elif row['status'] == 'ready' and row['has_chunks']:
            if row['vector_state'] == 'queued':
                progress = {'stage': 'vector_queued'}
            elif row['vector_state'] == 'running':
                progress = {'stage': 'vectorizing', 'completed_chunks': row['completed_chunks'],
                            'total_chunks': row['total_chunks']}
            elif row['waiting_for_publication']:
                progress = {'stage': 'publishing'}
            elif row['vector_state'] == 'failed':
                index_error = row['vector_error']
        result.append(document_response(row, vector_ready=space_id is not None and row['published_space_id'] == space_id,
                                        has_chunks=row['has_chunks'], index_progress=progress, index_error=index_error))
    return result


def document_response(row, *, vector_ready=False, has_chunks=False, index_progress=None, index_error=None):
    status = row['status']
    parsing = index_progress and index_progress['stage'] in ('queued', 'parsing')
    search_status = ('indexing' if status == 'processing' or parsing else 'failed' if status == 'failed' else
                     'no_text' if not has_chunks else 'searchable' if vector_ready else 'lexical_only')
    response = {key: row[key] for key in ('id', 'knowledge_base_id', 'filename', 'extension', 'char_count', 'status', 'error',
                                         'created_at', 'updated_at', 'size_bytes', 'unsearchable_pages')}
    if status == 'processing' and index_progress is None:
        index_progress = {'stage': 'queued'}
    return {**response, 'search_status': search_status, 'original_available': bool(row['stored_path']),
            'index_progress': index_progress, 'index_error': index_error}
