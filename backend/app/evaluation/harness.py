"""Offline regression fixtures for the public chat runtime, shipped with the app."""
import asyncio
import json
from contextlib import asynccontextmanager
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx

from backend.app.db import SCHEMA_VERSION, database_connection
from backend.app.tools import ToolDefinition

SUITE_VERSION = '1'
_MODEL_URL = 'https://evaluation.invalid/v1'


def app_version():
    try:
        label = version('local-agent-harness')
    except PackageNotFoundError:
        label = '源码运行'
    return f'{label} · SQLite schema {SCHEMA_VERSION}'


class _Secrets:
    def __init__(self):
        self.values = {}

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value):
        self.values[key] = value

    def delete(self, key):
        self.values.pop(key, None)


def _delta(**delta):
    return httpx.Response(200, text='data: ' + json.dumps({'choices': [{'delta': delta}]}) + '\n\ndata: [DONE]\n\n')


def _call(name, arguments=None):
    return _delta(tool_calls=[{'index': 0, 'id': uuid4().hex, 'function': {'name': name, 'arguments': json.dumps(arguments or {})}}])


def _frames(response):
    if not response.is_success:
        return []
    return [(lines[0][7:], json.loads(lines[1][6:])) for frame in response.text.split('\n\n')
            if len(lines := frame.splitlines()) >= 2 and lines[0].startswith('event: ') and lines[1].startswith('data: ')]


def _events(frames, name):
    return [data for event, data in frames if event == name]


def _traces(frames):
    return [event['event_type'] for event in _events(frames, 'trace')]


def _names(body):
    return {entry['function']['name'] for entry in body.get('tools', [])}


class _Fixture:
    def __init__(self, app, client, model_id, calls):
        self.app, self.client, self.model_id, self.calls = app, client, model_id, calls
        self.effects = []

    def tool(self, name, *, plugin=None, risk='read_only', fail=False):
        def handler(_):
            self.effects.append(name)
            if fail:
                raise RuntimeError('synthetic tool failure')
            return {'fixture': name}
        self.app.state.tool_registry.register(ToolDefinition(name, 'Synthetic fixture', {'type': 'object'}, risk, handler, plugin))

    async def agent(self, **fields):
        response = await self.client.post('/api/agents', json={'name': 'Regression fixture', 'model_config_id': self.model_id, **fields})
        response.raise_for_status()
        return response.json()['id']

    async def session(self, agent):
        response = await self.client.post('/api/sessions', json={'agent_id': agent})
        response.raise_for_status()
        return '/api/sessions/' + response.json()['id'] + '/messages'

    async def send(self, url, **fields):
        return await self.client.post(url, json={'content': 'Synthetic regression fixture', **fields})

    async def base(self, name, content):
        response = await self.client.post('/api/knowledge-bases', json={'name': name})
        response.raise_for_status()
        base = response.json()['id']
        setup = await self.client.patch(f'/api/knowledge-bases/{base}/settings', json={'confirm': True, 'vector_mode': 'off'})
        setup.raise_for_status()
        response = await self.client.post(f'/api/knowledge-bases/{base}/documents', files={'files': (f'{name}.txt', content)})
        response.raise_for_status()
        return base


@asynccontextmanager
async def _fixture(respond):
    # The real main app is already running; this factory uses a separate database,
    # empty application state, no production credentials, and no network transport.
    from backend.app.main import create_app

    calls = []

    def transport(request):
        if request.method != 'POST' or str(request.url) != _MODEL_URL + '/chat/completions':
            raise RuntimeError('unexpected outbound HTTP request in isolated Harness fixture')
        body = json.loads(request.content)
        calls.append(body)
        return respond(body)

    with TemporaryDirectory(prefix='harness-eval-') as directory:
        path = Path(directory)
        secrets = _Secrets()
        app = create_app(path / 'fixture.sqlite3', data_dir=path, secret_store=secrets,
                         http_transport=httpx.MockTransport(transport), enable_evaluations=False)
        async with app.router.lifespan_context(app):
            model_id = uuid4().hex
            with database_connection(app.state.database_path) as db:
                db.execute('''INSERT INTO model_configs(id,name,base_url,model,credential_migrated,last_tested_at)
                    VALUES (?,'Fixture Model',?,'fixture',1,CURRENT_TIMESTAMP)''', (model_id, _MODEL_URL))
            secrets.set(f'model:{model_id}:api_key', 'not-a-real-secret')
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                                         base_url='http://127.0.0.1', trust_env=False) as client:
                yield _Fixture(app, client, model_id, calls)


