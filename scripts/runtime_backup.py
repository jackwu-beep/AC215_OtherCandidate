"""Consistent private SQLite/attachment backups and fresh-volume recovery.

The worker commands run as disposable API jobs. Host commands never delete a volume.
"""
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.versioning_common import digest, identifier, inside, now, read, seal, verify, write


def inspect_database(path, attachments):
    with closing(sqlite3.connect(f'file:{path}?mode=ro&immutable=1', uri=True)) as db:
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('SQLite integrity check failed')
        schema = db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
        tables = {name: db.execute('SELECT COUNT(*) FROM "' + name.replace('"','""') + '"').fetchone()[0]
                  for name, _ in schema}
        references = set()
        def images(value):
            if isinstance(value, dict):
                if 'image_id' in value and 'sha256' in value: references.add(value['sha256'])
                for child in value.values(): images(child)
            elif isinstance(value, list):
                for child in value: images(child)
        for name in tables:
            columns = {r[1] for r in db.execute('PRAGMA table_info("' + name.replace('"','""') + '")')}
            if 'payload' in columns:
                for (payload,) in db.execute('SELECT payload FROM "' + name.replace('"','""') + '"'):
                    images(json.loads(payload))
        # A tracker must have its current revision; imported links must name an existing tracker.
        if {'trackers','revisions'} <= set(tables):
            if db.execute('SELECT COUNT(*) FROM trackers t LEFT JOIN revisions r ON t.id=r.id AND t.revision=r.revision WHERE r.id IS NULL').fetchone()[0]:
                raise ValueError('tracker current revision is missing')
        if 'ebay_imports' in tables:
            if db.execute('SELECT COUNT(*) FROM ebay_imports e LEFT JOIN trackers t ON e.tracker_id=t.id WHERE t.id IS NULL').fetchone()[0]:
                raise ValueError('orphaned eBay import')
        if {'buyer_profiles','buyer_profile_revisions'} <= set(tables):
            if db.execute('SELECT COUNT(*) FROM buyer_profiles p LEFT JOIN buyer_profile_revisions r ON p.id=r.id AND p.revision=r.revision WHERE r.id IS NULL').fetchone()[0]:
                raise ValueError('buyer profile current revision missing')
        user_version = db.execute('PRAGMA user_version').fetchone()[0]
    for sha in references:
        if not isinstance(sha,str) or len(sha)!=64 or any(c not in '0123456789abcdef' for c in sha):
            raise ValueError('invalid referenced attachment hash')
        if digest(inside(attachments, sha)) != sha: raise ValueError('attachment hash mismatch')
    for path in attachments.iterdir():
        if not path.is_file() or digest(path) != path.name:
            raise ValueError('invalid content-addressed attachment')
    return {'tables': tables, 'schema': schema, 'user_version': user_version,
            'referenced_attachments':len(references), 'attachment_files':len(list(attachments.iterdir()))}


def backup_local(source, dest, backup_id, revision):
    if dest.exists() and any(dest.iterdir()): raise ValueError('backup destination is not empty')
    dest.mkdir(parents=True,exist_ok=True)
    try:
        with closing(sqlite3.connect(f'file:{source / "tracking.sqlite3"}?mode=ro',uri=True)) as src:
            with closing(sqlite3.connect(dest/'tracking.sqlite3')) as dst:
                src.backup(dst)
                dst.execute('PRAGMA journal_mode=DELETE')
        budget = source / 'trial-provider-budget.sqlite3'
        if budget.is_file():
            with closing(sqlite3.connect(f'file:{budget}?mode=ro', uri=True)) as src:
                with closing(sqlite3.connect(dest / budget.name)) as dst:
                    src.backup(dst)
                    dst.execute('PRAGMA journal_mode=DELETE')
        shutil.copytree(source/'attachments', dest/'attachments') if (source/'attachments').exists() else (dest/'attachments').mkdir()
        checks=inspect_database(dest/'tracking.sqlite3', dest/'attachments')
        seal(dest, {'schema_version':'ibb-runtime-backup-v1','backup_id':identifier(backup_id),
                    'created_at':now(),'git_revision':revision,'database':checks,
                    'contains_private_runtime_data':True})
        return verify_backup(dest)
    except BaseException:
        # Only our newly staged backup is removed; source is never changed.
        shutil.rmtree(dest)
        raise


