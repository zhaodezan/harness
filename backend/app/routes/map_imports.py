"""Scoped upload, consent, publishing and region management routes."""
from contextlib import contextmanager
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from backend.app.db import database_connection
from backend.app.knowledge_documents import MAX_UPLOAD_BYTES
from backend.app.knowledge_maps.jobs import (
    JOB_SELECT, MapConflict, confirm, consent, create_job, job_view, require_job,
)
from backend.app.knowledge_maps.model import MapModelError
from backend.app.knowledge_maps.publishing import (
    change_document, change_theme, delete_theme, draft_preview, insert_theme, publish,
)
from backend.app.knowledge_maps.source import SourceError
from backend.app.knowledge_maps.store import MapNotFound, read_layer, require_map

router = APIRouter(prefix='/api/knowledge-maps', tags=['knowledge-maps'])

_MESSAGES = {
    'map_not_found': '未找到地图或对应内容。', 'file_too_large': '单个文件不能大于 20 MB。',
    'unsupported_format': '请选择 Markdown、TXT、DOCX 或 PDF。', 'model_unavailable': '所选模型不可用。',
    'update_in_progress': '这份文档已有待处理版本。', 'invalid_job_state': '当前任务状态不能执行此操作。',
    'confirmation_required': '请重新确认本次发送范围和模型。', 'duplicate_theme': '此位置已有同名主题。',
    'theme_not_empty': '请先移出该主题下的内容。', 'theme_cycle': '不能移动到自己的下级主题。',
    'stale_draft': '文档已更新，请重新生成草稿。',
}


@contextmanager
def access(request, response=None, *, write=False):
    if response is not None:
        response.headers['Cache-Control'] = 'no-store'
    try:
        with database_connection(request.app.state.database_path) as db:
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield db
    except (MapNotFound, MapConflict, MapModelError, SourceError) as exc:
        code = str(exc)
        status = (404 if isinstance(exc, MapNotFound) else 409 if isinstance(exc, MapConflict) else
                  413 if code == 'file_too_large' else 422)
        raise HTTPException(status, _MESSAGES.get(code, '无法处理知识地图库请求。'),
                            headers={'X-Harness-Error': code, 'Cache-Control': 'no-store'}) from None


Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Confirmation(Input):
    token: str = Field(min_length=1, max_length=100)


class ExistingTheme(Input):
    kind: Literal['existing']
    id: str = Field(min_length=1, max_length=100)


class NewTheme(Input):
    kind: Literal['new']
    label: Label


class UnclassifiedTheme(Input):
    kind: Literal['unclassified']


class Publication(Input):
    theme: Annotated[ExistingTheme | NewTheme | UnclassifiedTheme, Field(discriminator='kind')] | None = None
    label: Label | None = None


class ThemeInput(Input):
    label: Label
    parent_id: str | None = None


class ThemePatch(Input):
    label: Label | None = None
    parent_id: str | None = None


class DocumentPatch(Input):
    label: Label | None = None
    theme_id: str | None = None


async def _upload(request, response, map_id, model_id, file, document_id=None):
    try:
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        with access(request, response, write=True) as db:
            return create_job(db, map_id, file.filename or '', data, model_id, document_id)
    finally:
        await file.close()


@router.post('/{map_id}/documents', status_code=202)
async def upload_document(map_id: str, request: Request, response: Response,
                          model_id: Annotated[str, Form()], file: Annotated[UploadFile, File()]):
    return await _upload(request, response, map_id, model_id, file)


@router.post('/{map_id}/documents/{document_id}/versions', status_code=202)
async def update_document(map_id: str, document_id: str, request: Request, response: Response,
                          model_id: Annotated[str, Form()], file: Annotated[UploadFile, File()]):
    return await _upload(request, response, map_id, model_id, file, document_id)


@router.get('/{map_id}/jobs')
def get_jobs(map_id: str, request: Request, response: Response):
    with access(request, response) as db:
        require_map(db, map_id)
        return [job_view(row) for row in db.execute(JOB_SELECT + ' WHERE d.map_id=? ORDER BY j.created_at DESC,j.rowid DESC', (map_id,))]


@router.get('/{map_id}/jobs/{job_id}')
def get_job(map_id: str, job_id: str, request: Request, response: Response):
    with access(request, response) as db:
        return job_view(require_job(db, map_id, job_id))


@router.get('/{map_id}/jobs/{job_id}/consent')
def issue_consent(map_id: str, job_id: str, request: Request, response: Response):
    with access(request, response, write=True) as db:
        return consent(db, require_job(db, map_id, job_id))


@router.post('/{map_id}/jobs/{job_id}/start', status_code=202)
async def start_job(map_id: str, job_id: str, payload: Confirmation, request: Request, response: Response):
    with access(request, response, write=True) as db:
        confirm(db, require_job(db, map_id, job_id), payload.token)
        view = job_view(require_job(db, map_id, job_id))
    request.app.state.map_jobs.wake.set()
    return view


