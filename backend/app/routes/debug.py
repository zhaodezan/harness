import asyncio
import json
import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from fastapi.responses import StreamingResponse

from backend.app.chat_images import MAX_IMAGES, collect_skill_images, public_images
from backend.app.db import database_connection
from backend.app.kb.types import SearchMode
from backend.app.routes.knowledge_bases import original_response
from backend.app.runtime.knowledge_tool import KNOWLEDGE_TOOL, KnowledgeTurn, require_knowledge_base
from backend.app.prompts import render_prompt
from backend.app.provider.openai_compatible import ProviderError
from backend.app.provider.streaming import stream_chat_events
from backend.app.runtime.planning import parse_plan_steps
from backend.app.skills import discover_skills
from backend.app.runtime.skill_context import build_skill_context, read_skill_resource, read_skill_script, skill_resource_tool, skill_script_tool
from backend.app.runtime.a2a import DelegationBudget
from backend.app.runtime.skill_cli import execute_skill_cli, skill_cli_display_arguments, skill_cli_enabled, skill_cli_tool
from backend.app.runtime.sandbox_tools import sandbox_code_tool, execute_generated_code, execute_skill_script, generated_code_approval
from backend.app.routes.workspaces import WorkspaceChoice, debug_workspace, validate_execution_mode
from backend.app.runtime.windows_tool import use_tool_workspace
from backend.app.runtime.docker_sandbox import DockerSandboxUnavailable
from backend.app.runtime.windows_tool import WindowsToolError
from backend.app.runtime.model_rounds import ModelRoundCounter, MaxRoundsExceeded
from backend.app.runtime.tool_trace import encode_trace_payload, tool_trace_details
from backend.app.runtime.approval_policy import ApprovalMode, DEFAULT_APPROVAL_MODE, should_wait_for_approval
from backend.app.tools import ApprovalRequired, chat_tool_requires_approval, filter_tools_for_agent, model_tool_names

router = APIRouter(prefix="/api/agents", tags=["agent debug"])


class DebugMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=100_000)


class DebugConfig(BaseModel):
    model_config_id: str = Field(min_length=32, max_length=32)
    mode: Literal["react", "plan_execute"] = "react"
    context_window: int = Field(default=32768, ge=1024, le=2_000_000)
    system_prompt: str = Field(default="", max_length=20000)
    prompt_variables: dict[str, str] = Field(default_factory=dict, max_length=50)
    selected_skills: list[str] = Field(default_factory=list, max_length=50)
    selected_mcp_tools: list[str] = Field(default_factory=list, max_length=100)
    selected_local_tools: list[str] = Field(default_factory=list, max_length=100)
    selected_knowledge_bases: list[str] = Field(default_factory=list, max_length=100)
    selected_database_connections: list[str] = Field(default_factory=list, max_length=100)
    selected_agents: list[str] = Field(default_factory=list, max_length=20)
    sandbox_code_enabled: bool = False
    max_rounds: int = Field(default=500, strict=True, ge=-1, le=10000)

    @field_validator("max_rounds")
    @classmethod
    def valid_max_rounds(cls, value: int) -> int:
        if value != -1 and not 1 <= value <= 10000:
            raise ValueError("最大轮次必须为 -1 或 1 到 10000 的整数")
        return value


class DebugRequest(BaseModel):
    knowledge_base_id: str | None = Field(default=None, max_length=100)
    knowledge_search_mode: SearchMode = 'hybrid'
    config: DebugConfig
    messages: list[DebugMessage] = Field(min_length=1, max_length=40)
    workspace: WorkspaceChoice | None = None
    approval_mode: ApprovalMode = DEFAULT_APPROVAL_MODE


def _frame(event: str, payload: dict) -> str:
    encoded = encode_trace_payload(payload) if event in {'trace', 'images'} else json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    return f"event: {event}\ndata: {encoded}\n\n"


@router.get('/{agent_id}/debug/sources/{base_id}/{document_id}/{revision}')
def open_debug_source(agent_id: str, base_id: str, document_id: str, revision: int, request: Request):
    with database_connection(request.app.state.database_path) as db:
        require_knowledge_base(db, base_id, agent_id)
        row = db.execute('SELECT * FROM knowledge_documents WHERE id=? AND knowledge_base_id=? AND content_revision=?',
                         (document_id, base_id, revision)).fetchone()
        if not row:
            raise HTTPException(404, '文档已删除或已替换')
        return original_response(request.app.state, row)