def verify_backup(folder):
    manifest=verify(folder,'ibb-runtime-backup-v1')
    checks=inspect_database(folder/'tracking.sqlite3',folder/'attachments')
    # JSON roundtrip converts SQLite schema tuples into arrays.
    if json.loads(json.dumps(checks))!=manifest['database']: raise ValueError('database metadata mismatch')
    return manifest


def restore_local(folder, dest, expected_revision):
    manifest=verify_backup(folder)
    if manifest['git_revision']!=expected_revision: raise ValueError('restore requires the backup code revision')
    if dest.exists() and any(dest.iterdir()): raise ValueError('restore target must be empty')
    dest.mkdir(parents=True,exist_ok=True)
    shutil.copyfile(folder/'tracking.sqlite3', dest/'tracking.sqlite3')
    if (folder / 'trial-provider-budget.sqlite3').is_file():
        shutil.copyfile(folder / 'trial-provider-budget.sqlite3', dest / 'trial-provider-budget.sqlite3')
    shutil.copytree(folder/'attachments',dest/'attachments')
    with closing(sqlite3.connect(dest/'tracking.sqlite3')) as db, db:
        names={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'research_jobs' in names:
            db.execute("UPDATE research_jobs SET status='QUEUED',owner=NULL,generation=generation+1,lease_until=0 WHERE status='RUNNING'")
        if 'inspections' in names:
            for run_id,payload in db.execute("SELECT id,payload FROM inspections WHERE status IN ('queued','running')").fetchall():
                run=json.loads(payload)
                run.update(status='interrupted',updated_at=now(),message='Restored from backup. Retry this inspection explicitly.')
                db.execute('UPDATE inspections SET status=?,payload=? WHERE id=?',('interrupted',json.dumps(run),run_id))
    return inspect_database(dest/'tracking.sqlite3',dest/'attachments')


def cloud_bucket():
    from urllib.parse import urlparse
    from google.cloud import storage
    config=read(ROOT/'config/versioning.json')
    url=urlparse(config['gcs_base_url'])
    client=storage.Client()
    bucket=client.bucket(url.netloc)
    bucket.reload()
    if bucket.iam_configuration.public_access_prevention!='enforced':
        raise ValueError('Bucket must enforce public access prevention before uploads')
    policy=bucket.get_iam_policy(requested_policy_version=3)
    if any({'allUsers','allAuthenticatedUsers'} & set(binding['members']) for binding in policy.bindings):
        raise ValueError('bucket IAM includes public principals')
    permissions=['storage.objects.create','storage.objects.get','storage.objects.list']
    if set(bucket.test_iam_permissions(permissions))!=set(permissions):
        raise ValueError('ADC identity lacks required object permissions')
    return bucket, url.path.strip('/')


def transfer_backup(folder, backup_id, download=False):
    bucket,prefix=cloud_bucket()
    base=prefix+'/runtime-backups/'+identifier(backup_id)+'/'
    commit=bucket.blob(base+'manifest.json')
    if download:
        if folder.exists(): return verify_backup(folder)
        folder.mkdir(parents=True)
        try:
            commit.download_to_filename(folder/'manifest.json')
            metadata=read(folder/'manifest.json')
            for rel in metadata['files']:
                target=inside(folder,rel)
                target.parent.mkdir(parents=True,exist_ok=True)
                bucket.blob(base+rel).download_to_filename(target)
            return verify_backup(folder)
        except BaseException:
            shutil.rmtree(folder)
            raise
    verify_backup(folder)
    if commit.exists(): raise ValueError('remote backup ID already exists')
    for rel in read(folder/'manifest.json')['files']:
        bucket.blob(base+rel).upload_from_filename(folder/rel,if_generation_match=0)
    # Commit marker last: interrupted uploads cannot masquerade as complete backups.
    commit.upload_from_filename(folder/'manifest.json',if_generation_match=0)
    return {'uploaded_private_backup':backup_id}


def docker(*args,capture=False):
    result=subprocess.run(['docker',*map(str,args)],cwd=ROOT,check=True,text=True,
                          stdout=subprocess.PIPE if capture else None)
    return result.stdout if capture else None


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('command',choices=['backup','restore','upload','cloud-check','worker-backup','worker-restore'])
    p.add_argument('--backup-id',default='ms2-runtime-v1')
    p.add_argument('--project',help='Unique isolated restore Compose project/volume prefix')
    p.add_argument('--source',type=Path,default=Path('/app/runtime'))
    p.add_argument('--dest',type=Path,default=Path('/backup'))
    p.add_argument('--revision')
    p.add_argument('--local-only',action='store_true')
    args=p.parse_args()
    backup_id=identifier(args.backup_id)
    if args.command=='worker-backup':
        manifest=backup_local(args.source,args.dest,backup_id,args.revision)
        result={'backup_id':backup_id,'verified':True,'files':len(manifest['files'])}
    elif args.command=='worker-restore': result=restore_local(args.source,args.dest,args.revision)
    elif args.command=='cloud-check':
        import google.auth
        credentials,project=google.auth.default()
        bucket,prefix=cloud_bucket()
        result={'checked_at':now(),'bucket':bucket.name,'prefix':prefix,'adc_project':project,
                'credential_type':type(credentials).__module__+'.'+type(credentials).__name__,
                'service_account':getattr(credentials,'service_account_email',None),
                'public_access_prevention':'enforced','public_iam_members':False,
                'object_permissions':['create','get','list']}
        write(ROOT/'docs/evidence/ms2/gcs_access_check.json',result)
    else:
        folder=ROOT/'data/backups'/backup_id
        revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
        if args.command=='upload': result=transfer_backup(folder,backup_id)
        elif args.command=='backup':
            if folder.exists(): raise ValueError('backup ID exists; use a new ID')
            if not args.local_only: cloud_bucket()
            stage=folder.with_name('.'+folder.name+'-pending')
            if stage.exists(): raise ValueError('interrupted backup staging directory exists; inspect it before retrying')
            stage.mkdir(parents=True)
            # Preserve API running/stopped state even if backup fails.
            states=json.loads(docker('compose','ps','--format','json','api',capture=True) or '{}')
            running=states.get('State')=='running'
            try:
                if running: docker('compose','stop','api')
                docker('compose','run','--rm','--no-deps','--user','0:0','--entrypoint','python',
                       '-v',str(ROOT)+':/workspace:ro','-v',str(stage)+':/backup','api',
                       '/workspace/scripts/runtime_backup.py','worker-backup','--backup-id',backup_id,'--revision',revision)
            finally:
                if running: docker('compose','up','-d','--no-deps','--no-build','--wait','api')
            manifest=verify_backup(stage)
            stage.rename(folder)
            result={'backup_id':backup_id,'verified':True,'files':len(manifest['files'])}
            if not args.local_only: transfer_backup(folder,backup_id)
        else:
            if not args.project: p.error('--project required; restore never overwrites the current volume')
            project=identifier(args.project)
            existing=docker('volume','ls','--format','{{.Name}}',capture=True).splitlines()
            volume=project+'_tracking_data'
            if volume in existing: raise ValueError('restore volume already exists; choose a fresh project')
            if not folder.exists(): transfer_backup(folder,backup_id,download=True)
            manifest=verify_backup(folder)
            if manifest['git_revision']!=revision: raise ValueError('check out backup Git revision before restoring')
            docker('volume','create',volume)
            # Reuse the current API image, not an unrelated project/image build.
            image=docker('compose','images','-q','api',capture=True).strip()
            docker('run','--rm','--user','0:0','--entrypoint','python','-v',volume+':/restore',
                   '-v',str(ROOT)+':/workspace:ro','-v',str(folder)+':/backup:ro',image,
                   '/workspace/scripts/runtime_backup.py','worker-restore','--source','/backup',
                   '--dest','/restore','--revision',revision)
            docker('run','--rm','--user','0:0','--entrypoint','chown','-v',volume+':/restore',image,
                   '-R','10001:10001','/restore')
            result={'restored_volume':volume,'code_revision':revision,'main_stack_unchanged':True,
                    'next':'Start API with this external volume and isolated ports; validate before switching.'}
    print(json.dumps(result,indent=2))


if __name__=='__main__':
    try: main()
    except (ValueError,OSError,subprocess.CalledProcessError) as error: raise SystemExit(str(error))
