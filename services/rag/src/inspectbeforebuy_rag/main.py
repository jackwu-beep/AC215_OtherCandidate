import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from qdrant_client.http.exceptions import ApiException

from .retrieval import QueryError, Retrieval


class RetrieveRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=3, ge=1, le=10)
    rerank: bool | None = None
    scope: dict[str, str] = Field(default_factory=dict)

    @field_validator('query')
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError('query cannot be blank')
        return value.strip()


def create_app(root: Path | None = None):
    root = root or Path(os.environ.get('RAG_ROOT') or Path(__file__).resolve().parents[4])

    @asynccontextmanager
    async def lifespan(app):
        engine = None
        app.state.engine = None
        app.state.default_rerank = False
        try:
            engine = Retrieval(root)
            engine.wait_backend()
            engine.verify()
            policy = json.loads(engine.policy_path.read_text())
            if policy['index_hash'] != engine.expected_hash:
                raise ValueError('retrieval policy belongs to a different index')
            app.state.default_rerank = policy['default_rerank']
            app.state.engine = engine
        except (OSError, ValueError, RuntimeError, ApiException) as exc:
            logging.getLogger(__name__).error('RAG not ready: %s', exc)
            if engine:
                engine.close()
                engine = None
        yield
        if engine:
            engine.close()

    app = FastAPI(title='InspectBeforeBuy retrieval', version='0.2.0', lifespan=lifespan)

    @app.get('/health')
    def health():
        return {'service': 'rag', 'status': 'ok', 'stage': 'retrieval-v1', 'ready': app.state.engine is not None}

    @app.get('/ready')
    def ready():
        if app.state.engine is None:
            raise HTTPException(503, 'Retrieval index is unavailable; import corpus, install models and build index first')
        try:
            return app.state.engine.verify()
        except (OSError, ValueError, RuntimeError, ApiException) as exc:
            raise HTTPException(503, 'Retrieval index failed integrity verification') from exc

    @app.post('/retrieve')
    def retrieve(request: RetrieveRequest):
        if app.state.engine is None:
            raise HTTPException(503, 'Retrieval index is unavailable')
        try:
            return app.state.engine.retrieve(request.query,
                app.state.default_rerank if request.rerank is None else request.rerank, request.top_k, request.scope)
        except QueryError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (OSError, ValueError, RuntimeError, ApiException) as exc:
            raise HTTPException(503, 'Retrieval backend is unavailable') from exc

    return app


app = create_app()
