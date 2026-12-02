"""Independent ZIP backup and restore endpoints for workspace knowledge maps."""

import sqlite3

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect
from starlette.datastructures import UploadFile
from python_multipart.exceptions import MultipartParseError

from backend.app.db import database_connection
from backend.app.knowledge_maps import transfer
from backend.app.knowledge_maps.store import MapNotFound

router = APIRouter(prefix='/api/knowledge-maps', tags=['knowledge maps'])


def _http_error(status, code, detail):
    return HTTPException(status, detail, headers={'X-Harness-Error': code, 'Cache-Control': 'no-store'})


def _transfer_error(error):
    if isinstance(error, transfer.BackupTooLarge):
        return _http_error(413, 'map_backup_too_large', '知识地图备份超出大小限制。')
    return _http_error(422, 'invalid_map_backup', '知识地图备份无效或无法恢复。')


@router.get('/{map_id}/backup')
def download_map(map_id: str, request: Request):
    try:
        with database_connection(request.app.state.database_path) as db:
            data = transfer.export_map(db, map_id)
    except MapNotFound as error:
        raise _http_error(404, 'map_not_found', '未找到此知识地图。') from error
    except transfer.BackupError as error:
        raise _transfer_error(error) from error
    return Response(data, media_type='application/zip', headers={
        'Content-Disposition': f'attachment; filename="knowledge-map-{map_id}.zip"',
        'Cache-Control': 'no-store',
    })


class _UploadTooLarge(MultiPartException):
    pass


async def _bounded_request(request):
    # Bound the actual multipart stream, including the headers; UploadFile.read alone
    # would run only after Starlette has spooled the complete untrusted upload.
    limit = transfer.MAX_ZIP + 64 * 1024
    size = 0
    try:
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise _UploadTooLarge('map_backup_too_large')
            yield chunk
    except ClientDisconnect as error:
        raise MultiPartException('invalid_map_backup') from error


def _restore(path, data):
    manifest, originals = transfer.read_backup(data)
    with database_connection(path) as db:
        return transfer.restore_map(db, manifest, originals)


@router.post('/restore', status_code=201)
async def restore_map(request: Request, response: Response):
    content_type = request.headers.get('content-type', '').split(';', 1)[0].strip().lower()
    if content_type != 'multipart/form-data':
        raise _transfer_error(transfer.BackupError())
    try:
        form = await MultiPartParser(request.headers, _bounded_request(request), max_files=1, max_fields=0).parse()
        try:
            file = form.get('file')
            if not isinstance(file, UploadFile):
                raise transfer.BackupError()
            data = await file.read(transfer.MAX_ZIP + 1)
        finally:
            await form.close()
        result = await run_in_threadpool(_restore, request.app.state.database_path, data)
    except _UploadTooLarge as error:
        raise _transfer_error(transfer.BackupTooLarge()) from error
    except (MultiPartException, MultipartParseError, transfer.BackupError, sqlite3.DatabaseError) as error:
        raise _transfer_error(error) from error
    response.headers['Cache-Control'] = 'no-store'
    return result
