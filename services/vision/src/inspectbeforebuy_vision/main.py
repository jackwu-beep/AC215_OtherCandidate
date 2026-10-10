"""Real checkpoint prediction, with process health distinct from model readiness."""
import base64
import binascii
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .model import Predictor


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
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            app.state.model_error = 'trained model assets are missing or failed integrity checks'
            logging.getLogger(__name__).warning('Vision unavailable: %s', exc)
        yield

    app = FastAPI(title='InspectBeforeBuy vision', version='0.2.0', lifespan=lifespan)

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
    def predict(payload: PredictionInput):
        if app.state.predictor is None:
            raise HTTPException(503, app.state.model_error)
        try:
            raw = base64.b64decode(payload.data_base64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise HTTPException(422, 'data_base64 must be valid base64') from exc
        return app.state.predictor.predict(raw, payload.view_type, payload.image_id)

    return app


app = create_app()
