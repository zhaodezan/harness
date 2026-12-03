import json
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from backend.app.db import database_connection


router = APIRouter(prefix='/api/evaluations/datasets', tags=['evaluations'])
Text = Annotated[str, StringConstraints(min_length=1, max_length=8000)]


class DatasetCaseInput(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')

    input: Text
    reference_output: Text

    @field_validator('input', 'reference_output')
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError('不能只输入空白')
        return value


class DatasetInput(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    cases: Annotated[list[DatasetCaseInput], Field(min_length=1, max_length=100)]


def _not_found() -> HTTPException:
    return HTTPException(404, '测评集不存在')


@router.get('')
def list_datasets(request: Request):
    with database_connection(request.app.state.database_path) as db:
        return [dict(row) for row in db.execute(
            'SELECT id,name FROM evaluation_datasets ORDER BY creation_order DESC')]


@router.get('/{dataset_id}')
def read_dataset(dataset_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        row = db.execute('SELECT id,name,cases_json FROM evaluation_datasets WHERE id=?', (dataset_id,)).fetchone()
        if row is None:
            raise _not_found()
        return {'id': row['id'], 'name': row['name'], 'cases': json.loads(row['cases_json'])}


@router.post('', status_code=201)
def create_dataset(payload: DatasetInput, request: Request):
    dataset = {'id': uuid4().hex, **payload.model_dump()}
    with database_connection(request.app.state.database_path) as db:
        db.execute('INSERT INTO evaluation_datasets(id,name,cases_json) VALUES(?,?,?)',
                   (dataset['id'], dataset['name'], json.dumps(dataset['cases'])))
    return dataset


@router.put('/{dataset_id}')
def update_dataset(dataset_id: str, payload: DatasetInput, request: Request):
    dataset = {'id': dataset_id, **payload.model_dump()}
    with database_connection(request.app.state.database_path) as db:
        if not db.execute('UPDATE evaluation_datasets SET name=?,cases_json=? WHERE id=?',
                          (dataset['name'], json.dumps(dataset['cases']), dataset_id)).rowcount:
            raise _not_found()
    return dataset


@router.delete('/{dataset_id}', status_code=204)
def delete_dataset(dataset_id: str, request: Request):
    with database_connection(request.app.state.database_path) as db:
        if not db.execute('DELETE FROM evaluation_datasets WHERE id=?', (dataset_id,)).rowcount:
            raise _not_found()
    return Response(status_code=204)
