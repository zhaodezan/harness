import hashlib
import json
from contextlib import aclosing

from fastapi import HTTPException

from backend.app.db import database_connection
from backend.app.evaluation.types import MAX_ROUNDS
from backend.app.kb.storage import get_state
from backend.app.routes.debug import DebugConfig, DebugRequest, prepare_debug_run
from backend.app.runtime.knowledge_tool import require_knowledge_base

KNOWLEDGE = 'search_knowledge_base'
SKILL_RESOURCE = 'skill:read_resource'


def load_target(db, agent_id):
    row = db.execute('''SELECT a.id,a.name,a.model_config_id,a.mode,a.system_prompt,a.context_window,a.max_rounds,
        a.prompt_variables_json,a.selected_skills_json,a.selected_knowledge_bases_json,m.model,m.base_url
        FROM agents a LEFT JOIN model_configs m ON m.id=a.model_config_id WHERE a.id=?''', (agent_id,)).fetchone()
    if row is None:
        raise HTTPException(404, 'Agent 不存在')
    return dict(row)


def describe_target(target):
    fingerprint = hashlib.sha256(json.dumps(target, sort_keys=True).encode()).hexdigest()
    rounds = target['max_rounds']
    return {'agent_id': target['id'], 'agent_name': target['name'], 'model': target['model'], 'mode': target['mode'],
            'max_rounds': MAX_ROUNDS if rounds == -1 else min(MAX_ROUNDS, rounds), 'target_revision': fingerprint}


def validate_case(db, agent_id, case):
    if case['knowledge_base_id'] is not None:
        require_knowledge_base(db, case['knowledge_base_id'], agent_id)
    for check in case['checks']:
        if check['kind'] == 'source_document' and not db.execute(
            'SELECT 1 FROM knowledge_documents WHERE id=? AND knowledge_base_id=?',
            (check['value'], case['knowledge_base_id']),
        ).fetchone():
            raise HTTPException(422, '引用条件必须选择本题所选知识库中的文档')


def _blocked_checks(case, target):
    allowed = set()
    if json.loads(target['selected_skills_json']):
        allowed.add(SKILL_RESOURCE)
    if case['knowledge_base_id']:
        allowed.add(KNOWLEDGE)
    return [check['value'] for check in case['checks'] if check['kind'] == 'tool_succeeds' and check['value'] not in allowed]


def grade_checks(checks, answer, tools, sources):
    successful = {tool['name'] for tool in tools if tool['success']}
    documents = {source['document_id'] for source in sources}
    checks_out = []
    for check in checks:
        kind, value = check['kind'], check['value']
        passed = (value.casefold() in answer.casefold() if kind == 'answer_contains' else
                  value in successful if kind == 'tool_succeeds' else value in documents)
        checks_out.append({**check, 'passed': passed})
    return checks_out


async def run_agent_case(request, snapshot, case):
    state = request.app.state
    with database_connection(state.database_path) as db:
        try:
            target = load_target(db, snapshot['agent_id'])
            validate_case(db, snapshot['agent_id'], case)
            base_id = case['knowledge_base_id']
            space = state.knowledge_embedding.binding(db, get_state(db, base_id)).space_id if base_id else None
        except HTTPException:
            return {'status': 'blocked', 'reason': '评测对象、文档或知识库授权已变更，请检查后重新运行。'}
    if describe_target(target)['target_revision'] != snapshot['target_revision']:
        return {'status': 'blocked', 'reason': 'Agent 或模型配置已变更，请重新确认并运行。'}
    if (case['knowledge_base_id'] and case['knowledge_search_mode'] != 'lexical'
            and space != snapshot.get('embedding_spaces', {}).get(base_id, snapshot.get('embedding_space'))):
        return {'status': 'blocked', 'reason': 'Embedding 配置已变更，请重新确认并运行。'}
    if blocked := _blocked_checks(case, target):
        return {'status': 'blocked', 'reason': '评测策略或该用例的选库不允许这些工具：' + '、'.join(blocked)}

    payload = DebugRequest(config=DebugConfig(
        model_config_id=target['model_config_id'], mode=target['mode'], system_prompt=target['system_prompt'],
        context_window=target['context_window'], max_rounds=snapshot['max_rounds'],
        prompt_variables=json.loads(target['prompt_variables_json']),
        selected_skills=json.loads(target['selected_skills_json']),
        selected_knowledge_bases=json.loads(target['selected_knowledge_bases_json']),
    ), messages=[{'role': 'user', 'content': case['prompt']}], knowledge_base_id=case['knowledge_base_id'],
       knowledge_search_mode=case['knowledge_search_mode'])
    try:
        response = await prepare_debug_run(snapshot['agent_id'], payload, request, evaluation=True,
                                           expected_model=(target['base_url'], target['model']))
    except HTTPException as exc:
        return {'status': 'error', 'reason': str(exc.detail)}

    answer, done, reason = '', False, None
    usage, usage_complete = None, True
    tools, sources = [], []
    async with aclosing(response.body_iterator) as stream:
        async for frame in stream:
            event_line, data_line, *_ = frame.split('\n')
            event, data = event_line.removeprefix('event: '), json.loads(data_line.removeprefix('data: '))
            if event == 'delta':
                answer += data['text']
                if len(answer) > 32000:
                    answer = answer[:32000]
                    reason = '回答超过评测长度限制'
                    break
            elif event == 'usage':
                if 'input_tokens' in data and 'output_tokens' in data:
                    totals = usage or {'input_tokens': 0, 'output_tokens': 0}
                    usage = {key: total + data[key] for key, total in totals.items()}
                else:
                    usage_complete = False
            elif event == 'knowledge_sources':
                sources = [{key: source[key] for key in ('base_id', 'document_id', 'filename', 'locator')}
                           for source in data['sources']]
            elif event == 'trace' and len(tools) < 200:
                if data['event_type'] == 'tool_completed':
                    tools.append({'name': data['tool_details']['tool_name'], 'status': data['status'],
                                  'success': data['status'] == 'completed'})
                elif data['event_type'] == 'knowledge_retrieval':
                    tools.append({'name': data['tool_name'], 'status': data['status'],
                                  'success': data['status'] in {'completed', 'empty', 'partial', 'degraded'}})
            elif event == 'done':
                done = True
            elif event == 'error':
                reason = data.get('message') or 'Agent 运行失败'
    checks = grade_checks(case['checks'], answer, tools, sources)
    return {'status': ('passed' if all(check['passed'] for check in checks) else 'failed') if done else 'error',
            'reason': None if done else reason or 'Agent 未返回完整结果', 'answer': answer, 'tools': tools,
            'sources': sources, 'usage': usage if usage_complete else None, 'checks': checks}