@router.post("/{agent_id}/debug")
async def debug_agent(agent_id: str, payload: DebugRequest, request: Request):
    return await prepare_debug_run(agent_id, payload, request)


async def prepare_debug_run(agent_id: str, payload: DebugRequest, request: Request, *, evaluation=False, expected_model=None):
    if not evaluation:
        await validate_execution_mode(request, payload.workspace.execution_mode if payload.workspace else 'local')
    config = payload.config
    with database_connection(request.app.state.database_path) as connection:
        agent_exists = connection.execute("SELECT 1 FROM agents WHERE id=?", (agent_id,)).fetchone()
        if agent_exists is None:
            raise HTTPException(status_code=404, detail="Agent 不存在")
        model = connection.execute(
            "SELECT base_url,model FROM model_configs WHERE id=?", (config.model_config_id,)
        ).fetchone()
        if payload.knowledge_base_id is not None:
            require_knowledge_base(connection, payload.knowledge_base_id, agent_id, config.selected_knowledge_bases)
    knowledge = (KnowledgeTurn(request.app.state, agent_id, payload.knowledge_base_id, payload.knowledge_search_mode,
                               config.context_window, config.selected_knowledge_bases) if payload.knowledge_base_id is not None else None)
    if model is None or not model["base_url"] or not model["model"]:
        raise HTTPException(status_code=409, detail="调试配置引用的 Model 不存在或配置不完整")
    if expected_model is not None and (model['base_url'], model['model']) != expected_model:
        raise HTTPException(409, 'Agent 模型服务地址或模型标识已变更，请重新确认后运行。')
    api_key = request.app.state.secret_store.get(f"model:{config.model_config_id}:api_key")
    if not api_key:
        raise HTTPException(status_code=409, detail="请先为调试配置所选 Model 保存 API 密钥")

    try:
        messages = []
        if config.system_prompt:
            messages.append({"role": "system", "content": render_prompt(config.system_prompt, config.prompt_variables)})
        skill_context = build_skill_context(
            config.selected_skills, request.app.state.plugin_store.list_skills(), [],
            next((item.content for item in reversed(payload.messages) if item.role == "user"), ""),
        )
        messages.extend(skill_context.messages)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    messages.extend(item.model_dump() for item in payload.messages)
    registry = request.app.state.tool_registry
    registered_tools = [] if evaluation else filter_tools_for_agent(
        registry.list(), config.selected_mcp_tools, config.selected_local_tools,
        config.selected_database_connections,
    )
    registry_snapshot = {tool["name"]: registry.get_definition(tool["name"]) for tool in registered_tools}
    skill_tool = skill_resource_tool(registered_tools) if skill_context.loaded else None
    if skill_tool:
        registered_tools.append(skill_tool)
    script_tool = skill_script_tool(registered_tools) if skill_context.loaded and not evaluation else None
    if script_tool:
        registered_tools.append(script_tool)
    agent_row = workspace = None
    if not evaluation:
        with database_connection(request.app.state.database_path) as connection:
            agent_row = connection.execute("SELECT selected_agents_json,sandbox_code_enabled FROM agents WHERE id=?", (agent_id,)).fetchone()
            workspace = debug_workspace(
                connection, request, payload.workspace,
                sandbox_validated_mode=(
                    payload.workspace.execution_mode
                    if payload.workspace and payload.workspace.execution_mode == 'sandbox'
                    else None
                ),
            )
    model_rounds = ModelRoundCounter(config.max_rounds)
    cli_tool = None
    if script_tool and skill_cli_enabled(request.app.state, workspace):
        cli_tool = skill_cli_tool(registered_tools)
        registered_tools.append(cli_tool)
    saved_agents = set(json.loads(agent_row["selected_agents_json"] or "[]")) if agent_row else set()
    allowed_agents = [target for target in config.selected_agents if target in saved_agents]
    code_enabled = bool(config.sandbox_code_enabled and agent_row and agent_row["sandbox_code_enabled"])
    delegation_tool = None
    if not evaluation:
        delegation_tool, _ = request.app.state.a2a_service.create_delegate_tool(
            agent_id, allowed_agents, registered_tools
        )
    if delegation_tool:
        registered_tools.append(delegation_tool)
    code_tool = sandbox_code_tool(registered_tools, mode=workspace['execution_mode']) if code_enabled else None
    if code_tool:
        registered_tools.append(code_tool)
    knowledge_tool = None
    if knowledge is not None:
        knowledge_tool = {**KNOWLEDGE_TOOL}
        if any(tool['name'] == knowledge_tool['name'] for tool in registered_tools):
            knowledge_tool['name'] = 'internal:search_knowledge_base'
        registered_tools.append(knowledge_tool)
    provider_names = model_tool_names([tool["name"] for tool in registered_tools])
    reverse_names = {provider: original for original, provider in provider_names.items()}
    provider_tools = [{"type": "function", "function": {
        "name": provider_names[tool["name"]], "description": tool["description"], "parameters": tool["input_schema"],
    }} for tool in registered_tools]

    async def event_stream():
        execution_messages = list(messages)
        answer = []
        delegation_budget = DelegationBudget([agent_id])
        tool_event_id = 0
        images: list[dict] = []
        image_sources = set()

        def trace(event_type: str, status: str, summary: str, **details) -> str:
            return _frame("trace", {"event_type": event_type, "status": status, "summary": summary, **details})

        try:
            yield trace("run_started", "running", f"调试运行开始 · 模型：{model['model']}")
            yield _frame("trace", skill_context.trace())
            steps = [None]
            if config.mode == "plan_execute":
                planning_messages = [
                    {"role": "system", "content": "请仅制定一个简洁、可执行的分步计划；不要执行计划，不要调用工具。以编号列表输出。"},
                    *messages,
                ]
                plan_parts = []
                reported_usage = None
                model_rounds.start_call()
                async for planning_event in stream_chat_events(
                    request.app.state.http_client, base_url=model["base_url"], model=model["model"],
                    api_key=api_key, messages=planning_messages, tools=[],
                ):
                    if planning_event["type"] == "text":
                        plan_parts.append(planning_event["text"])
                    elif evaluation and planning_event['type'] == 'usage':
                        reported_usage = planning_event
                if evaluation:
                    yield _frame('usage', reported_usage or {})
                plan_text = "".join(plan_parts).strip()
                try:
                    steps = parse_plan_steps(plan_text)
                except ValueError as error:
                    raise ProviderError(str(error)) from None
                yield _frame("plan", {"plan": plan_text, "revised": False})
                execution_messages.append({"role": "assistant", "content": f"执行计划：\n{plan_text}"})
            for step_index, step in enumerate(steps, start=1):
                if step is not None:
                    yield trace("plan_step_started", "running", f"正在执行第 {step_index}/{len(steps)} 步")
                    execution_messages.append({
                        "role": "user",
                        "content": f"现在只执行计划第 {step_index} 步：{step}。完成后简要报告；不要提前执行后续步骤。",
                    })
                while True:
                    model_rounds.start_call()
                    calls = []
                    reported_usage = None
                    async for event in stream_chat_events(
                        request.app.state.http_client, base_url=model["base_url"], model=model["model"],
                        api_key=api_key, messages=execution_messages, tools=provider_tools,
                    ):
                        if event["type"] == "text":
                            answer.append(event['text'])
                            yield _frame("delta", {"text": event["text"]})
                        elif event["type"] == "tool_calls":
                            calls = event["tool_calls"]
                            for call in calls:
                                call["provider_name"] = call["name"]
                                call["name"] = reverse_names.get(call["name"], "")
                        elif evaluation and event['type'] == 'usage':
                            reported_usage = event
                    if evaluation:
                        yield _frame('usage', reported_usage or {})
                    if not calls:
                        break
                    execution_messages.append({
                        "role": "assistant", "content": None,
                        "tool_calls": [{"id": call["id"], "type": "function", "function": {
                            "name": call["provider_name"], "arguments": json.dumps(call["arguments"], ensure_ascii=False),
                        }} for call in calls],
                    })
                    for call in calls:
                        definition = next((tool for tool in registered_tools if tool["name"] == call["name"]), None)
                        if knowledge_tool is not None and definition is knowledge_tool:
                            result = await knowledge.search(call['arguments'], execution_messages)
                            execution_messages.append({'role': 'tool', 'tool_call_id': call['id'],
                                                       'content': json.dumps(result, ensure_ascii=False)})
                            yield trace('knowledge_retrieval', result['status'], knowledge.trace_summary(result),
                                        tool_name=knowledge_tool['name'],
                                        tool_details=knowledge.trace_details(call['arguments'], result))
                            continue
                        tool_name = call['name'] or '未知工具'
                        display_arguments = (skill_cli_display_arguments(call['arguments'])
                                             if cli_tool is not None and definition is cli_tool else call['arguments'])
                        yield trace("tool_started", "running", f"收到工具调用：{tool_name}")
                        if definition is None or (evaluation and definition is not skill_tool):
                            result = {"error": "评测策略不允许此工具" if evaluation else "Tool 未注册、未经授权或已禁用"}
                        else:
                            database_authorized = True
                            if (definition.get("plugin_id") or "").startswith("database:"):
                                database_authorized = request.app.state.database_manager.is_tool_authorized(
                                    agent_id, definition["plugin_id"],
                                    draft_connection_ids=config.selected_database_connections,
                                )
                            requires_approval = should_wait_for_approval(definition, payload.approval_mode)
                            approved = not requires_approval
                            if database_authorized and requires_approval:
                                approval_id = uuid.uuid4().hex
                                future = asyncio.get_running_loop().create_future()
                                request.app.state.pending_approvals[approval_id] = future
                                try:
                                    yield trace("approval_required", "waiting", f"等待确认工具：{tool_name}")
                                    approval = {
                                        "approval_id": approval_id, "tool_name": call["name"],
                                        "description": definition["description"], "arguments": display_arguments,
                                    }
                                    if definition is code_tool or definition is cli_tool:
                                        approval.update(generated_code_approval(workspace))
                                    yield _frame("approval_required", approval)
                                    approved = await asyncio.wait_for(future, timeout=300)
                                except asyncio.TimeoutError:
                                    approved = False
                                finally:
                                    request.app.state.pending_approvals.pop(approval_id, None)
                                yield trace(
                                    "approval_decision", "approved" if approved else "rejected",
                                    f"工具 {tool_name}" + ("已获批准" if approved else "未获批准"),
                                )
                            elif database_authorized and chat_tool_requires_approval(definition) and payload.approval_mode == "allow_all":
                                yield trace(
                                    "approval_decision", "approved",
                                    f"工具 {tool_name} 已按“全部允许”自动批准",
                                )
                            try:
                                if (definition.get("plugin_id") or "").startswith("internal:"):
                                    request.app.state.tool_registry._validate(definition["input_schema"], call["arguments"])
                                if not database_authorized or (
                                    (definition.get("plugin_id") or "").startswith("database:")
                                    and not request.app.state.database_manager.is_tool_authorized(
                                        agent_id, definition["plugin_id"],
                                        draft_connection_ids=config.selected_database_connections,
                                    )
                                ):
                                    raise PermissionError("数据库连接授权已撤销")
                                if definition["risk"] == "side_effect" and not approved:
                                    raise ApprovalRequired("用户未批准此操作")
                                if delegation_tool and call["name"] == delegation_tool["name"]:
                                    delegated_task = await request.app.state.a2a_service.delegate(
                                        agent_id, call["arguments"].get("agent_id"),
                                        call["arguments"].get("task"), delegation_budget,
                                    )
                                    result = {"result": delegated_task.model_dump(mode="json")}
                                    yield _frame("trace", {
                                        "event_type": "a2a_task", "status": delegated_task.status.state,
                                        "task_id": delegated_task.id,
                                        "summary": f"Agent 委派任务状态：{delegated_task.status.state}",
                                    })
                                elif skill_tool and call["name"] == skill_tool["name"]:
                                    skill_name = call["arguments"].get("skill_name")
                                    skill = skill_context.loaded.get(skill_name) if isinstance(skill_name, str) else None
                                    if skill is None:
                                        raise ValueError("资源不属于当前 Agent 已加载的 Skill")
                                    if evaluation:
                                        with database_connection(request.app.state.database_path) as connection:
                                            saved = connection.execute('SELECT selected_skills_json FROM agents WHERE id=?', (agent_id,)).fetchone()
                                        if saved is None or json.loads(saved[0]) != config.selected_skills:
                                            raise PermissionError('Agent 的 Skill 授权已变更')
                                    result = {"result": await asyncio.to_thread(
                                        read_skill_resource, skill, call["arguments"].get("path")
                                    )}
                                elif script_tool and call["name"] == script_tool["name"]:
                                    skill_name = call["arguments"].get("skill_name")
                                    skill = skill_context.loaded.get(skill_name) if isinstance(skill_name, str) else None
                                    if skill is None:
                                        raise ValueError("脚本不属于当前 Agent 已加载的 Skill")
                                    script = await asyncio.to_thread(read_skill_script, skill, call["arguments"].get("path"))
                                    args_json = json.dumps(call["arguments"].get("arguments", {}), ensure_ascii=False, allow_nan=False)
                                    result = {"result": await execute_skill_script(
                                        request.app.state, workspace, script, json.loads(args_json),
                                    )}
                                elif definition is cli_tool:
                                    skill = skill_context.loaded.get(call['arguments']['skill_name'])
                                    if skill is None:
                                        raise WindowsToolError('请先加载要执行的 Skill')
                                    result = {'result': await execute_skill_cli(request.app.state, workspace, skill, call['arguments'])}
                                elif definition is code_tool:
                                    label = '本机工作目录' if workspace['execution_mode'] == 'local' else 'Docker 沙箱'
                                    yield trace('python_execution', 'running', f'正在执行 Python · {label}')
                                    result = {"result": await execute_generated_code(request.app.state, workspace, call['arguments'])}
                                else:
                                    expected = registry_snapshot.get(call["name"])
                                    if expected is None:
                                        raise PermissionError("工具已不可用")
                                    with use_tool_workspace(
                                        workspace['path'] if workspace['execution_mode'] == 'local' else None,
                                        execution_mode=workspace['execution_mode'],
                                    ):
                                        result = {"result": await registry.execute(
                                            call["name"], call["arguments"], approved=approved, expected=expected,
                                        )}
                            except ApprovalRequired:
                                result = {"error": "用户未批准此操作；不要再次执行该操作"}
                            except (DockerSandboxUnavailable, WindowsToolError) as error:
                                result = {"error": str(error)}
                            except Exception:
                                result = {"error": "工具执行失败，请检查工具配置"}
                        added = []
                        if cli_tool is not None and definition is cli_tool and 'result' in result:
                            added, result['result'] = await asyncio.to_thread(
                                collect_skill_images, request.app.state, result['result'], workspace,
                                debug=True, seen=image_sources, limit=MAX_IMAGES - len(images),
                            )
                        tool_status = 'failed' if 'error' in result else 'completed'
                        tool_summary = (f"工具 {tool_name}：{result['error']}" if 'error' in result
                                        else f"工具执行完成：{tool_name}")
                        tool_event_id += 1
                        yield trace('tool_completed', tool_status, tool_summary, id=tool_event_id,
                                    tool_details=tool_trace_details(tool_name, display_arguments, result))
                        if added:
                            images.extend(added)
                            yield _frame('images', {'images': public_images(images)})
                        execution_messages.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(result, ensure_ascii=False)[:12000]})
                if step is not None:
                    yield trace("plan_step_completed", "completed", f"第 {step_index}/{len(steps)} 步已完成")
            yield trace("run_completed", "completed", "调试运行完成")
            if knowledge:
                sources = knowledge.citations(''.join(answer), lambda _, source: (
                    f"/api/agents/{agent_id}/debug/sources/{source['base_id']}/{source['document_id']}/{source['document_revision']}"))
                if sources:
                    yield _frame('knowledge_sources', {'sources': sources})
            yield _frame("done", {})
        except MaxRoundsExceeded as error:
            yield trace('max_rounds_reached', 'stopped', str(error))
            yield _frame('error', {'message': str(error)})
        except ProviderError as error:
            yield trace("model_error", "failed", "模型调用或运行失败")
            yield _frame("error", {"message": str(error)})
        except Exception:
            yield trace("run_failed", "failed", "调试运行失败")
            yield _frame("error", {"message": "调试运行失败，请检查工具配置或运行日志"})

    return StreamingResponse(event_stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
