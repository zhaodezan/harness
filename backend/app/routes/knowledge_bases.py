import asyncio
import json
import shutil
from itertools import islice
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from backend.app.db import database_connection
from backend.app.kb.chunking import iter_chunks, overlap_prefix_length
from backend.app.kb.embedding import EmbeddingSettings, _space_id
from backend.app.kb.storage import (IndexSettingsLocked, document_response, get_state, list_document_responses,
                                    original_path, publish_generation, queue_document, read_chunk_page, save_original,
                                    update_settings)
from backend.app.kb.retrieval import UnknownKnowledgeBase
from backend.app.kb.tokenizer import token_offsets
from backend.app.kb.types import ChunkSettings, SearchMode
from backend.app.knowledge_documents import MAX_UPLOAD_BYTES, DocumentParseError, extract_document, safe_storage_extension

router = APIRouter(prefix="/api/knowledge-bases", tags=["knowledge bases"])
MAX_DOCUMENTS_PER_BASE = 1000
PREVIEW_CHUNKS = 8
PREVIEW_CHARS_PER_CHUNK = 6000
DOCUMENT_CHUNKS_PAGE_SIZE = 10


class ChunkDraftInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    strategy: Literal['fixed', 'symbols', 'auto']
    chunk_tokens: int = Field(strict=True)
    overlap_tokens: int = Field(strict=True)
    separators: tuple[str, ...]

    def chunk_fields(self):
        return self.model_dump(include=set(ChunkDraftInput.model_fields))

    @model_validator(mode='after')
    def validate_chunk_fields(self):
        ChunkSettings.model_validate(self.chunk_fields())
        return self


class FirstImportSettings(ChunkDraftInput):
    vector_mode: Literal['off', 'local', 'remote']
    profile_id: str | None = None
    remote_consent: bool = Field(False, strict=True)

    @model_validator(mode='after')
    def validate_profile(self):
        if self.vector_mode == 'remote' and not self.profile_id:
            raise ValueError('请选择远程 Embedding 配置')
        if self.vector_mode != 'remote' and (self.profile_id is not None or self.remote_consent):
            raise ValueError('仅远程 Embedding 可指定远程配置或授权')
        return self


