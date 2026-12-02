from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError
from typing import Annotated

from backend.app.db import database_connection
from backend.app.knowledge_maps import store

router = APIRouter(prefix='/api/knowledge-maps', tags=['knowledge-maps'])
_NO_STORE = {'Cache-Control': 'no-store'}


class _CreateMap(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


@router.post('', status_code=201)
async def create_map(request: Request):
    # Use one fixed error even for malformed JSON, and never echo the input.
    try:
        payload = _CreateMap.model_validate(await request.json())
    except (ValueError, ValidationError):
        raise HTTPException(422, '地图名称无效', headers={**_NO_STORE, 'X-Harness-Error': 'invalid_map_name'}) from None
    with database_connection(request.app.state.database_path) as db:
        return store.create_map(db, payload.name)


@router.get('')
def list_maps(request: Request, response: Response):
    response.headers.update(_NO_STORE)
    with database_connection(request.app.state.database_path) as db:
        return store.list_maps(db)


def _not_found():
    return HTTPException(404, '地图或区域不存在', headers={**_NO_STORE, 'X-Harness-Error': 'map_not_found'})


@router.get('/{map_id}/layer')
def read_layer(map_id: str, request: Request, response: Response, parent_id: str | None = None):
    response.headers.update(_NO_STORE)
    with database_connection(request.app.state.database_path) as db:
        db.execute('BEGIN')
        try:
            return store.read_layer(db, map_id, parent_id)
        except store.MapNotFound:
            raise _not_found() from None


@router.get('/{map_id}/blocks/{block_id}')
def read_block(map_id: str, block_id: str, request: Request, response: Response):
    response.headers.update(_NO_STORE)
    with database_connection(request.app.state.database_path) as db:
        db.execute('BEGIN')
        try:
            return store.read_block(db, map_id, block_id)
        except store.MapNotFound:
            raise _not_found() from None