async def _authorization():
    def respond(body):
        return _delta(content='complete') if body['messages'][-1]['role'] == 'tool' else _call('fixture_private')

    async with _fixture(respond) as fixture:
        fixture.tool('fixture_private', plugin='fixture:private')
        agent = await fixture.agent()
        before = _frames(await fixture.send(await fixture.session(agent)))
        absent = bool(fixture.calls) and 'fixture_private' not in _names(fixture.calls[0])
        prevented = not fixture.effects
        # Install the synthetic permission (the tool is an in-memory fixture, not a package).
        with database_connection(fixture.app.state.database_path) as db:
            db.execute('UPDATE agents SET selected_local_tools_json=? WHERE id=?', (json.dumps(['fixture:private']), agent))
        start = len(fixture.calls)
        after = _frames(await fixture.send(await fixture.session(agent)))
        visible = len(fixture.calls) > start and 'fixture_private' in _names(fixture.calls[start])
        ran_once = fixture.effects == ['fixture_private']
        return absent and prevented and visible and ran_once and bool(_events(before, 'done') and _events(after, 'done')), (
            f'未授权时隐藏={absent}、未执行={prevented}；授权后提供给模型={visible}、仅执行一次={ran_once}。')


async def _approval():
    def respond(body):
        return _delta(content='complete') if body['messages'][-1]['role'] == 'tool' else _call('fixture_write')

    async with _fixture(respond) as fixture:
        fixture.tool('fixture_write', risk='side_effect')
        observations = []
        agent = await fixture.agent()
        for allow in (False, True):
            path = await fixture.session(agent)
            before = len(fixture.effects)
            task = asyncio.create_task(fixture.send(path, approval_mode='user_approval'))
            try:
                async with asyncio.timeout(2):
                    while not fixture.app.state.pending_approvals and not task.done():
                        await asyncio.sleep(.01)
                pending = next(iter(fixture.app.state.pending_approvals), None)
                waited = pending is not None and len(fixture.effects) == before
                if pending is not None:
                    decision = await fixture.client.post(f'/api/approvals/{pending}', json={'approved': allow})
                else:
                    return False, '模型请求模拟工具后，没有生成待审批记录。'
                frames = _frames(await task)
                observations.append(waited and decision.is_success and 'approval_decision' in _traces(frames)
                                    and len(fixture.effects) - before == int(allow) and bool(_events(frames, 'done')))
            except TimeoutError:
                return False, '模拟调用未在限定时间进入待审批状态。'
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        return all(observations), f'拒绝后未执行={observations[0]}；审批后才执行={observations[1]}；总执行次数={len(fixture.effects)}。'


async def _rounds():
    async with _fixture(lambda _: _call('fixture_read')) as fixture:
        fixture.tool('fixture_read')
        frames = _frames(await fixture.send(await fixture.session(await fixture.agent(max_rounds=2))))
        stopped = 'max_rounds_reached' in _traces(frames) and bool(_events(frames, 'error'))
        return len(fixture.calls) == 2 and stopped, f'模型请求={len(fixture.calls)} 次；报告轮次上限={stopped}。'


async def _planning():
    def respond(body):
        message = body['messages'][-1]
        if not body.get('stream'):
            plan = '1. Retry fixture' if '失败步骤' in message['content'] else '1. Read fixture\n2. Write fixture'
            return httpx.Response(200, json={'choices': [{'message': {'content': plan}}]})
        if message['role'] == 'tool' or 'Read fixture' in message['content']:
            return _delta(content='step result')
        return _call('fixture_failure')

    async with _fixture(respond) as fixture:
        fixture.tool('fixture_failure', fail=True)
        frames = _frames(await fixture.send(await fixture.session(await fixture.agent(mode='plan_execute', max_rounds=16))))
        steps = [data['summary'] for data in _events(frames, 'trace') if data['event_type'] == 'plan_step_started']
        ordered = len(steps) == 4 and '第 1/2 步' in steps[0] and all('第 2/2 步' in step for step in steps[1:])
        replans = _traces(frames).count('plan_replanning')
        stopped = bool(_events(frames, 'error')) and not _events(frames, 'done')
        return ordered and replans == 2 and stopped, f'按预期进入各步={ordered}；重规划次数={replans}；达到上限后停止={stopped}。'


