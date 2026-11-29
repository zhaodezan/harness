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
    rebuild = previous.fingerprint() != desired.fingerprint()
    generation = state['target_generation'] + int(rebuild)
    db.execute('UPDATE kb_index_state SET settings_json=?, target_generation=? WHERE base_id=?',
               (desired.model_dump_json(), generation, base_id))
    if rebuild:
        if state['published_generation'] != state['target_generation']:
            for table in ('kb_index_jobs', 'kb_chunks'):
                db.execute(f'DELETE FROM {table} WHERE generation=? AND document_id IN '
                           '(SELECT id FROM knowledge_documents WHERE knowledge_base_id=?)', (state['target_generation'], base_id))
        for row in db.execute('SELECT id,content_revision FROM knowledge_documents WHERE knowledge_base_id=?', (base_id,)):
            queue_job(db, row['id'], generation, row['content_revision'])
        publish_generation(db, base_id)
    return desired, rebuild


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


def document_response(row, *, vector_ready=False):
    status = row['status']
    search_status = ('indexing' if status == 'processing' else 'failed' if status == 'failed' else
                     'no_text' if not row['char_count'] else 'searchable' if vector_ready else 'lexical_only')
    response = {key: row[key] for key in ('id', 'knowledge_base_id', 'filename', 'extension', 'char_count', 'status', 'error',
                                         'created_at', 'updated_at', 'size_bytes', 'unsearchable_pages')}
    return {**response, 'search_status': search_status, 'original_available': bool(row['stored_path'])}
