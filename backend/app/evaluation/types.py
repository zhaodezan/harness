from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.app.kb.types import SearchMode

MAX_ROUNDS = 20


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class Criterion(Input):
    kind: Literal['answer_contains', 'tool_succeeds', 'source_document']
    value: str = Field(min_length=1, max_length=500)


class AgentCase(Input):
    name: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=8000)
    checks: list[Criterion] = Field(min_length=1, max_length=10)
    knowledge_base_id: str | None = Field(default=None, min_length=1, max_length=100)
    knowledge_search_mode: SearchMode = 'hybrid'


class AgentSuite(Input):
    agent_id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=120)
    cases: list[AgentCase] = Field(min_length=1, max_length=20)


EvaluationKind = Literal['agent', 'harness', 'rag']
Identifier = Annotated[str, Field(min_length=1, max_length=100)]


class RagCase(Input):
    query: str = Field(min_length=1, max_length=2000)
    expected_document_ids: list[Identifier] = Field(min_length=1, max_length=50)

    @model_validator(mode='after')
    def deduplicate_documents(self):
        self.expected_document_ids = list(dict.fromkeys(self.expected_document_ids))
        return self


class RagSuite(Input):
    base_id: Identifier
    name: str = Field(min_length=1, max_length=120)
    top_k: int = Field(default=5, strict=True, ge=1, le=5)
    modes: list[SearchMode] = Field(default_factory=lambda: ['lexical', 'semantic', 'hybrid'], min_length=1, max_length=3)
    cases: list[RagCase] = Field(min_length=1, max_length=30)

    @model_validator(mode='after')
    def deduplicate_modes(self):
        self.modes = list(dict.fromkeys(self.modes))
        return self


class RunStart(Input):
    kind: EvaluationKind
    suite_id: str | None = Field(default=None, min_length=1, max_length=100)
    acknowledged: bool = Field(default=False, strict=True)

    @model_validator(mode='after')
    def validate_target(self):
        if self.kind == 'agent' and (not self.suite_id or not self.acknowledged):
            raise ValueError('请选择 Agent 用例集并确认发送评测数据。')
        if self.kind == 'harness' and self.suite_id is not None:
            raise ValueError('Harness 评测仅使用内置用例。')
        if self.kind == 'rag' and not self.suite_id:
            raise ValueError('请选择 RAG 用例集。')
        return self
