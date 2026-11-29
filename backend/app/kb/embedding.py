import asyncio
import hashlib
import json
from typing import Literal

import httpx
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from backend.app.db import database_connection
from backend.app.kb.local_embedding_worker import LocalEmbeddingWorker
from backend.app.kb.types import MODEL_ID, MODEL_REVISION

KEY_NAME = 'embedding:api_key'
TEST_TEXT = 'Knowledge search connection test'
MAX_DIMENSION = 8192


class EmbeddingUnavailable(RuntimeError):
    pass


def normalize_vectors(values):
    vectors = np.asarray(values, dtype='<f4')
    if vectors.ndim != 2 or not vectors.shape[0] or not 0 < vectors.shape[1] <= MAX_DIMENSION or not np.isfinite(vectors).all():
        raise ValueError('无效的 Embedding 矩阵')
    norms = np.linalg.norm(vectors.astype(np.float64), axis=1, keepdims=True)
    if (norms == 0).any():
        raise ValueError('Embedding 返回零向量')
    return np.ascontiguousarray(vectors / norms, dtype='<f4')


def clean_url(value):
    try:
        url = httpx.URL(value.strip().rstrip('/'))
    except httpx.InvalidURL:
        raise ValueError('无效的 Embedding URL') from None
    if url.scheme not in {'http', 'https'} or not url.host or url.userinfo or url.query or url.fragment:
        raise ValueError('Embedding URL 不得包含凭据、查询参数或片段')
    return str(url).rstrip('/')


class EmbeddingSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    provider: Literal['local', 'remote'] = 'local'
    base_url: str = Field(default='', max_length=2048)
    model: str = Field(default=MODEL_ID, max_length=200)
    model_version: str = Field(default='', max_length=200)
    dimension: int | None = Field(None, strict=True, ge=1, le=MAX_DIMENSION)
    api_key: SecretStr | None = None
    consent: bool = False

    @model_validator(mode='after')
    def validate_remote(self):
        if self.provider == 'remote':
            self.base_url = clean_url(self.base_url)
            self.model = self.model.strip()
            if not self.model:
                raise ValueError('请填写 Embedding 模型名')
        return self


def _space_id(settings):
    identity = ('local', MODEL_ID, MODEL_REVISION, 1024, 'query-instruct-v1') if settings.provider == 'local' else (
        'remote', settings.base_url, settings.model, settings.model_version, settings.dimension, 'openai-v1')
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


class RemoteEmbedding:
    def __init__(self, client, base_url, model, key, *, dimension=None):
        self.client = client
        self.url = clean_url(base_url)
        if not self.url.endswith('/embeddings'):
            self.url += '/embeddings'
        self.model = model
        self.key = key
        self.dimension = dimension

    async def encode(self, texts, *, kind):
        try:
            response = await self.client.post(self.url, json={'model': self.model, 'input': texts},
                                              headers={'Authorization': f'Bearer {self.key}'} if self.key else {},
                                              follow_redirects=False, timeout=25)
            response.raise_for_status()
            rows = response.json()['data']
            indices = [row['index'] for row in rows]
            if len(indices) != len(texts) or any(type(i) is not int for i in indices) or set(indices) != set(range(len(texts))):
                raise ValueError('unexpected response indexes')
            vectors = normalize_vectors([row['embedding'] for row in sorted(rows, key=lambda row: row['index'])])
            if self.dimension is not None and vectors.shape[1] != self.dimension:
                raise ValueError('unexpected response dimension')
            return vectors
        except (httpx.HTTPError, KeyError, ValueError, TypeError, OverflowError) as error:
            raise EmbeddingUnavailable('远程 Embedding 不可用、输入超过服务限制或返回格式不匹配') from None


