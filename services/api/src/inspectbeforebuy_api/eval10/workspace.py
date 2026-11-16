from io import BytesIO
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

from PIL import Image

from .budget import EvalBudget
from .dataset import digest


ROOT = Path(__file__).resolve().parents[5]
DATASET = ROOT / 'data/eval10/v1/dataset.json'


def campaign_path():
    if os.getenv('IBB_EVAL10_BUDGET_DB'):
        return Path(os.environ['IBB_EVAL10_BUDGET_DB']).resolve()
    common = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', '--path-format=absolute', '--git-common-dir'], text=True).strip()
    return Path(common).parent / '.cache/eval10/campaign.sqlite3'


def attach_image(budget, asset_id, raw, manifest):
    if asset_id not in {a['asset_id'] for a in manifest['assets']}:
        raise ValueError('unknown_image_slot')
    if not raw or len(raw) > 4 * 1024 * 1024:
        raise ValueError('图片需小于 4 MiB')
    try:
        with Image.open(BytesIO(raw)) as image:
            if image.format not in ('PNG', 'JPEG') or image.width * image.height > 20_000_000:
                raise ValueError('仅接受 PNG/JPEG，最多 2000 万像素')
            suffix = '.png' if image.format == 'PNG' else '.jpg'
            image.verify()
    except Exception as error:
        raise ValueError('无法读取图片，请上传有效 PNG/JPEG') from error
    sha = hashlib.sha256(raw).hexdigest()
    directory = budget.path.parent / 'images'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (sha + suffix)
    path.write_bytes(raw)
    with budget.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        prior = db.execute('SELECT sha256 FROM images WHERE identity=?', (asset_id,)).fetchone()
        if prior and prior[0] == sha:
            return sha
        duplicate = db.execute('SELECT identity FROM images WHERE sha256=? AND identity!=?', (sha, asset_id)).fetchone()
        if duplicate:
            raise ValueError('该图片已用于 ' + duplicate[0] + '，请检查是否选错文件')
        db.execute('INSERT INTO images(identity,sha256,path,updated) VALUES(?,?,?,?) '
            'ON CONFLICT(identity) DO UPDATE SET sha256=excluded.sha256,path=excluded.path,verdict=\'pending\',note=\'\',updated=excluded.updated',
            (asset_id, sha, str(path), time.time()))
    return sha


def image_records(budget):
    with budget.connect() as db:
        return {r['identity']: dict(r) for r in db.execute('SELECT * FROM images')}


def review_image(budget, asset_id, verdict, note=''):
    if verdict not in ('approved', 'rejected'):
        raise ValueError('invalid_image_verdict')
    with budget.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT * FROM images WHERE identity=?', (asset_id,)).fetchone()
        if not row or hashlib.sha256(Path(row['path']).read_bytes()).hexdigest() != row['sha256']:
            raise ValueError('请先上传原图；文件缺失或发生变化')
        db.execute('UPDATE images SET verdict=?,note=?,updated=? WHERE identity=?',
            (verdict, note[:2000], time.time(), asset_id))


def review_task(budget, task, verdict, note=''):
    if verdict not in ('approved', 'needs_change'):
        raise ValueError('invalid_task_verdict')
    with budget.connect() as db:
        db.execute('INSERT INTO reviews VALUES(?,?,?,?) ON CONFLICT(identity) DO UPDATE SET '
            'verdict=excluded.verdict,note=excluded.note,updated=excluded.updated',
            ('task:' + task['task_id'] + ':' + digest(task), verdict, note[:2000], time.time()))


def save_result(budget, task_id, phase, result):
    identity = uuid4().hex
    with budget.connect() as db:
        db.execute('INSERT INTO results VALUES(?,?,?,?,?)', (identity, task_id, phase,
            json.dumps(result, ensure_ascii=False), time.time()))
    return identity


def results(budget):
    with budget.connect() as db:
        return [{**dict(r), 'payload': json.loads(r['payload'])} for r in db.execute('SELECT * FROM results ORDER BY created DESC')]


def readiness(budget, data):
    records = image_records(budget)
    ready, missing = [], []
    for asset in data['assets']:
        row = records.get(asset['asset_id'])
        valid = bool(row and row['verdict'] == 'approved' and Path(row['path']).is_file()
            and hashlib.sha256(Path(row['path']).read_bytes()).hexdigest() == row['sha256'])
        (ready if valid else missing).append(asset['asset_id'])
    status = budget.status()
    return {'approved_images': ready, 'pending_images': missing, 'formal_ready': False,
        'partial_screening_supported': True,
        'blockers': (['图片尚未全部提供并确认'] if missing else []) +
            ['正式评测尚未手动启用', '完整采购评测的业务时钟、议价事件和终点评分待验收'],
        'formal_not_before': status['formal_not_before']}


def budget_for(path=None):
    return EvalBudget(path or campaign_path())
