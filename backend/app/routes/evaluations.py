import json
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator

from backend.app.db import database_connection
from backend.app.kb.storage import get_state
from backend.app.evaluation.agent import describe_target, load_target, run_agent_case, validate_case
from backend.app.evaluation.service import RunBusy
from backend.app.evaluation.store import ACTIVE, read_run
from backend.app.evaluation.rag import capture_corpus, run_rag_case, snapshot_cases, summarize
from backend.app.evaluation.types import AgentSuite, EvaluationKind, RagSuite, RunStart

router = APIRouter(prefix='/api/evaluations', tags=['evaluations'])


class DimensionInput(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    scenario_type: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    prompt: Annotated[str, StringConstraints(min_length=1, max_length=8000)]

    @field_validator('prompt')
    @classmethod
    def prompt_is_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError('Prompt 不能为空')
        return value


@router.get('/dimensions')
def list_dimensions(request: Request):
    with database_connection(request.app.state.database_path) as db:
        return [dict(row) for row in db.execute('''SELECT id,name,scenario_type,description,prompt
                                                   FROM evaluation_dimensions ORDER BY rowid''')]


@router.post('/dimensions', status_code=201)
def create_dimension(payload: DimensionInput, request: Request):
    dimension = {**payload.model_dump(), 'id': uuid4().hex}
    with database_connection(request.app.state.database_path) as db:
        db.execute('''INSERT INTO evaluation_dimensions(id,name,scenario_type,description,prompt)
                      VALUES(:id,:name,:scenario_type,:description,:prompt)''', dimension)
    return dimension


@router.put('/dimensions/{dimension_id}')
def update_dimension(dimension_id: str, payload: DimensionInput, request: Request):
    dimension = {**payload.model_dump(), 'id': dimension_id}
    with database_connection(request.app.state.database_path) as db:
        if not db.execute('''UPDATE evaluation_dimensions SET name=:name,scenario_type=:scenario_type,
                             description=:description,prompt=:prompt WHERE id=:id''', dimension).rowcount:
            raise HTTPException(404, '测评维度不存在')
    return dimension


@router.delete('/dimensions/{dimension_id}', status_code=204)
def delete_dimension(dimension_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        if not db.execute('DELETE FROM evaluation_dimensions WHERE id=?', (dimension_id,)).rowcount:
            raise HTTPException(404, '测评维度不存在')
    return Response(status_code=204)


def _public_suite(row):
    suite = dict(row)
    suite['cases'] = json.loads(suite.pop('cases_json'))
    return suite


@router.get('/suites')
def list_suites(request: Request):
    with database_connection(request.app.state.database_path) as db:
        return [_public_suite(row) for row in db.execute('SELECT * FROM evaluation_suites ORDER BY updated_at DESC,rowid DESC')]


def _save_suite(request, suite_id, payload, *, create):
    with database_connection(request.app.state.database_path) as db:
        db.execute('BEGIN IMMEDIATE')
        load_target(db, payload.agent_id)
        cases = [case.model_dump() for case in payload.cases]
        for case in cases:
            validate_case(db, payload.agent_id, case)
        if create:
            db.execute('INSERT INTO evaluation_suites(id,agent_id,name,cases_json) VALUES(?,?,?,?)',
                       (suite_id, payload.agent_id, payload.name, json.dumps(cases)))
        elif not db.execute('UPDATE evaluation_suites SET agent_id=?,name=?,cases_json=?,updated_at=CURRENT_TIMESTAMP WHERE id=?',
                            (payload.agent_id, payload.name, json.dumps(cases), suite_id)).rowcount:
            raise HTTPException(404, '用例集不存在')
        return _public_suite(db.execute('SELECT * FROM evaluation_suites WHERE id=?', (suite_id,)).fetchone())


@router.post('/suites', status_code=201)
def create_suite(payload: AgentSuite, request: Request):
    return _save_suite(request, uuid4().hex, payload, create=True)


@router.put('/suites/{suite_id}')
def update_suite(suite_id: str, payload: AgentSuite, request: Request):
    return _save_suite(request, suite_id, payload, create=False)


@router.delete('/suites/{suite_id}', status_code=204)
def delete_suite(suite_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        if not db.execute('DELETE FROM evaluation_suites WHERE id=?', (suite_id,)).rowcount:
            raise HTTPException(404, '用例集不存在')
    return Response(status_code=204)


def _public_rag_suite(row):
    suite = dict(row)
    return {**suite, **json.loads(suite.pop('settings_json'))}


@router.get('/rag-suites')
def list_rag_suites(request: Request):
    with database_connection(request.app.state.database_path) as db:
        return [_public_rag_suite(row) for row in db.execute('SELECT * FROM rag_evaluation_suites ORDER BY updated_at DESC,rowid DESC')]


def _save_rag_suite(request, suite_id, payload, *, create):
    with database_connection(request.app.state.database_path) as db:
        db.execute('BEGIN IMMEDIATE')
        _, documents = capture_corpus(db, payload.base_id)
        settings = payload.model_dump(exclude={'name', 'base_id'})
        snapshot_cases(settings['cases'], documents)
        values = (payload.name, payload.base_id, json.dumps(settings), suite_id)
        if create:
            db.execute('INSERT INTO rag_evaluation_suites(name,base_id,settings_json,id) VALUES(?,?,?,?)', values)
        elif not db.execute('UPDATE rag_evaluation_suites SET name=?,base_id=?,settings_json=?,updated_at=CURRENT_TIMESTAMP WHERE id=?', values).rowcount:
            raise HTTPException(404, 'RAG 用例集不存在')
        return _public_rag_suite(db.execute('SELECT * FROM rag_evaluation_suites WHERE id=?', (suite_id,)).fetchone())


@router.post('/rag-suites', status_code=201)
def create_rag_suite(payload: RagSuite, request: Request):
    return _save_rag_suite(request, uuid4().hex, payload, create=True)


@router.put('/rag-suites/{suite_id}')
def update_rag_suite(suite_id: str, payload: RagSuite, request: Request):
    return _save_rag_suite(request, suite_id, payload, create=False)


@router.delete('/rag-suites/{suite_id}', status_code=204)
def delete_rag_suite(suite_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        if not db.execute('DELETE FROM rag_evaluation_suites WHERE id=?', (suite_id,)).rowcount:
            raise HTTPException(404, 'RAG 用例集不存在')
    return Response(status_code=204)


@router.get('/runs')
def list_runs(request: Request, kind: EvaluationKind | None = None, limit: int = Query(30, ge=1, le=100)):
    with database_connection(request.app.state.database_path) as db:
        return [dict(row) for row in db.execute('''SELECT id,kind,status,created_at,finished_at,
            json_extract(snapshot_json,'$.name') AS name, json_extract(snapshot_json,'$.agent_name') AS agent_name,
            json_array_length(snapshot_json,'$.cases') AS total, json_array_length(results_json) AS finished
            FROM evaluation_runs WHERE kind<>'task' AND (? IS NULL OR kind=?) ORDER BY rowid DESC LIMIT ?''', (kind, kind, limit))]


@router.post('/runs', status_code=202)
async def start_run(payload: RunStart, request: Request):
    state = request.app.state
    if payload.kind == 'harness':
        from backend.app.evaluation.harness import CASES, SUITE_VERSION, app_version, run_harness_case

        snapshot = {'name': 'Harness 内置回归', 'suite_version': SUITE_VERSION, 'app_version': app_version(), 'cases': CASES}
        return _enqueue(state, 'harness', snapshot, CASES, run_harness_case, timeout=30)
    if payload.kind == 'rag':
        return _start_rag(state, payload)
    with database_connection(state.database_path) as db:
        row = db.execute('SELECT * FROM evaluation_suites WHERE id=?', (payload.suite_id,)).fetchone()
        if row is None:
            raise HTTPException(404, '用例集不存在')
        suite = _public_suite(row)
        target = load_target(db, suite['agent_id'])
        spaces = {}
        for case in suite['cases']:
            validate_case(db, suite['agent_id'], case)
            base_id = case['knowledge_base_id']
            if base_id and base_id not in spaces:
                spaces[base_id] = state.knowledge_embedding.binding(db, get_state(db, base_id)).space_id
    if not target['model_config_id'] or not target['model'] or not target['base_url']:
        raise HTTPException(409, '请为 Agent 配置模型后重试')
    cases = [{'id': f'agent-{index}', **case} for index, case in enumerate(suite['cases'], 1)]
    snapshot = {'suite_id': suite['id'], 'name': suite['name'], 'cases': cases,
                **describe_target(target), 'embedding_spaces': spaces}

    async def runner(case):
        return await run_agent_case(request, snapshot, case)

    return _enqueue(state, 'agent', snapshot, cases, runner, timeout=90)


def _start_rag(state, payload):
    with database_connection(state.database_path) as db:
        db.execute('BEGIN')
        row = db.execute('SELECT * FROM rag_evaluation_suites WHERE id=?', (payload.suite_id,)).fetchone()
        if row is None:
            raise HTTPException(404, 'RAG 用例集不存在')
        suite = _public_rag_suite(row)
        corpus, documents = capture_corpus(db, suite['base_id'])
        cases = snapshot_cases(suite['cases'], documents)
        embedding = state.knowledge_embedding.binding(db, get_state(db, suite['base_id']))
    provider = embedding.settings.provider if embedding.settings and embedding.ready else 'off'
    if provider == 'remote' and any(mode != 'lexical' for mode in suite['modes']) and not payload.acknowledged:
        raise HTTPException(422, '请确认本次评测的查询可发送到已配置的远程 Embedding 服务')
    snapshot = {**suite, **corpus, 'cases': cases, 'embedding_space': embedding.space_id, 'embedding_provider': provider}

    async def runner(case):
        return await run_rag_case(state, snapshot, case)

    return _enqueue(state, 'rag', snapshot, cases, runner, timeout=95)


def _enqueue(state, kind, snapshot, cases, runner, *, timeout):
    try:
        run_id = state.evaluation_service.start(kind, snapshot, cases, runner, timeout=timeout)
    except RunBusy:
        raise HTTPException(409, '已有评测正在运行，请等待完成或取消。') from None
    return {'id': run_id}


@router.get('/runs/{run_id}')
def get_run(run_id: str, request: Request):
    run = read_run(request.app.state.database_path, run_id)
    if run is None or run['kind'] == 'task':
        raise HTTPException(404, '评测记录不存在')
    if run['kind'] == 'rag':
        snapshot = run['snapshot']
        run['rag_summary'] = summarize(snapshot['modes'], run['results'], total=len(snapshot['cases']))
    return run


@router.post('/runs/{run_id}/cancel')
async def cancel_run(run_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        if db.execute("SELECT 1 FROM evaluation_runs WHERE id=? AND kind='task'", (run_id,)).fetchone():
            raise HTTPException(404, '评测记录不存在')
    if not await request.app.state.evaluation_service.cancel(run_id):
        raise HTTPException(409, '评测不存在或已结束')
    return {'cancelled': True}


@router.delete('/runs/{run_id}', status_code=204)
def delete_run(run_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute("SELECT status FROM evaluation_runs WHERE id=? AND kind<>'task'", (run_id,)).fetchone()
        if row is None:
            raise HTTPException(404, '评测记录不存在')
        if row['status'] in ACTIVE:
            raise HTTPException(409, '请先结束该评测')
        db.execute('DELETE FROM evaluation_runs WHERE id=?', (run_id,))
    return Response(status_code=204)
