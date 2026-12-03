import json
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from backend.app.db import database_connection
from backend.app.evaluation.agent import describe_target, load_target
from backend.app.evaluation.service import RunBusy
from backend.app.evaluation.store import ACTIVE, read_run
from backend.app.evaluation.tasks import MAX_DIMENSIONS, judge_revision, read_judge, run_task_case, summarize_task


router = APIRouter(prefix='/api/evaluations/tasks', tags=['evaluations'])
Identifier = Annotated[str, Field(min_length=1, max_length=100)]
Revision = Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]


class TaskStart(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    agent_id: Identifier
    agent_revision: Revision
    judge_model_id: Identifier
    judge_revision: Revision
    dataset_id: Identifier
    dimension_ids: list[Identifier] = Field(min_length=1, max_length=MAX_DIMENSIONS)
    acknowledged: Literal[True]

    @field_validator('dimension_ids')
    @classmethod
    def unique_dimensions(cls, value):
        if len(set(value)) != len(value):
            raise ValueError('评分维度不能重复')
        return value


def _task_or_404(request, task_id):
    task = read_run(request.app.state.database_path, task_id)
    if task is None or task['kind'] != 'task':
        raise HTTPException(404, '测评任务不存在')
    return task


@router.get('/options')
def task_options(request: Request):
    with database_connection(request.app.state.database_path) as db:
        agents = []
        for row in db.execute('SELECT id FROM agents WHERE model_config_id IS NOT NULL ORDER BY name,id'):
            agent = load_target(db, row['id'])
            if agent['model'] and agent['base_url']:
                agents.append({key: agent[key] for key in ('id', 'name', 'model', 'base_url')} |
                              {'revision': describe_target(agent)['target_revision']})
        models = [{**row, 'revision': judge_revision(row)} for row in map(dict, db.execute(
            'SELECT id,name,model,base_url FROM model_configs ORDER BY name,id')) if row['model'] and row['base_url']]
        datasets = [dict(row) for row in db.execute('''SELECT id,name,json_array_length(cases_json) AS case_count
                                                      FROM evaluation_datasets ORDER BY creation_order DESC''')]
        dimensions = [dict(row) for row in db.execute('SELECT id,name,scenario_type FROM evaluation_dimensions ORDER BY rowid')]
    return {'agents': agents, 'models': models, 'datasets': datasets, 'dimensions': dimensions, 'max_dimensions': MAX_DIMENSIONS}


@router.get('')
def list_tasks(request: Request):
    with database_connection(request.app.state.database_path) as db:
        return [dict(row) for row in db.execute('''SELECT id,status,created_at,finished_at,
            json_extract(snapshot_json,'$.name') AS name, json_extract(snapshot_json,'$.agent_name') AS agent_name,
            json_extract(snapshot_json,'$.dataset_name') AS dataset_name,
            json_array_length(snapshot_json,'$.cases') AS total, json_array_length(results_json) AS finished
            FROM evaluation_runs WHERE kind='task' ORDER BY rowid DESC''')]


@router.post('', status_code=202)
async def start_task(payload: TaskStart, request: Request):
    state = request.app.state
    with database_connection(state.database_path) as db:
        db.execute('BEGIN')
        agent = load_target(db, payload.agent_id)
        target = describe_target(agent)
        judge = read_judge(db, payload.judge_model_id)
        if (not agent['base_url'] or not agent['model'] or target['target_revision'] != payload.agent_revision
                or not judge or not judge['base_url'] or not judge['model'] or judge_revision(judge) != payload.judge_revision):
            raise HTTPException(409, 'Agent 或评分模型配置已变更，请重新打开创建窗口并确认。')
        dataset = db.execute('SELECT name,cases_json FROM evaluation_datasets WHERE id=?', (payload.dataset_id,)).fetchone()
        if dataset is None:
            raise HTTPException(404, '测评集不存在')
        dimensions = []
        for dimension_id in payload.dimension_ids:
            dimension = db.execute('SELECT id,name,description,prompt FROM evaluation_dimensions WHERE id=?', (dimension_id,)).fetchone()
            if dimension is None:
                raise HTTPException(404, '所选测评维度不存在')
            dimensions.append(dict(dimension))
        cases = [{'id': str(index), 'name': f'用例 {index}', **item}
                 for index, item in enumerate(json.loads(dataset['cases_json']), 1)]
    try:
        configured = all(state.secret_store.get(f'model:{model_id}:api_key')
                         for model_id in {agent['model_config_id'], judge['id']})
    except Exception:
        raise HTTPException(503, '无法读取本机模型凭据，请检查配置后重试。') from None
    if not configured:
        raise HTTPException(409, '请先为 Agent 模型和评分模型配置 API 密钥。')
    snapshot = {**target, 'name': payload.name, 'dataset_id': payload.dataset_id, 'dataset_name': dataset['name'],
                'judge_model_id': judge['id'], 'judge_name': judge['name'], 'judge_model': judge['model'],
                'judge_revision': payload.judge_revision, 'dimensions': dimensions, 'cases': cases}

    async def runner(case):
        return await run_task_case(request, snapshot, case)

    try:
        task_id = state.evaluation_service.start('task', snapshot, cases, runner, timeout=180)
    except RunBusy:
        raise HTTPException(409, '已有评测正在运行，请等待完成或取消后重试。') from None
    return {'id': task_id}


@router.get('/{task_id}')
def task_detail(task_id: str, request: Request):
    task = _task_or_404(request, task_id)
    snapshot = task['snapshot']
    results = task['results']
    return {key: task[key] for key in ('id', 'status', 'created_at', 'finished_at')} | {
        **{key: snapshot[key] for key in ('name', 'agent_name', 'dataset_name', 'judge_name', 'judge_model', 'cases')},
        'total': len(snapshot['cases']), 'finished': len(results), 'results': results,
        'report': summarize_task(snapshot, results) if task['status'] not in ACTIVE else None,
    }


@router.post('/{task_id}/cancel')
async def cancel_task(task_id: str, request: Request):
    _task_or_404(request, task_id)
    if not await request.app.state.evaluation_service.cancel(task_id):
        raise HTTPException(409, '任务已结束，无法取消。')
    return {'cancelled': True}


@router.delete('/{task_id}', status_code=204)
def delete_task(task_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        db.execute('BEGIN IMMEDIATE')
        task = db.execute("SELECT status FROM evaluation_runs WHERE id=? AND kind='task'", (task_id,)).fetchone()
        if task is None:
            raise HTTPException(404, '测评任务不存在')
        if task['status'] in ACTIVE:
            raise HTTPException(409, '请先结束该任务。')
        db.execute("DELETE FROM evaluation_runs WHERE id=? AND kind='task'", (task_id,))
    return Response(status_code=204)
