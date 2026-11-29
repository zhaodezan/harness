import asyncio
import json
import shutil
from uuid import uuid4

from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError, field_validator

from backend.app.db import database_connection
from backend.app.kb.storage import (document_response, get_state, original_path, publish_generation,
                                    queue_document, save_original, update_settings)
from backend.app.kb.retrieval import UnknownKnowledgeBase
from backend.app.kb.types import ChunkSettings, SearchMode
from backend.app.knowledge_documents import MAX_UPLOAD_BYTES, DocumentParseError, safe_storage_extension

router = APIRouter(prefix="/api/knowledge-bases", tags=["knowledge bases"])
MAX_DOCUMENTS_PER_BASE = 1000


class KnowledgeBaseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)

    @field_validator('name')
    @classmethod
    def name_not_blank(cls, value):
        if not value.strip():
            raise ValueError('知识库名称不能为空')
        return value.strip()


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=5, ge=1, le=5)
    mode: SearchMode = 'hybrid'

    @field_validator('query')
    @classmethod
    def query_not_blank(cls, value):
        if not value.strip():
            raise ValueError('搜索内容不能为空')
        return value.strip()


def _base(db, base_id):
    row = db.execute('SELECT * FROM knowledge_bases WHERE id=?', (base_id,)).fetchone()
    if row is None:
        raise HTTPException(404, '知识库不存在')
    return row


def _doc(db, base_id, document_id):
    row = db.execute('SELECT * FROM knowledge_documents WHERE knowledge_base_id=? AND id=?', (base_id, document_id)).fetchone()
    if row is None:
        raise HTTPException(404, '文档不存在')
    return row


def _base_response(db, row):
    counts = db.execute("SELECT count(*) AS document_count, sum(status='ready' AND char_count>0) AS ready_count, "
                        "sum(status='failed') AS failed_count FROM knowledge_documents WHERE knowledge_base_id=?", (row['id'],)).fetchone()
    index = get_state(db, row['id'])
    rebuild_error = db.execute("""SELECT j.error_code FROM kb_index_jobs j JOIN knowledge_documents d ON d.id=j.document_id
        WHERE d.knowledge_base_id=? AND j.generation=? AND j.state='failed' LIMIT 1""", (row['id'], index['target_generation'])).fetchone()
    return {**dict(row), **{key: value or 0 for key, value in dict(counts).items()},
            'status': 'has_errors' if counts['failed_count'] else 'ready',
            'settings': ChunkSettings.model_validate_json(index['settings_json']).model_dump(),
            'active_generation': index['published_generation'], 'rebuilding': index['target_generation'] != index['published_generation'],
            'index_error': rebuild_error[0] if rebuild_error else None}


@router.get('')
def list_knowledge_bases(request: Request):
    with database_connection(request.app.state.database_path) as db:
        return [_base_response(db, row) for row in db.execute('SELECT * FROM knowledge_bases ORDER BY updated_at DESC, name COLLATE NOCASE')]


@router.post('', status_code=201)
def create_knowledge_base(payload: KnowledgeBaseCreate, request: Request):
    base_id = uuid4().hex
    with database_connection(request.app.state.database_path) as db:
        db.execute('INSERT INTO knowledge_bases(id,name) VALUES (?,?)', (base_id, payload.name))
        db.execute('INSERT INTO kb_index_state(base_id) VALUES (?)', (base_id,))
        return _base_response(db, _base(db, base_id))


