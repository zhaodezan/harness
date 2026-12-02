"""Knowledge-map link routes; model ranking is opt-in per immutable request."""

import json
import secrets
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field

from backend.app.db import database_connection
from backend.app.knowledge_maps import links, model
from backend.app.knowledge_maps.store import MapNotFound


_NO_STORE = {'Cache-Control': 'no-store'}
_TURN_SECONDS = 600
_MAX_PENDING = 1024
_turn_lock = Lock()
_ERRORS = {
    'invalid_input': (422, '链接请求参数无效。'),
    'invalid_selection': (422, '请选择有效且长度合适的原文范围。'),
    'self_link': (422, '链接不能指向当前原文块。'),
    'overlapping_link': (409, '所选范围与已有链接重叠。'),
    'map_not_found': (404, '知识地图或指定对象不存在。'),
    'map_block_not_found': (404, '找不到此地图中的已发布原文块。'),
    'map_link_not_found': (404, '找不到此地图中的链接。'),
    'recommendation_stale': (409, '推荐确认已过期、已使用或内容已改变，请重新确认。'),
    'model_unavailable': (409, '推荐模型不可用，仍可使用本地搜索。'),
    'model_changed': (409, '推荐模型配置已改变，请重新确认。'),
    'invalid_model_output': (502, '推荐服务返回了无效结果。'),
    'timeout': (504, '推荐服务请求超时。'),
    'rate_limit': (503, '推荐服务请求过于频繁。'),
    'provider_error': (502, '推荐服务请求失败。'),
}


def _error(code):
    if code not in _ERRORS:
        code = 'provider_error'
    status, detail = _ERRORS[code]
    return HTTPException(status, detail, headers={**_NO_STORE, 'X-Harness-Error': code})


class _LinkRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                response = await handler(request)
            except RequestValidationError:
                raise _error('invalid_input') from None
            except (links.LinkError, model.MapModelError) as exc:
                raise _error(exc.code) from None
            except MapNotFound as exc:
                raise _error(exc.args[0]) from None
            response.headers.update(_NO_STORE)
            return response

        return handle


router = APIRouter(prefix='/api/knowledge-maps', route_class=_LinkRoute)


_Identifier = Annotated[str, Field(min_length=1, max_length=128)]
_Offset = Annotated[int, Field(ge=0)]