@router.post('/{map_id}/jobs/{job_id}/retry')
def retry_job(map_id: str, job_id: str, request: Request, response: Response):
    with access(request, response, write=True) as db:
        job = require_job(db, map_id, job_id)
        if job['status'] != 'failed':
            raise MapConflict('invalid_job_state')
        if job['base_version_id'] != job['published_version_id']:
            raise MapConflict('stale_draft')
        other = db.execute(JOB_SELECT + " WHERE d.id=? AND j.id<>? AND j.status NOT IN ('failed','canceled','published')",
                           (job['document_id'], job_id)).fetchone()
        if other:
            raise MapConflict('update_in_progress')
        db.execute("UPDATE km_jobs SET status='awaiting_confirmation',error_code=NULL,consent_digest=NULL WHERE id=?", (job_id,))
        return job_view(require_job(db, map_id, job_id))


@router.delete('/{map_id}/jobs/{job_id}', status_code=204)
def cancel_job(map_id: str, job_id: str, request: Request):
    with access(request, write=True) as db:
        job = require_job(db, map_id, job_id)
        if job['status'] not in ('awaiting_confirmation', 'ready'):
            raise MapConflict('invalid_job_state')
        db.execute("UPDATE km_jobs SET status='canceled',consent_digest=NULL,draft_json=NULL,suggested_theme_json=NULL WHERE id=?", (job_id,))
    return Response(status_code=204, headers={'Cache-Control': 'no-store'})


@router.get('/{map_id}/jobs/{job_id}/draft')
def get_draft(map_id: str, job_id: str, request: Request, response: Response):
    with access(request, response) as db:
        return draft_preview(db, require_job(db, map_id, job_id))


@router.post('/{map_id}/jobs/{job_id}/publish')
def publish_draft(map_id: str, job_id: str, payload: Publication, request: Request, response: Response):
    with access(request, response, write=True) as db:
        return publish(db, require_job(db, map_id, job_id), payload.theme, payload.label)


def _version(db, map_id, document_id, version_id, selected):
    row = db.execute('''SELECT v.filename,v.extension,'''+ selected + '''
                     FROM km_versions v JOIN km_documents d ON d.id=v.document_id
                     LEFT JOIN km_jobs j ON j.version_id=v.id
                     WHERE d.map_id=? AND d.id=? AND v.id=? AND
                     (d.published_version_id=v.id OR j.status='ready')''',
                     (map_id, document_id, version_id)).fetchone()
    if not row:
        raise MapNotFound('map_not_found')
    return row


@router.get('/{map_id}/documents/{document_id}/versions/{version_id}/original')
def original(map_id: str, document_id: str, version_id: str, request: Request):
    with access(request) as db:
        row = _version(db, map_id, document_id, version_id, 'v.original')
    mime = {'.pdf': 'application/pdf', '.txt': 'text/plain', '.md': 'text/plain', '.markdown': 'text/plain'}
    disposition = 'inline' if row['extension'] in mime else 'attachment'
    return Response(row['original'], media_type=mime.get(row['extension'], 'application/octet-stream'), headers={
        'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
        'Content-Disposition': f"{disposition}; filename*=UTF-8''{quote(row['filename'], safe='')}",
    })


@router.get('/{map_id}/documents/{document_id}/versions/{version_id}/original-text')
def original_text(map_id: str, document_id: str, version_id: str, request: Request, response: Response):
    with access(request, response) as db:
        row = _version(db, map_id, document_id, version_id, 'v.extracted_text')
        if row['extension'] not in {'.md', '.markdown', '.txt'}:
            raise MapNotFound('map_not_found')
        return {'text': row['extracted_text']}


@router.post('/{map_id}/themes', status_code=201)
def add_theme(map_id: str, payload: ThemeInput, request: Request, response: Response):
    with access(request, response, write=True) as db:
        theme_id = insert_theme(db, map_id, payload.parent_id, payload.label)
        return read_layer(db, map_id, theme_id)['path'][-1]


def _patch(payload):
    fields = payload.model_dump(exclude_unset=True)
    if fields.get('label', ...) is None:
        raise HTTPException(422, '名称不能为空。')
    return fields


@router.patch('/{map_id}/themes/{theme_id}')
def edit_theme(map_id: str, theme_id: str, payload: ThemePatch, request: Request, response: Response):
    with access(request, response, write=True) as db:
        change_theme(db, map_id, theme_id, _patch(payload))
        return read_layer(db, map_id, theme_id)['path'][-1]


@router.delete('/{map_id}/themes/{theme_id}', status_code=204)
def remove_theme(map_id: str, theme_id: str, request: Request):
    with access(request, write=True) as db:
        delete_theme(db, map_id, theme_id)
    return Response(status_code=204)


@router.patch('/{map_id}/documents/{document_id}')
def edit_document(map_id: str, document_id: str, payload: DocumentPatch, request: Request, response: Response):
    with access(request, response, write=True) as db:
        node = change_document(db, map_id, document_id, _patch(payload))
        return read_layer(db, map_id, node)['path'][-1]
