import base64
from io import BytesIO
import json
import os
import wave

import httpx

from .agent.tools import digest
from .object_storage import GoogleToken
from .tracking_store import now


class GoalSpeech:
    def __init__(self, store, *, token_provider=None, transport=None):
        self.store, self.transport = store, transport
        self.token_provider = token_provider or GoogleToken(os.getenv('IBB_GOAL_SPEECH_AUTH_MODE', 'metadata'))
        with store.connect() as db:
            db.executescript('CREATE TABLE IF NOT EXISTS purchase_goal_audio(id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL);')

    def transcribe(self, owner, event_id, encoded, language):
        if language not in ('en-US', 'cmn-Hans-CN') or not isinstance(encoded, str) or len(encoded) > 2800000:
            raise ValueError('invalid_speech_request')
        raw = base64.b64decode(encoded, validate=True)
        try:
            with wave.open(BytesIO(raw)) as audio:
                if audio.getsampwidth() != 2 or audio.getnchannels() != 1 or not 0 < audio.getnframes() / audio.getframerate() <= 55:
                    raise ValueError('speech_requires_mono_pcm_wav_up_to_55_seconds')
                rate = audio.getframerate()
        except (wave.Error, EOFError):
            raise ValueError('speech_requires_wav_recording') from None
        identity = digest([owner, event_id])
        signature = digest([encoded, language])
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.lock('speech-owner', owner)
            old = db.execute('SELECT status,payload FROM purchase_goal_audio WHERE id=? AND owner_id=?', (identity, owner)).fetchone()
            if old:
                saved = json.loads(old[1])
                if saved['signature'] != signature:
                    raise ValueError('speech_event_content_changed')
                if old[0] != 'SUCCEEDED':
                    raise ValueError('speech_previous_outcome_unknown')
                return saved['result']
            day = now()[:10]
            rows = db.execute('SELECT payload FROM purchase_goal_audio WHERE owner_id=?', (owner,)).fetchall()
            if sum(json.loads(r[0])['at'].startswith(day) for r in rows) >= 10:
                raise ValueError('daily_speech_budget_exhausted')
            db.execute('INSERT INTO purchase_goal_audio VALUES(?,?,?,?)', (identity, owner, 'STARTED', json.dumps({'at': now(), 'signature': signature})))
        try:
            with httpx.Client(timeout=65, transport=self.transport, trust_env=False) as client:
                response = client.post('https://speech.googleapis.com/v1/speech:recognize', headers={'Authorization': 'Bearer ' + self.token_provider()},
                    json={'config': {'encoding': 'LINEAR16', 'sampleRateHertz': rate, 'languageCode': language, 'enableAutomaticPunctuation': True}, 'audio': {'content': encoded}})
                response.raise_for_status()
                payload = response.json()
            text = ' '.join(r['alternatives'][0]['transcript'] for r in payload.get('results', []) if r.get('alternatives'))
            result = {'text': text, 'request_id': payload.get('requestId'), 'billed_time': payload.get('totalBilledTime'),
                'source': 'speech_transcription_requires_user_review'}
            with self.store.connect() as db:
                saved = json.loads(db.execute('SELECT payload FROM purchase_goal_audio WHERE id=?', (identity,)).fetchone()[0])
                db.execute('UPDATE purchase_goal_audio SET status=?,payload=? WHERE id=?', ('SUCCEEDED', json.dumps({**saved, 'result': result}), identity))
            return result
        except Exception:
            with self.store.connect() as db:
                db.execute("UPDATE purchase_goal_audio SET status='UNKNOWN' WHERE id=?", (identity,))
            raise ValueError('speech_service_unavailable_no_automatic_retry') from None