class EmbeddingManager:
    def __init__(self, database_path, data_dir, http_client, secrets, override=None):
        self.database_path, self.http, self.secrets = database_path, http_client, secrets
        self.override = override
        self.local = LocalEmbeddingWorker(data_dir / 'embedding-models' / MODEL_REVISION)
        self.installation = None
        self.install_error = ''
        self.update_lock = asyncio.Lock()
        with database_connection(database_path) as db:
            row = db.execute("SELECT value_json FROM app_settings WHERE key='knowledge_embedding'").fetchone()
        self.settings = EmbeddingSettings.model_validate_json(row[0]) if row else EmbeddingSettings()

    @property
    def space_id(self):
        return _space_id(self.settings) if self.override is None else self.override.space_id

    @property
    def ready(self):
        return self.override is not None or (self.settings.provider == 'remote' and bool(self.settings.dimension)) or (
            self.settings.provider == 'local' and self.local.ready)

    def public(self):
        result = self.settings.model_dump(exclude={'api_key', 'consent'})
        if self.settings.provider == 'local':
            result.update(model=MODEL_ID, dimension=1024)
        return {**result, 'ready': self.ready, 'installing': self.installation is not None and not self.installation.done(),
                'error': self.install_error, 'key_configured': bool(self.secrets.get(KEY_NAME)) if self.settings.provider == 'remote' else False}

    async def test(self, settings):
        if settings.provider != 'remote':
            raise EmbeddingUnavailable('请先安装本地模型，或选择远程服务进行连接测试')
        supplied = settings.api_key.get_secret_value() if settings.api_key is not None else (
            self.secrets.get(KEY_NAME) if self.settings.provider == 'remote' and self.settings.base_url == settings.base_url else None)
        vector = await RemoteEmbedding(self.http, settings.base_url, settings.model, supplied).encode([TEST_TEXT], kind='query')
        return int(vector.shape[1])

    async def update(self, settings):
        async with self.update_lock:
            if settings.provider == 'remote':
                if not settings.consent:
                    raise ValueError('启用远程 Embedding 前必须确认文档片段和查询会发送到此服务')
                settings.dimension = await self.test(settings)
                if settings.api_key is not None:
                    key = settings.api_key.get_secret_value()
                    if key:
                        self.secrets.set(KEY_NAME, key)
                    else:
                        self.secrets.delete(KEY_NAME)
                elif self.settings.provider != 'remote' or self.settings.base_url != settings.base_url:
                    self.secrets.delete(KEY_NAME)
            else:
                settings = EmbeddingSettings()
            payload = settings.model_dump_json(exclude={'api_key', 'consent'})
            with database_connection(self.database_path) as db:
                db.execute("INSERT INTO app_settings(key,value_json) VALUES ('knowledge_embedding',?) "
                           'ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json', (payload,))
            self.settings = EmbeddingSettings.model_validate_json(payload)

    async def encode(self, texts, *, kind):
        if not self.ready:
            raise EmbeddingUnavailable('本地 Embedding 模型未安装')
        if self.override is not None:
            return normalize_vectors(await self.override.encode(texts, kind=kind))
        settings = self.settings
        if settings.provider == 'remote':
            return await RemoteEmbedding(self.http, settings.base_url, settings.model, self.secrets.get(KEY_NAME),
                                         dimension=settings.dimension).encode(texts, kind=kind)
        try:
            return normalize_vectors(await asyncio.to_thread(self.local.encode, texts, kind))
        except Exception:
            raise EmbeddingUnavailable('本地 Embedding 加载或计算失败') from None

    def install(self, on_ready):
        if self.installation and not self.installation.done():
            return
        self.install_error = ''

        async def run():
            try:
                await asyncio.to_thread(self.local.install)
                on_ready()
            except ImportError:
                self.install_error = '缺少可选依赖，请安装项目的 local-embedding 可选依赖后重试。'
            except Exception:
                self.install_error = '无法下载本地 Embedding 模型，请检查连接后重试。'

        self.installation = asyncio.create_task(run())

    async def close(self):
        if self.installation and not self.installation.done():
            self.installation.cancel()
            await asyncio.gather(self.installation, return_exceptions=True)
