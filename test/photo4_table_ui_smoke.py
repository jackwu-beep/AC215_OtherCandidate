"""Opt-in first-pass table regression using unchanged local photo-4 bytes."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
from unittest.mock import patch

import httpx
from streamlit.testing.v1 import AppTest
from test.guided_ui_smoke import MAIN, ROOT, clean, page, widget, wait_run
from test.original_fixtures import photo4_path, read_photo4


def battery_row(at):
    table=next(d.value for d in at.dataframe if 'Extracted reading' in d.value.columns)
    return table.loc[table['Field']=='Battery capacity'].iloc[0]


def run(api,path):
    raw=read_photo4(path)
    digest=hashlib.sha256(raw).hexdigest()
    assert digest=='026844a0880acfb7f72655658072f87b7e4a5426415c3e23a0d062c3bda45e09','Use the unchanged saved photo 4'
    checks={}
    with httpx.Client(base_url=api,timeout=60,trust_env=False) as client, patch.dict(os.environ,{'API_URL':api}):
        assert not client.get('/trackers').json(),'Use a dedicated empty fixture API'
        profile=client.post('/buyer-profiles',json={'name':'Photo4 battery >=90','requirements':{'battery':{'importance':'required','target':90}}}).json()
        def uploader(label,**kwargs):
            if label=='Existing listing images (up to four)':
                upload=io.BytesIO(raw);upload.name='unchanged-photo4.jpg';return [upload]
            return [] if kwargs.get('accept_multiple_files') else None
        for use_profile in (False,True):
            with patch('streamlit.file_uploader',side_effect=uploader):
                at=AppTest.from_file(str(MAIN),default_timeout=60).run();page(at,'add')
                widget(at.selectbox,label='Listing source').set_value('Manual entry').run()
                for label,value in [('Listing ID','photo4-first-pass-'+str(use_profile)),('Seller','isolated-test-seller'),('Title','Photo4 first-pass table regression')]:
                    widget(at.text_input,label=label).set_value(value)
                widget(at.checkbox,label='This is simulated/demo data').check()
                if use_profile: widget(at.selectbox,label='Buyer profile').set_value(profile['profile_id']).run()
                widget(at.button,label='Analyze and track').click().run();clean(at)
                rid=at.session_state['last_inspection_run'];result=wait_run(client,rid)
                assert result['status']=='completed',result
                at.run();clean(at)
                record=client.get('/trackers').json()[0];tid=record['tracker_id']
                image=record['images'][0]
                assert image['sha256']==digest and image['selected_ocr_mode']==12
                assert image['observations'][0]['value']==100
                # The first table is populated before any metadata action or second run.
                assert record['revision']==2 and not record.get('image_metadata_history')
                row=battery_row(at)
                assert row['Extracted reading']=='100%',row.to_dict()
                assert row['Qualified reading']=='—' and row['Requirement']=='UNKNOWN'
                assert 'Awaiting offered-unit association' in row['Evidence qualification']
                page(at,'workspace',tracker_id=tid,section='Evidence')
                assert battery_row(at)['Extracted reading']=='100%'
                checks['profile_first_pass' if use_profile else 'manual_first_pass']=True
                prefix='_draft_'+tid+'_'+image['image_id']
                widget(at.selectbox,key=prefix+'association').set_value('seller_asserted_unit').run()
                widget(at.text_input,key=prefix+'reason').set_value('Synthetic test qualification; seller explicitly presents the offered unit').run()
                widget(at.button,key='metadata_'+image['image_id']).click().run();clean(at)
                wait_run(client,at.session_state['last_inspection_run']);at.run();clean(at)
                row=battery_row(at)
                assert row['Extracted reading']=='100%' and row['Qualified reading']=='100%' and row['Requirement']=='MET',row.to_dict()
                current=client.get('/trackers/'+tid).json()
                assert current['snapshot_sha256']==record['snapshot_sha256'] and not current['replies']
                checks['profile_qualified_outcome' if use_profile else 'manual_qualified_outcome']=True
                client.request('DELETE','/trackers/'+tid,json={'expected_revision':current['revision'],'confirmation':True}).raise_for_status()
        client.request('DELETE','/buyer-profiles/'+profile['profile_id'],json={'expected_revision':1,'confirmation':True}).raise_for_status()
    report={'status':'passed','original_sha256':digest,'checks':checks}
    (ROOT/'test/output/photo4-table-ui.json').write_text(json.dumps(report,indent=2)+'\n')
    return report

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--api',required=True);p.add_argument('--photo-path',type=Path,default=photo4_path());a=p.parse_args()
    print(json.dumps(run(a.api,a.photo_path),indent=2))
