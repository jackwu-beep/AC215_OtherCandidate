"""AppTest checks the preview against the actual API, with a supplied upload."""
import argparse
import io
import json
import os
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from test.guided_ui_smoke import page, widget, clean

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--api', default='http://api:8000')
    args = parser.parse_args()
    config = json.loads((ROOT / 'config/vision_v1.json').read_text())
    split = json.loads((ROOT / config['split_manifest']).read_text())
    s = next(s for s in split['samples'] if s['split'] == 'test' and s['label'] == 'crack' and (ROOT / s['path']).stat().st_size < 5 * 1024 * 1024)
    upload = io.BytesIO((ROOT / s['path']).read_bytes())
    upload.name = s['sample_id'] + '.jpg'
    def file_uploader(label, **kwargs):
        return upload if label == 'Screen photo to inspect' else [] if kwargs.get('accept_multiple_files') else None
    with patch.dict(os.environ, {'API_URL': args.api}), patch('streamlit.file_uploader', side_effect=file_uploader):
        at = AppTest.from_file(str(ROOT / 'services/app/src/inspectbeforebuy_app/main.py'), default_timeout=60).run()
        assert not at.exception, [e.value for e in at.exception]
        page(at,'add')
        widget(at.selectbox,label='Listing source').set_value('Demo').run()
        button = next(b for b in at.button if b.label == 'Run screen crack model')
        assert not button.disabled
        button.click().run()
        assert not at.exception, [e.value for e in at.exception]
        responses = [json.loads(j.value) for j in at.json]
        prediction = next(r for r in responses if isinstance(r, dict) and r.get('model_version'))
        assert prediction['finding'] in ('crack', 'no_crack') and prediction['scope'] == 'image'
        assert prediction['execution_mode'] == 'live'
        next(s for s in at.selectbox if s.label == 'Photo view').select('back').run()
        next(b for b in at.button if b.label == 'Run screen crack model').click().run()
        assert not at.exception, [e.value for e in at.exception]
        abstained = next(json.loads(j.value) for j in at.json if 'front_screen_view_required' in j.value)
        assert abstained['finding'] == 'abstain'
    (ROOT / 'test/output/vision-ui.json').write_text(json.dumps({'status': 'passed',
        'checks': ['app renders with existing tracker board', 'preview upload calls live API and model', 'back-view abstains'],
        'prediction': prediction, 'abstention': abstained}, indent=2) + '\n')
    print('Vision UI preview: passed')


if __name__ == '__main__':
    main()