def _form_settings(model, raw):
    try:
        return model.model_validate_json(raw)
    except ValidationError as error:
        raise HTTPException(422, error.errors(include_input=False, include_context=False)[0]['msg']) from None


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
    remote = EmbeddingSettings.model_validate_json(index['remote_identity_json']) if index['remote_identity_json'] else None
    return {**dict(row), **{key: value or 0 for key, value in dict(counts).items()},
            'status': 'has_errors' if counts['failed_count'] else 'ready',
            'settings_configured': bool(index['settings_configured']),
            'index_settings_locked': bool(index['index_settings_locked']),
            'vector_mode': index['vector_mode'],
            'remote_embedding': ({**remote.model_dump(exclude={'api_key', 'consent'}), 'profile_id': _space_id(remote),
                                  'authorized': bool(index['remote_authorized'])} if remote else None),
            'search_modes': ['lexical'] if index['vector_mode'] == 'off' or (remote and not index['remote_authorized']) else ['lexical', 'semantic', 'hybrid'],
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
        db.execute("INSERT INTO kb_index_state(base_id,vector_mode) VALUES (?,'off')", (base_id,))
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


def _apply_index_settings(db, knowledge_base_id, overrides, manager):
    overrides = dict(overrides)
    confirm = overrides.pop('confirm', False)
    mode = overrides.pop('vector_mode', None)
    profile = overrides.pop('profile_id', None)
    consent = overrides.pop('remote_consent', False)
    if (type(confirm) is not bool or type(consent) is not bool or
            mode not in (None, 'off', 'local', 'remote') or (profile is not None and not isinstance(profile, str))):
        raise HTTPException(422, '索引配置无效')
    state = get_state(db, knowledge_base_id)
    mode = mode or state['vector_mode']
    identity, authorized = state['remote_identity_json'], state['remote_authorized']
    saved_id = _space_id(EmbeddingSettings.model_validate_json(identity)) if identity else None
    if state['index_settings_locked'] and (mode != state['vector_mode'] or (profile is not None and profile != saved_id)):
        raise HTTPException(409, '文件已入库，向量设置不可更改；请新建知识库')
    if mode == 'remote' and (not identity or (profile is not None and profile != saved_id) or (not authorized and consent)):
        if not consent:
            raise HTTPException(422, '请确认文档片段和查询会发送至所选远程服务')
        if (profile is None or manager.settings.provider != 'remote' or profile != manager.space_id or
                (state['index_settings_locked'] and profile != saved_id)):
            raise HTTPException(409, '远程 Embedding 配置已变化或不匹配，请重新确认')
        record = db.execute('SELECT config_json FROM kb_embedding_profiles WHERE space_id=?', (profile,)).fetchone()
        if record is None:
            raise HTTPException(409, '请先配置并测试所选远程 Embedding')
        identity, authorized = record['config_json'], 1
    elif mode != 'remote':
        identity, authorized = None, 0
    try:
        update_settings(db, knowledge_base_id, overrides)
    except ValidationError as error:
        raise HTTPException(422, error.errors(include_input=False, include_context=False)[0]['msg']) from None
    except IndexSettingsLocked as error:
        raise HTTPException(409, str(error)) from None
    db.execute('''UPDATE kb_index_state SET settings_configured=?,vector_mode=?,remote_identity_json=?,remote_authorized=?
                  WHERE base_id=?''', (int(confirm or state['settings_configured']), mode, identity, authorized, knowledge_base_id))
    return bool(state['index_settings_locked'] and authorized and not state['remote_authorized'])


@router.patch('/{knowledge_base_id}/settings')
async def patch_settings(knowledge_base_id: str, overrides: dict, request: Request):
    with database_connection(request.app.state.database_path) as db:
        db.execute('BEGIN IMMEDIATE')
        base = _base(db, knowledge_base_id)
        reconnect = _apply_index_settings(db, knowledge_base_id, overrides, request.app.state.knowledge_embedding)
        result = _base_response(db, base)
    if reconnect:
        request.app.state.knowledge_indexer.refresh_vectors(base_id=knowledge_base_id)
    return {**result, 'rebuild': False}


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
        binding = request.app.state.knowledge_embedding.binding(db, get_state(db, knowledge_base_id))
        return list_document_responses(db, knowledge_base_id, binding.space_id)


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


def _preview_chunks(filename, data, settings):
    source = extract_document(filename, data)
    sample = list(islice(iter_chunks(source, settings, token_offsets), PREVIEW_CHUNKS + 1))
    rows = []
    previous_end = 0
    for chunk in sample[:PREVIEW_CHUNKS]:
        body = chunk.body[:PREVIEW_CHARS_PER_CHUNK]
        overlap = overlap_prefix_length(chunk.start, chunk.end, previous_end)
        rows.append({'ordinal': chunk.ordinal, 'locator': chunk.locator, 'token_count': len(token_offsets(chunk.body)),
                     'overlap_text': body[:overlap], 'text': body[overlap:], 'text_truncated': len(body) < len(chunk.body)})
        previous_end = chunk.end
    return {'filename': filename, 'unsearchable_pages': source.unsearchable_pages,
            'has_more': len(sample) > PREVIEW_CHUNKS, 'chunks': rows}


@router.post('/{knowledge_base_id}/documents/chunk-preview')
async def preview_document_chunks(knowledge_base_id: str, request: Request, file: UploadFile = File(...),
                                  chunk_settings: str = Form(...)):
    settings = _form_settings(ChunkDraftInput, chunk_settings)
    with database_connection(request.app.state.database_path) as db:
        _base(db, knowledge_base_id)
        if get_state(db, knowledge_base_id)['index_settings_locked']:
            raise HTTPException(409, '文件已入库，分块设置不可更改；请新建知识库')
    filename, _, data = await _read_upload(file)
    try:
        return await asyncio.to_thread(_preview_chunks, filename, data, ChunkSettings(**settings.chunk_fields()))
    except DocumentParseError as error:
        raise HTTPException(422, str(error)) from None


class FileRejected(HTTPException):
    """An individual file could not be accepted; other files may still import."""


def _require_unlocked(state):
    if state['index_settings_locked']:
        raise HTTPException(409, '已有文件入库，首次配置已被锁定；本次未导入文件',
                            headers={'X-Harness-Error': 'knowledge_index_already_locked'})


def _save_upload(app, base_id, filename, extension, data, draft=None):
    document_id = uuid4().hex
    path = None
    try:
        with database_connection(app.database_path) as db:
            db.execute('BEGIN IMMEDIATE')
            _base(db, base_id)
            index = get_state(db, base_id)
            if draft is not None:
                _require_unlocked(index)
            elif not index['settings_configured']:
                raise HTTPException(409, '请先确认入库配置')
            if db.execute('SELECT count(*) FROM knowledge_documents WHERE knowledge_base_id=?', (base_id,)).fetchone()[0] >= MAX_DOCUMENTS_PER_BASE:
                raise FileRejected(413, '每个知识库最多保存 1,000 个文件')
            if draft is not None:
                _apply_index_settings(db, base_id, {**draft.model_dump(), 'confirm': True}, app.knowledge_embedding)
                if draft.vector_mode == 'remote' and not get_state(db, base_id)['remote_authorized']:
                    raise HTTPException(422, '请确认文档片段和查询会发送至所选远程服务')
            try:
                relative, path = save_original(app.data_dir, base_id, document_id + extension, data)
            except (ValueError, OSError) as error:
                raise FileRejected(409, '无法保存知识库原件') from error
            db.execute("INSERT INTO knowledge_documents(id,knowledge_base_id,filename,extension,stored_path,size_bytes,status) VALUES (?,?,?,?,?,?,'processing')",
                       (document_id, base_id, filename, extension, relative, len(data)))
            queue_document(db, base_id, document_id, 1)
            db.execute('UPDATE kb_index_state SET index_settings_locked=1 WHERE base_id=?', (base_id,))
            db.execute('UPDATE knowledge_bases SET updated_at=CURRENT_TIMESTAMP WHERE id=?', (base_id,))
            result = document_response(_doc(db, base_id, document_id))
    except Exception:
        if path is not None:
            path.unlink(missing_ok=True)
        raise
    return result


def _check_batch_size(files):
    if not files or len(files) > MAX_DOCUMENTS_PER_BASE:
        raise HTTPException(422, '请选择有效的导入文件')


async def _upload_batch(app, base_id, files, draft=None):
    _check_batch_size(files)
    documents, failures = [], []
    try:
        for index, upload in enumerate(files):
            try:
                filename, extension, data = await _read_upload(upload)
            except HTTPException as error:
                if draft is None:
                    raise
                failures.append({'index': index, 'filename': upload.filename or '', 'message': error.detail})
                continue
            try:
                result = _save_upload(app, base_id, filename, extension, data, draft if not documents else None)
            except FileRejected as error:
                if draft is None:
                    raise
                failures.append({'index': index, 'filename': filename, 'message': error.detail})
            else:
                documents.append(result)
    finally:
        if documents:
            app.knowledge_indexer.schedule()
    return documents, failures


@router.post('/{knowledge_base_id}/documents', status_code=201)
async def upload_documents(knowledge_base_id: str, request: Request, files: list[UploadFile] = File(...)):
    documents, _ = await _upload_batch(request.app.state, knowledge_base_id, files)
    return documents


@router.post('/{knowledge_base_id}/documents/first-import')
async def first_import(knowledge_base_id: str, request: Request, files: list[UploadFile] = File(...),
                       index_settings: str = Form(...)):
    draft = _form_settings(FirstImportSettings, index_settings)
    app = request.app.state
    with database_connection(app.database_path) as db:
        _base(db, knowledge_base_id)
        _require_unlocked(get_state(db, knowledge_base_id))
    documents, failures = await _upload_batch(app, knowledge_base_id, files, draft)
    return {'documents': documents, 'failures': failures}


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


@router.get('/{knowledge_base_id}/documents/{document_id}/chunks')
def get_document_chunks(knowledge_base_id: str, document_id: str, request: Request, response: Response,
                        page: int = Query(1, ge=1, le=2_000_000), snapshot: str | None = Query(None, max_length=64)):
    size = DOCUMENT_CHUNKS_PAGE_SIZE
    with database_connection(request.app.state.database_path) as db:
        db.execute('BEGIN')
        doc = _doc(db, knowledge_base_id, document_id)
        state = get_state(db, knowledge_base_id)
        generation, revision = state['published_generation'], doc['content_revision']
        current_snapshot = f'{generation}:{revision}'
        if snapshot is not None and snapshot != current_snapshot:
            raise HTTPException(409, '文件或已发布索引已更新，请重新加载分块',
                                headers={'X-Harness-Error': 'knowledge_document_index_changed'})
        if doc['status'] != 'ready' or doc['published_revision'] != revision:
            raise HTTPException(409, '文件索引失败，暂无可查看分块' if doc['status'] == 'failed' else '文件仍在建立索引，暂无可查看分块')
        total, previous_end, rows = read_chunk_page(db, document_id, generation, revision, (page - 1) * size, size)
        if not total:
            raise HTTPException(409, '文件暂无已发布的可搜索分块')
        if not rows:
            raise HTTPException(422, '分块页码超出范围')

    config = ChunkSettings.model_validate_json(state['published_chunk_settings_json'])
    chunks = []
    for row in rows:
        start, end, body = row['start_offset'], row['end_offset'], row['body']
        overlap = overlap_prefix_length(start, end, previous_end)
        chunks.append({'id': row['id'], 'ordinal': row['ordinal'], 'locator': json.loads(row['locator_json']),
                       'start_offset': start, 'end_offset': end, 'token_count': len(token_offsets(body)),
                       'overlap_text': body[:overlap], 'text': body[overlap:]})
        previous_end = end
    document = {key: doc[key] for key in ('id', 'filename', 'extension', 'char_count', 'created_at', 'updated_at',
                                         'size_bytes', 'unsearchable_pages', 'content_revision')}
    document['original_available'] = bool(doc['stored_path'])
    response.headers['Cache-Control'] = 'no-store'
    return {'document': document, 'snapshot': current_snapshot, 'page': page, 'page_size': size, 'total_chunks': total,
            'chunk_settings': config.model_dump(include={'strategy', 'chunk_tokens', 'overlap_tokens', 'separators'}),
            'chunks': chunks}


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
