"""Real checkpoint prediction, with process health distinct from model readiness."""
import base64
import binascii
import json
import logging
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .model import Predictor

REQUEST_ID = re.compile(r'[A-Za-z0-9._-]{8,128}')


def log_event(severity, message, **fields):
    # One JSON object per line on stdout; Cloud Logging parses severity/message/fields from it.
    # Image bytes, image IDs and probabilities are never logged.
    event = {'severity': severity, 'message': message, 'service': 'vision',
             'time': datetime.now(timezone.utc).isoformat(timespec='milliseconds'),
             'revision_name': os.getenv('K_REVISION'), **fields}
    print(json.dumps(event, sort_keys=True), file=sys.stdout, flush=True)


class PredictionInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    data_base64: str = Field(min_length=1, max_length=7 * 1024 * 1024)
    image_id: str | None = Field(default=None, max_length=200)
    # View is supplied by the caller. This baseline is not a view/device detector.
    view_type: Literal['front_screen', 'back', 'battery_settings', 'device_info', 'other'] = 'front_screen'


class PredictionOutput(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    image_id: str | None
    image_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    scope: Literal['image']
    finding: Literal['crack', 'no_crack', 'abstain']
    model_score: float | None = Field(ge=0, le=1)
    score_type: Literal['softmax_uncalibrated'] | None
    probabilities: dict[str, float] | None
    reason: str | None
    model_version: str
    dataset_version: str
    head_sha256: str
    backbone_sha256: str
    preprocessing_version: str
    threshold: float = Field(ge=0.5, le=1)
    execution_mode: Literal['live']
    independent_device_verification: Literal[False]

    @model_validator(mode='after')
    def consistent(self):
        if self.finding == 'abstain':
            if not self.reason or self.model_score is not None or self.score_type is not None:
                raise ValueError('abstention requires a reason and no score')
        elif self.reason is not None or self.model_score is None or self.score_type is None:
            raise ValueError('classification requires a score and no abstention reason')
        return self


def create_app(root=None):
    root = Path(root or os.getenv('VISION_ROOT') or Path(__file__).resolve().parents[4])

    @asynccontextmanager
    async def lifespan(app):
        app.state.predictor = None
        app.state.model_error = None
        try:
            app.state.predictor = Predictor(root)
            log_event('INFO', 'model.loaded', model_version=app.state.predictor.manifest['model_version'])
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            app.state.model_error = 'trained model assets are missing or failed integrity checks'
            logging.getLogger(__name__).warning('Vision unavailable: %s', exc)
            log_event('ERROR', 'model.unavailable', exception_type=type(exc).__name__)
        yield

    app = FastAPI(title='InspectBeforeBuy vision', version='0.2.0', lifespan=lifespan)

    @app.middleware('http')
    async def request_log(request: Request, call_next):
        supplied = request.headers.get('x-request-id', '')
        request_id = supplied if REQUEST_ID.fullmatch(supplied) else uuid4().hex
        request.state.request_id = request_id
        request.state.prediction = None
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception as exc:
            log_event('ERROR', 'request.failed', request_id=request_id, method=request.method,
                      route=request.url.path, http_status=500, exception_type=type(exc).__name__,
                      duration_ms=round((time.perf_counter() - started) * 1000, 1))
            raise
        response.headers['X-Request-ID'] = request_id
        # Successful health probes run every few seconds; logging them would bury real requests.
        if request.url.path in ('/health', '/ready') and response.status_code < 400:
            return response
        severity = 'ERROR' if response.status_code >= 500 else 'WARNING' if response.status_code >= 400 else 'INFO'
        log_event(severity, 'request.completed', request_id=request_id, method=request.method,
                  route=request.url.path, http_status=response.status_code,
                  duration_ms=round((time.perf_counter() - started) * 1000, 1),
                  **(request.state.prediction or {}))
        return response

    @app.get('/health')
    def health():
        predictor = app.state.predictor
        return {'service': 'vision', 'status': 'ok', 'stage': 'screen-crack-baseline',
                'model_ready': predictor is not None,
                'model_version': predictor.manifest['model_version'] if predictor else None}

    @app.get('/ready')
    def ready():
        if app.state.predictor is None:
            raise HTTPException(503, app.state.model_error)
        return health()

    @app.post('/predict', response_model=PredictionOutput)
    def predict(payload: PredictionInput, request: Request):
        if app.state.predictor is None:
            raise HTTPException(503, app.state.model_error)
        try:
            raw = base64.b64decode(payload.data_base64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise HTTPException(422, 'data_base64 must be valid base64') from exc
        result = app.state.predictor.predict(raw, payload.view_type, payload.image_id)
        request.state.prediction = {'finding': result['finding'], 'reason': result['reason'],
                                    'view_type': payload.view_type, 'model_version': result['model_version'],
                                    'image_bytes': len(raw)}
        return result

    return app


app = create_app()
