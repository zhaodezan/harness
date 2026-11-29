from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, StrictBool

from backend.app.kb.embedding import EmbeddingSettings, EmbeddingUnavailable

router = APIRouter(prefix='/api/embedding', tags=['knowledge embedding'])


@router.get('')
def get_embedding(request: Request):
    return request.app.state.knowledge_embedding.public()


@router.post('/test')
async def test_embedding(payload: EmbeddingSettings, request: Request):
    try:
        dimension = await request.app.state.knowledge_embedding.test(payload)
    except EmbeddingUnavailable as error:
        raise HTTPException(409, str(error)) from None
    return {'dimension': dimension, 'ok': True}


@router.patch('')
async def update_embedding(payload: EmbeddingSettings, request: Request):
    state = request.app.state
    try:
        await state.knowledge_embedding.update(payload)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    except EmbeddingUnavailable as error:
        raise HTTPException(409, str(error)) from None
    state.knowledge_indexer.refresh_vectors()
    return state.knowledge_embedding.public()


class InstallRequest(BaseModel):
    confirm: StrictBool


@router.post('/local/install', status_code=202)
async def install_embedding(payload: InstallRequest, request: Request):
    if not payload.confirm:
        raise HTTPException(422, '请确认下载本地 Embedding 模型')
    state = request.app.state
    state.knowledge_embedding.install(state.knowledge_indexer.refresh_vectors)
    return state.knowledge_embedding.public()
