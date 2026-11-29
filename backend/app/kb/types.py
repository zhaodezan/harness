import hashlib
import json
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SearchMode = Literal["lexical", "semantic", "hybrid"]
MODEL_ID = "Qwen/Qwen3-Embedding-0.6B"
MODEL_REVISION = "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"


class ChunkSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    strategy: Literal["fixed", "symbols", "auto"] = "fixed"
    chunk_tokens: int = Field(512, strict=True, ge=1, le=8192)
    overlap_tokens: int = Field(64, strict=True, ge=0)
    separators: tuple[str, ...] = Field(default=(), max_length=16)
    neighbor_blocks: int = Field(0, strict=True, ge=0, le=20)
    lexical_weight: int = Field(50, strict=True, ge=1, le=99)

    @model_validator(mode="after")
    def validate_settings(self):
        if self.overlap_tokens >= self.chunk_tokens:
            raise ValueError("重叠 token 数必须小于块大小")
        if self.strategy == "symbols" and not self.separators:
            raise ValueError("按符号切分需要至少一个分隔符")
        if any(not s or len(s) > 128 for s in self.separators) or len(set(self.separators)) != len(self.separators):
            raise ValueError("分隔符必须非空、互不相同且最多 128 个字符")
        return self

    def fingerprint(self) -> str:
        separators = sorted(self.separators) if self.strategy == "symbols" else []
        data = (MODEL_REVISION, self.strategy, self.chunk_tokens, self.overlap_tokens, separators)
        return hashlib.sha256(json.dumps(data).encode()).hexdigest()


@dataclass(frozen=True)
class SourceSpan:
    start: int
    end: int
    locator: dict
    section: str = ""


@dataclass(frozen=True)
class ExtractedDocument:
    text: str
    spans: tuple[SourceSpan, ...] = ()
    unsearchable_pages: int = 0


@dataclass(frozen=True)
class ChunkDraft:
    ordinal: int
    start: int
    end: int
    body: str
    locator: dict
