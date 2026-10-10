"""Read-only live API -> Vision smoke; deliberately no tracker mutations."""
import argparse
import base64
import io
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--api', default='http://127.0.0.1:18000')
    args = parser.parse_args()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def call(path, body=None):
        req = urllib.request.Request(args.api.rstrip('/') + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={'Content-Type': 'application/json'})
        try:
            with opener.open(req, timeout=30) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)
    code, caps = call('/capabilities')
    assert code == 200 and caps['vision_model'], caps
    config = json.loads((ROOT / 'config/vision_v1.json').read_text())
    split = json.loads((ROOT / config['split_manifest']).read_text())
    pointer = json.loads((ROOT / 'artifacts/vision/current.json').read_text())
    manifest = json.loads((ROOT / pointer['model_dir'] / 'manifest.json').read_text())
    results = []
    for label in ('crack', 'no_crack'):
        sample = next(s for s in split['samples'] if s['split'] == 'test' and s['label'] == label
                      and (ROOT / s['path']).stat().st_size <= 5 * 1024 * 1024)
        body = {'image_id': sample['sample_id'], 'data_base64': base64.b64encode((ROOT / sample['path']).read_bytes()).decode(),
                'view_type': 'front_screen'}
        code, result = call('/vision/predict', body)
        assert code == 200, result
        assert result['head_sha256'] == manifest['head_sha256']
        assert result['scope'] == 'image' and result['independent_device_verification'] is False
        assert result['execution_mode'] == 'live' and result['score_type'] == 'softmax_uncalibrated'
        assert result['model_score'] is not None and result['finding'] in ('crack', 'no_crack')
        results.append({'publisher_label': label, 'sample_id': sample['sample_id'], 'result': result})
    assert results[0]['result']['probabilities'] != results[1]['result']['probabilities'], 'scores are constant'
    code, wrong_view = call('/vision/predict', body | {'view_type': 'back'})
    assert code == 200 and wrong_view['finding'] == 'abstain' and wrong_view['model_score'] is None
    code, corrupt = call('/vision/predict', {'data_base64': base64.b64encode(b'corrupt').decode()})
    assert code == 200 and corrupt['finding'] == 'abstain'
    stream = io.BytesIO()
    Image.new('RGB', (100, 100), 'white').save(stream, format='PNG')
    code, blank = call('/vision/predict', {'data_base64': base64.b64encode(stream.getvalue()).decode()})
    assert code == 200 and blank['finding'] == 'abstain'
    assert call('/vision/predict', {'data_base64': '%invalid%'})[0] == 422
    report = {'status': 'passed', 'model_version': manifest['model_version'], 'capabilities': caps, 'predictions': results,
              'checks': ['API to live vision checkpoint', 'nonconstant image scores', 'checkpoint hash agreement',
                         'image-only scope', 'wrong-view abstention', 'corrupt-image abstention', 'blank-image abstention', 'invalid-base64 rejection']}
    out = ROOT / 'test/output/vision-http.json'
    out.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