class Selection(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    source_block_id: _Identifier
    source_start: _Offset
    source_end: _Offset


class LinkSelection(Selection):
    target_block_id: _Identifier
    target_start: _Offset | None = None
    target_end: _Offset | None = None


class ScopedSelection(Selection):
    scope: Literal['all', 'document', 'other'] = 'all'


class Search(ScopedSelection):
    query: Annotated[str, Field(max_length=links.MAX_SELECTION)] | None = None
    browse: bool = False
    after_id: _Identifier | None = None


class RecommendConsent(ScopedSelection):
    model_id: _Identifier


class Confirm(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    token: _Identifier


@router.post('/{map_id}/links', status_code=201)
def create_link(map_id: str, selection: LinkSelection, request: Request):
    with database_connection(request.app.state.database_path) as db:
        db.execute('BEGIN IMMEDIATE')
        return links.save_link(db, map_id, selection.model_dump())


@router.get('/{map_id}/links')
def list_links(map_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        db.execute('BEGIN')
        return links.list_links(db, map_id)


@router.patch('/{map_id}/links/{link_id}')
def repair_link(map_id: str, link_id: str, selection: LinkSelection, request: Request):
    with database_connection(request.app.state.database_path) as db:
        db.execute('BEGIN IMMEDIATE')
        return links.save_link(db, map_id, selection.model_dump(), link_id=link_id)


@router.delete('/{map_id}/links/{link_id}', status_code=204)
def delete_link(map_id: str, link_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        links.delete_link(db, map_id, link_id)
    return Response(status_code=204)


@router.post('/{map_id}/link-candidates')
def link_candidates(map_id: str, search: Search, request: Request):
    query = search.query.strip() if search.query is not None else None
    if (query is not None and (not query or search.browse)) or (search.after_id is not None and not search.browse):
        raise links.LinkError('invalid_input')
    with database_connection(request.app.state.database_path) as db:
        db.execute('BEGIN')
        _, items, _, next_id = links.find_candidates(db, map_id, search.model_dump(), query=query,
                                                       browse=search.browse, after_id=search.after_id)
    return {'items': items, **({'next_after_id': next_id} if search.browse else {})}


@dataclass(frozen=True)
class _Turn:
    map_id: str
    model_id: str
    fingerprint: str
    versions: tuple[tuple[str, str], ...]
    source_range: tuple[int, int]
    content: str
    expires: float


def _issue_turn(state, turn):
    token = secrets.token_urlsafe(32)
    with _turn_lock:
        pending = getattr(state, 'map_link_turns', None)
        if pending is None:
            pending = state.map_link_turns = {}
        now = monotonic()
        for key in [key for key, value in pending.items() if value.expires <= now]:
            pending.pop(key)
        if len(pending) >= _MAX_PENDING:
            pending.pop(next(iter(pending)))
        pending[token] = turn
    return token


def _consume_turn(state, map_id, token):
    with _turn_lock:
        pending = getattr(state, 'map_link_turns', {})
        turn = pending.get(token)
        if turn is None or turn.map_id != map_id:
            raise links.LinkError('recommendation_stale')
        del pending[token]
    if turn.expires <= monotonic():
        raise links.LinkError('recommendation_stale')
    return turn


@router.post('/{map_id}/link-recommendations/consent')
def recommendation_consent(map_id: str, picks: RecommendConsent, request: Request):
    state = request.app.state
    with database_connection(state.database_path) as db:
        db.execute('BEGIN')
        selection, items, versions, _ = links.find_candidates(db, map_id, picks.model_dump())
        config = model.load_model(db, picks.model_id)
    content = json.dumps({'selection': selection, 'items': items}, ensure_ascii=False)
    token = _issue_turn(state, _Turn(map_id, config.id, config.fingerprint, tuple(versions.items()),
                                    (picks.source_start, picks.source_end), content, monotonic() + _TURN_SECONDS))
    return {'token': token, 'service': config.base_url, 'model': config.model,
            'scope': '将发送所选短语及前后各最多 64 个字符，以及当前列出的候选编号和原文摘录。',
            'selection': selection, 'items': items}


def _current_config(state, turn):
    with database_connection(state.database_path) as db:
        db.execute('BEGIN')
        if not links.versions_are_current(db, turn.map_id, dict(turn.versions)):
            raise links.LinkError('recommendation_stale')
        config = model.load_model(db, turn.model_id)
        if config.fingerprint != turn.fingerprint:
            raise model.MapModelError('model_changed')
        return config


def _ranked_items(output, items_by_id):
    if not isinstance(output, dict) or set(output) != {'items'}:
        raise model.MapModelError('invalid_model_output')
    ranked = output['items']
    if not isinstance(ranked, list) or len(ranked) > len(items_by_id):
        raise model.MapModelError('invalid_model_output')
    result, seen = [], set()
    for item in ranked:
        if not isinstance(item, dict) or set(item) != {'block_id', 'reason'}:
            raise model.MapModelError('invalid_model_output')
        block_id, reason = item['block_id'], item['reason']
        if (not isinstance(block_id, str) or block_id not in items_by_id or block_id in seen
                or not isinstance(reason, str) or not reason.strip() or len(reason) > 200
                or any('\ud800' <= char <= '\udfff' for char in reason)):
            raise model.MapModelError('invalid_model_output')
        seen.add(block_id)
        result.append({**items_by_id[block_id], 'reason': reason})
    return result


@router.post('/{map_id}/link-recommendations')
async def recommend(map_id: str, confirmation: Confirm, request: Request):
    state = request.app.state
    turn = _consume_turn(state, map_id, confirmation.token)
    config = _current_config(state, turn)
    content = json.loads(turn.content)
    items_by_id = {item['block_id']: item for item in content['items']}
    if not items_by_id:
        return {'items': []}
    payload = {'selection': content['selection'],
               'candidates': [{'block_id': item['block_id'], 'body': item['body']} for item in items_by_id.values()]}
    output = await model.ask_model(state, config, 'recommend', payload)
    # Never present reasons about stale targets if a publication completed while the model was working.
    _current_config(state, turn)
    return {'items': _ranked_items(output, items_by_id)}