@router.get('/{knowledge_base_id}')
def get_knowledge_base(knowledge_base_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        return _base_response(db, _base(db, knowledge_base_id))


@router.patch('/{knowledge_base_id}')
def rename_knowledge_base(knowledge_base_id: str, payload: KnowledgeBaseCreate, request: Request):
    with database_connection(request.app.state.database_path) as db:
        db.execute('UPDATE knowledge_bases SET name=?,updated_at=CURRENT_TIMESTAMP WHERE id=?', (payload.name, knowledge_base_id))
        return _base_response(db, _base(db, knowledge_base_id))


@router.patch('/{knowledge_base_id}/settings')
async def patch_settings(knowledge_base_id: str, overrides: dict, request: Request):
    with database_connection(request.app.state.database_path) as db:
        db.execute('BEGIN IMMEDIATE')
        _base(db, knowledge_base_id)
        try:
            _, rebuild = update_settings(db, knowledge_base_id, overrides)
        except ValidationError as error:
            raise HTTPException(422, error.errors(include_input=False, include_context=False)[0]['msg']) from None
        result = _base_response(db, _base(db, knowledge_base_id))
    if rebuild:
        request.app.state.knowledge_indexer.schedule()
    return {**result, 'rebuild': rebuild}


@router.delete('/{knowledge_base_id}', status_code=204)
def delete_knowledge_base(knowledge_base_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        db.execute('BEGIN IMMEDIATE')
        _base(db, knowledge_base_id)
        agents = [row['name'] for row in db.execute('SELECT name,selected_knowledge_bases_json FROM agents')
                  if knowledge_base_id in json.loads(row['selected_knowledge_bases_json'] or '[]')]
        if agents:
            raise HTTPException(409, f"知识库仍被以下 Agent 使用，请先解除授权：{', '.join(agents)}")
        paths = [original_path(request.app.state.data_dir, knowledge_base_id, row['stored_path'])
                 for row in db.execute('SELECT stored_path FROM knowledge_documents WHERE knowledge_base_id=?', (knowledge_base_id,))]
        db.execute('DELETE FROM knowledge_bases WHERE id=?', (knowledge_base_id,))
    for path in paths:
        if path:
            path.unlink(missing_ok=True)
    return Response(status_code=204)


@router.get('/{knowledge_base_id}/documents')
def list_documents(knowledge_base_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        _base(db, knowledge_base_id)
        vector_ready = bool(get_state(db, knowledge_base_id)['published_space_id'])
        return [document_response(row, vector_ready=vector_ready) for row in db.execute(
            'SELECT * FROM knowledge_documents WHERE knowledge_base_id=? ORDER BY created_at DESC,rowid DESC', (knowledge_base_id,))]


async def _read_upload(upload):
    try:
        name = upload.filename or ''
        if not name or '/' in name or '\\' in name or '\x00' in name or len(name) > 255:
            raise HTTPException(422, '文件名无效或包含路径')
        try:
            extension = safe_storage_extension(name)
        except DocumentParseError as error:
            raise HTTPException(422, str(error)) from None
        data = await upload.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, '单个文件不能大于 20 MB')
        return name, extension, data
    finally:
        await upload.close()


@router.post('/{knowledge_base_id}/documents', status_code=201)
async def upload_documents(knowledge_base_id: str, request: Request, files: list[UploadFile] = File(...)):
    if not files or len(files) > MAX_DOCUMENTS_PER_BASE:
        raise HTTPException(422, '请选择有效的导入文件')
    state = request.app.state
    uploaded = []
    try:
        for upload in files:
            filename, extension, data = await _read_upload(upload)
            document_id = uuid4().hex
            with database_connection(state.database_path) as db:
                db.execute('BEGIN IMMEDIATE')
                _base(db, knowledge_base_id)
                if db.execute('SELECT count(*) FROM knowledge_documents WHERE knowledge_base_id=?', (knowledge_base_id,)).fetchone()[0] >= MAX_DOCUMENTS_PER_BASE:
                    raise HTTPException(413, '每个知识库最多保存 1,000 个文件')
                path = None
                try:
                    relative, path = save_original(state.data_dir, knowledge_base_id, document_id + extension, data)
                    db.execute("INSERT INTO knowledge_documents(id,knowledge_base_id,filename,extension,stored_path,size_bytes,status) VALUES (?,?,?,?,?,?,'processing')",
                               (document_id, knowledge_base_id, filename, extension, relative, len(data)))
                    queue_document(db, knowledge_base_id, document_id, 1)
                    db.execute('UPDATE knowledge_bases SET updated_at=CURRENT_TIMESTAMP WHERE id=?', (knowledge_base_id,))
                    uploaded.append(document_response(_doc(db, knowledge_base_id, document_id)))
                    db.commit()
                except (ValueError, OSError) as error:
                    if path:
                        path.unlink(missing_ok=True)
                    raise HTTPException(409, '无法保存知识库原件') from error
                except Exception:
                    if path:
                        path.unlink(missing_ok=True)
                    raise
    finally:
        if uploaded:
            state.knowledge_indexer.schedule()
    return uploaded


@router.put('/{knowledge_base_id}/documents/{document_id}')
async def replace_document(knowledge_base_id: str, document_id: str, request: Request, file: UploadFile = File(...)):
    filename, extension, data = await _read_upload(file)
    state = request.app.state
    new_path = None
    try:
        with database_connection(state.database_path) as db:
            db.execute('BEGIN IMMEDIATE')
            row = _doc(db, knowledge_base_id, document_id)
            revision = row['content_revision'] + 1
            old_path = original_path(state.data_dir, knowledge_base_id, row['stored_path'])
            relative, new_path = save_original(state.data_dir, knowledge_base_id, f'{document_id}-{revision}{extension}', data)
            db.execute("UPDATE knowledge_documents SET content_revision=?,filename=?,extension=?,stored_path=?,size_bytes=?,status='processing',"
                       "error=NULL,extracted_text='',char_count=0,source_spans_json=NULL,unsearchable_pages=0,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                       (revision, filename, extension, relative, len(data), document_id))
            db.execute('DELETE FROM kb_index_jobs WHERE document_id=?', (document_id,))
            db.execute('DELETE FROM kb_chunks WHERE document_id=?', (document_id,))
            db.execute('UPDATE kb_index_state SET cache_revision=cache_revision+1 WHERE base_id=?', (knowledge_base_id,))
            queue_document(db, knowledge_base_id, document_id, revision)
            result = document_response(_doc(db, knowledge_base_id, document_id))
    except Exception:
        if new_path:
            new_path.unlink(missing_ok=True)
        raise
    state.knowledge_indexer.schedule()
    if old_path:
        old_path.unlink(missing_ok=True)
    return result


@router.post('/{knowledge_base_id}/documents/{document_id}/retry', status_code=202)
async def retry_document(knowledge_base_id: str, document_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        _doc(db, knowledge_base_id, document_id)
        db.execute("UPDATE kb_index_jobs SET state='queued',error_code=NULL WHERE document_id=? AND state='failed'", (document_id,))
        db.execute("UPDATE knowledge_documents SET status='processing',error=NULL WHERE id=? AND status='failed'", (document_id,))
    request.app.state.knowledge_indexer.schedule()
    return {'queued': True}


@router.delete('/{knowledge_base_id}/documents/{document_id}', status_code=204)
async def delete_document(knowledge_base_id: str, document_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        db.execute('BEGIN IMMEDIATE')
        row = _doc(db, knowledge_base_id, document_id)
        db.execute('DELETE FROM knowledge_documents WHERE id=?', (document_id,))
        db.execute('UPDATE knowledge_bases SET updated_at=CURRENT_TIMESTAMP WHERE id=?', (knowledge_base_id,))
        db.execute('UPDATE kb_index_state SET cache_revision=cache_revision+1 WHERE base_id=?', (knowledge_base_id,))
        publish_generation(db, knowledge_base_id)
    request.app.state.knowledge_indexer.schedule()
    path = original_path(request.app.state.data_dir, knowledge_base_id, row['stored_path'])
    if path:
        path.unlink(missing_ok=True)
    return Response(status_code=204)


def original_response(state, row):
    path = original_path(state.data_dir, row['knowledge_base_id'], row['stored_path'])
    if not path or not path.is_file():
        raise HTTPException(404, '原件不可用')
    media_type = {'.pdf': 'application/pdf', '.txt': 'text/plain', '.md': 'text/plain', '.markdown': 'text/plain'}.get(row['extension'])
    return FileResponse(path, media_type=media_type or 'application/octet-stream', filename=row['filename'],
                        content_disposition_type='inline' if media_type else 'attachment', headers={'X-Content-Type-Options': 'nosniff'})


@router.get('/{knowledge_base_id}/documents/{document_id}/original')
def get_original(knowledge_base_id: str, document_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        return original_response(request.app.state, _doc(db, knowledge_base_id, document_id))


@router.post('/{knowledge_base_id}/search')
async def search_knowledge_base(knowledge_base_id: str, payload: SearchRequest, request: Request):
    try:
        return await request.app.state.knowledge_search.search(base_id=knowledge_base_id, query=payload.query,
                                                               mode=payload.mode, limit=payload.limit)
    except UnknownKnowledgeBase:
        raise HTTPException(404, '知识库不存在') from None
