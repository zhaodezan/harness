from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, model_validator

from backend.app.db import database_connection

router = APIRouter(prefix="/api/memories", tags=["memory"])


class MemoryCreate(BaseModel):
    content: str = Field(min_length=1, max_length=2000)
    scope: Literal["global"] = "global"
    agent_id: None = None
    source: str = "user_confirmed"

    @model_validator(mode="after")
    def validate_source(self):
        if self.source != "user_confirmed":
            raise ValueError("记忆必须由用户明确确认后才能保存")
        return self


class MemoryPatch(BaseModel):
    content: str = Field(min_length=1, max_length=2000)


@router.post("", status_code=201)
def create_memory(payload: MemoryCreate, request: Request):
    memory_id = uuid4().hex
    with database_connection(request.app.state.database_path) as connection:
        connection.execute(
            "INSERT INTO memories(id, content, scope, agent_id, source) VALUES (?, ?, 'global', NULL, ?)",
            (memory_id, payload.content.strip(), payload.source),
        )
        row = connection.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
    return dict(row)


@router.get("")
def list_memories(
    request: Request,
    agent_id: str | None = None,
    scope: Literal["global"] | None = None,
    q: str = Query(default="", max_length=200),
    limit: int = Query(default=200, ge=1, le=1000),
):
    if agent_id is not None:
        raise HTTPException(status_code=422, detail="长期记忆仅支持全局范围，不能指定 Agent")
    clauses = ["scope = 'global'"]
    values: list[object] = []
    if q.strip():
        clauses.append("instr(lower(content), lower(?)) > 0")
        values.append(q.strip())
    where = " WHERE " + " AND ".join(clauses)
    with database_connection(request.app.state.database_path) as connection:
        rows = connection.execute(
            "SELECT * FROM memories" + where + " ORDER BY updated_at DESC, rowid DESC LIMIT ?",
            (*values, limit),
        ).fetchall()
    return [dict(row) for row in rows]


@router.patch("/{memory_id}")
def update_memory(memory_id: str, payload: MemoryPatch, request: Request):
    with database_connection(request.app.state.database_path) as connection:
        cursor = connection.execute(
            "UPDATE memories SET content = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (payload.content.strip(), memory_id),
        )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="记忆不存在")
        row = connection.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
    return dict(row)


@router.delete("/{memory_id}", status_code=204)
def delete_memory(memory_id: str, request: Request):
    with database_connection(request.app.state.database_path) as connection:
        cursor = connection.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
    if not cursor.rowcount:
        raise HTTPException(status_code=404, detail="记忆不存在")
    return Response(status_code=204)


@router.delete("", status_code=204)
def clear_memories(
    request: Request,
    scope: Literal["global"] | None = None,
    agent_id: str | None = None,
):
    if agent_id is not None:
        raise HTTPException(status_code=422, detail="长期记忆仅支持全局范围，不能指定 Agent")
    with database_connection(request.app.state.database_path) as connection:
        connection.execute("DELETE FROM memories WHERE scope = 'global'")
    return Response(status_code=204)
