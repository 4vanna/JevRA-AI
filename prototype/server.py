"""Run with python -m prototype.server. Local frontend proxy target: 127.0.0.1:8001."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date
import os
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .agent import Agent
from .data import Catalog
from .evaluation import RUBRIC_VERSION
from .runtime import ChatModel, JevModel, ROOT


class Turn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    role: Literal['user', 'assistant']
    text: str = Field(max_length=20000)
    employeeIds: list[str] | None = Field(default=None, max_length=30)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    question: str = Field(min_length=1, max_length=3000)
    askedAt: date
    conversationId: str = Field(min_length=1, max_length=128, pattern=r'^[a-zA-Z0-9_-]+$')
    history: list[Turn] = Field(default_factory=list, max_length=50)

    @field_validator('question')
    @classmethod
    def nonempty(cls, text):
        if not text.strip():
            raise ValueError('빈 질문은 처리할 수 없습니다.')
        return text.strip()


@asynccontextmanager
async def lifespan(app):
    catalog, llm, jev = Catalog(), ChatModel(), JevModel()
    app.state.agent = Agent(catalog, llm, jev)
    app.state.models = {'llm': llm.model, 'jev': jev.model, 'llmConfigured': bool(llm.key),
                        'jevConfigured': bool(os.getenv('TYPESAFE_API_KEY'))}
    yield


app = FastAPI(title='JevRA local agent prototype', lifespan=lifespan)


@app.get('/api/prototype/health')
def health(request: Request):
    return {'status': 'ok', 'employeeCount': len(request.app.state.agent.catalog.employees),
            'models': request.app.state.models, 'dataSource': 'provided graph export + career MD',
            'rubricVersion': RUBRIC_VERSION, 'mode': 'real_tool_calling',
            'storage': 'in_memory_sessions', 'jevLimit': request.app.state.agent.jev_limit}


@app.get('/api/prototype/rubrics')
def rubrics():
    import json
    return json.loads((ROOT / 'config/prototype_rubrics.json').read_text())


@app.post('/api/prototype/chat')
def chat(body: ChatRequest, request: Request):
    return request.app.state.agent.chat(body.model_dump(mode='json'))


@app.exception_handler(Exception)
def unexpected_error(request, error):
    # Do not leak profile text, provider payloads, credentials or raw stack traces.
    return JSONResponse(status_code=500, content={'type': 'notice', 'message': '프로토타입 처리 중 오류가 발생했습니다.',
                                                  'results': [], 'errorType': type(error).__name__})


if __name__ == '__main__':
    import uvicorn
    uvicorn.run('prototype.server:app', host='127.0.0.1', port=int(os.getenv('PROTOTYPE_PORT', '8001')),
                reload=True, reload_dirs=[str(ROOT / 'prototype')])