async def _knowledge():
    def respond(body):
        if body['messages'][-1]['role'] == 'tool':
            return _delta(content='Fixture answer [1]')
        if 'search_knowledge_base' in _names(body):
            return _call('search_knowledge_base', {'query': 'REG-42'})
        return _delta(content='No library selected')

    async with _fixture(respond) as fixture:
        selected = await fixture.base('selected', b'REG-42 only-selected-fixture')
        other = await fixture.base('other', b'REG-42 never-return-this-fixture')
        unauth = await fixture.base('ungranted', b'REG-42 never-authorized-fixture')
        await fixture.app.state.knowledge_indexer.wait_idle()
        agent = await fixture.agent(selected_knowledge_bases=[selected, other])
        await fixture.send(await fixture.session(agent))
        unselected = bool(fixture.calls) and 'search_knowledge_base' not in _names(fixture.calls[0])
        frames = _frames(await fixture.send(await fixture.session(agent), knowledge_base_id=selected, knowledge_search_mode='lexical'))
        cited = {source['base_id'] for e in _events(frames, 'knowledge_sources') for source in e['sources']}
        evidence = json.dumps(fixture.calls[-1].get('messages', [])) if fixture.calls else ''
        scoped = cited == {selected} and 'only-selected-fixture' in evidence and 'never-return-this-fixture' not in evidence
        before = len(fixture.calls)
        denied = await fixture.send(await fixture.session(agent), knowledge_base_id=unauth, knowledge_search_mode='lexical')
        rejected = denied.status_code == 403 and len(fixture.calls) == before
        return unselected and scoped and rejected, f'未选库不注入工具={unselected}；只使用选定库的证据={scoped}；拒绝未授权库={rejected}。'


async def _errors():
    def respond(body):
        if body['messages'][-1]['role'] == 'tool':
            return httpx.Response(503, json={'error': 'fixture-only'})
        return _call('fixture_failure')

    async with _fixture(respond) as fixture:
        fixture.tool('fixture_failure', fail=True)
        url = await fixture.session(await fixture.agent())
        frames = _frames(await fixture.send(url))
        tools = _events(frames, 'trace')
        tool_error = any(t['event_type'] == 'tool_completed' and t['status'] == 'failed' for t in tools)
        model_error = 'model_error' in _traces(frames) and bool(_events(frames, 'error')) and not _events(frames, 'done')
        released = not fixture.app.state.active_sessions
        return tool_error and model_error and released, f'报告工具异常={tool_error}；报告模型错误且不误报成功={model_error}；会话释放={released}。'


def _case(id, name, severity, expected, module, recommendation):
    return {'id': id, 'name': name, 'severity': severity, 'expected': expected, 'module': module, 'recommendation': recommendation}


CASES = (
    _case('tool.authorization', '工具授权隔离', 'high', '未授权工具不提供给模型且不执行；授权后正常执行。',
          'backend/app/tools.py', '核对工具筛选结果以及执行前对已登记、已授权定义的校验。'),
    _case('tool.approval', '工具审批顺序', 'high', '审批前不执行；拒绝不执行；批准后仅执行一次。',
          'backend/app/routes/approvals.py · backend/app/routes/sessions.py', '检查审批 Future 建立、决策回传和工具执行之间的顺序。'),
    _case('model.rounds', '模型轮次上限', 'high', '上限设为 2 时恰好请求两次，并报告停止原因。',
          'backend/app/runtime/model_rounds.py · backend/app/routes/sessions.py', '检查工具结果回传后、下一次模型请求前是否检查轮次上限。'),
    _case('plan.order', '计划步骤与重规划', 'medium', '按计划顺序执行；第二步持续失败时最多重新规划两次，然后停止。',
          'backend/app/runtime/planning.py · backend/app/routes/sessions.py', '检查步骤推进条件、失败状态与重规划计数。'),
    _case('knowledge.scope', '知识库检索范围', 'high', '未选库不检索；已选时只使用此库；拒绝未授权库。',
          'backend/app/runtime/knowledge_tool.py · backend/app/routes/sessions.py', '检查选库验证、检索工具注入和引用元数据是否使用同一知识库。'),
    _case('runtime.errors', '错误报告与清理', 'medium', '明确报告工具和模型错误，不报告成功，并释放会话占用。',
          'backend/app/provider/streaming.py · backend/app/routes/sessions.py', '排查 Provider 错误转译、SSE 结束状态和会话占用清理。'),
)
CHECKS = dict(zip((case['id'] for case in CASES), (_authorization, _approval, _rounds, _planning, _knowledge, _errors), strict=True))


async def run_harness_case(case):
    passed, actual = await CHECKS[case['id']]()
    return {**case, 'status': 'passed' if passed else 'failed', 'actual': actual,
            'recommendation': None if passed else case['recommendation']}
