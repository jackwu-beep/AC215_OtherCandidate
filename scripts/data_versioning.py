"""Immutable release export, DVC transport and non-destructive asset restoration.

Run from the repository root; cloud credentials are only used by host DVC.
"""
import argparse
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.versioning_common import digest, identifier, inside, now, read, seal, verify, write


def run(args, *, capture=False):
    result = subprocess.run([str(a) for a in args], cwd=ROOT, check=True,
                            text=True, stdout=subprocess.PIPE if capture else None)
    return result.stdout if capture else None


def compose(*args, capture=False):
    return run(['docker', 'compose', *args], capture=capture)


def git_revision():
    return run(['git', 'rev-parse', 'HEAD'], capture=True).strip()


def snapshot(output):
    # Snapshot download stays on the Compose network; never expose Qdrant publicly.
    code = '''import base64,json,urllib.request
from qdrant_client import QdrantClient
m=json.load(open('/workspace/data/manifests/rag_index_v2.json'))
c=QdrantClient(url='http://qdrant:6333')
s=c.create_snapshot(m['collection'],wait=True)
url='http://qdrant:6333/collections/'+m['collection']+'/snapshots/'+s.name
with urllib.request.urlopen(url,timeout=120) as r: data=r.read()
print(json.dumps({'name':s.name,'collection':m['collection'],'data':base64.b64encode(data).decode()}))
'''
    result = json.loads(compose('exec', '-T', 'rag', 'python', '-c', code, capture=True))
    folder = output / 'qdrant'
    folder.mkdir()
    (folder / 'collection.snapshot').write_bytes(base64.b64decode(result.pop('data'), validate=True))
    write(folder / 'snapshot.json', {**result, 'qdrant_version': '1.15.5',
                                   'sha256': digest(folder / 'collection.snapshot')})


def reject_credentials(value):
    forbidden = {'authorization', 'access_token', 'refresh_token', 'client_secret', 'client_id'}
    if isinstance(value, dict):
        for key, child in value.items():
            if key.lower() in forbidden:
                raise ValueError('credential field in public listing export')
            reject_credentials(child)
    elif isinstance(value, list):
        for child in value: reject_credentials(child)


def export_listing(output, legacy_id):
    if not legacy_id.isdigit(): raise ValueError('listing ID must be numeric')
    # Export only an explicitly selected public preview, never tracker/user payloads.
    code = '''import json,sqlite3,sys
db=sqlite3.connect('file:/app/runtime/tracking.sqlite3?mode=ro',uri=True)
previews=[json.loads(r[0]) for r in db.execute('SELECT payload FROM ebay_previews')]
matches=[p for p in previews if p.get('legacy_item_id')==sys.argv[1]]
if not matches: raise SystemExit('Selected listing has no saved preview; fetch it in the app first.')
p=max(matches,key=lambda p:p['fetched_at'])
keys=('canonical_url','legacy_item_id','marketplace','environment','fetched_at','sha256','raw','items')
public={k:p[k] for k in keys}
images=[]
for row in db.execute('SELECT payload FROM inspections'):
 r=json.loads(row[0])
 if r.get('preview_id')==p['preview_id']:
  images.extend({k:i[k] for k in ('sha256','gallery_index','source_url') if k in i} for i in r.get('images',[]))
print(json.dumps({'public':public,'images':list({i['sha256']:i for i in images}.values())}))
'''
    result = json.loads(compose('exec', '-T', 'api', 'python', '-c', code, legacy_id, capture=True))
    public = result['public']
    reject_credentials(public)
    raw_hash = hashlib.sha256(json.dumps(public['raw'], sort_keys=True, ensure_ascii=False,
                                        separators=(',', ':')).encode()).hexdigest()
    if raw_hash != public['sha256']: raise ValueError('eBay raw-response hash mismatch')
    if not result['images']: raise ValueError('Inspect selected listing photos before exporting')
    folder = output / 'listings' / legacy_id
    folder.mkdir(parents=True)
    for image in result['images']:
        sha = image['sha256']
        if len(sha) != 64 or any(c not in '0123456789abcdef' for c in sha):
            raise ValueError('invalid attachment hash')
        dest = folder / 'images' / sha
        dest.parent.mkdir(exist_ok=True)
        compose('cp', 'api:/app/runtime/attachments/' + sha, str(dest))
        if digest(dest) != sha: raise ValueError('listing attachment changed')
    write(folder / 'snapshot.json', public)
    write(folder / 'images.json', {'downloaded_images': result['images'],
          'scope': 'Previously inspected original bytes; remaining gallery entries are references only.'})


def verify_release(folder):
    manifest = verify(folder, 'ibb-release-v1')
    workspace = folder / 'workspace'
    split = read(workspace / 'data/manifests/vision_split_v2.json')
    cleaned = read(folder / 'cleaned/index.json')
    by_id = {s['sample_id']: s for s in split['samples']}
    if len(by_id) != 391 or len(cleaned['samples']) != 391:
        raise ValueError('cleaned sample count mismatch')
    if dict(Counter(s['split'] for s in split['samples'])) != {'train': 274, 'val': 59, 'test': 58}:
        raise ValueError('split membership changed')
    if {s['sample_id'] for s in cleaned['samples']} != set(by_id):
        raise ValueError('cleaned/split identities differ')
    for field in ('group_id', 'sha256', 'pixel_sha256'):
        owners = {}
        for sample in split['samples']:
            value = sample[field]
            if value in owners and owners[value] != sample['split']: raise ValueError('split leakage')
            owners[value] = sample['split']
    for sample in cleaned['samples']:
        original = by_id[sample['sample_id']]
        if any(sample[k] != original[k] for k in ('sha256', 'split', 'label', 'group_id')):
            raise ValueError('cleaned lineage changed')
        if digest(inside(folder, sample['original_path'])) != original['sha256']:
            raise ValueError('cleaned original hash mismatch')
        if digest(inside(folder, sample['processed_path'])) != sample['processed_sha256']:
            raise ValueError('processed image hash mismatch')
    raw = read(workspace / 'data/manifests/vision_raw_v1.json')
    if len(raw['samples']) != 520: raise ValueError('raw inventory changed')
    for s in raw['samples']:
        if digest(inside(workspace, s['path'])) != s['sha256']: raise ValueError('raw image mismatch')
    index = read(workspace / 'data/manifests/rag_index_v2.json')
    for kind in ('chunks', 'vectors'):
        if digest(inside(workspace, index[kind + '_path'])) != index[kind + '_sha256']:
            raise ValueError('RAG artifact mismatch')
    snap = read(folder / 'qdrant/snapshot.json')
    if snap['collection'] != index['collection'] or snap['sha256'] != digest(folder / 'qdrant/collection.snapshot'):
        raise ValueError('snapshot/index mismatch')
    for listing in (folder / 'listings').iterdir():
        public = read(listing / 'snapshot.json')
        reject_credentials(public)
        sha = hashlib.sha256(json.dumps(public['raw'], sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
        if sha != public['sha256']: raise ValueError('raw listing changed')
        for image in read(listing / 'images.json')['downloaded_images']:
            if digest(inside(listing, 'images/' + image['sha256'])) != image['sha256']:
                raise ValueError('listing image mismatch')
    return {'release_id': manifest['release_id'], 'verified': True, 'files': len(manifest['files'])}


def export(release_id, listing_ids):
    final = ROOT / 'data/releases' / identifier(release_id)
    if final.exists(): raise ValueError('release already exists; choose a new ID')
    final.parent.mkdir(parents=True, exist_ok=True)
    # Serialize writers for the same ID; no concurrent export can replace a release.
    lock=final.parent / ('.'+release_id+'.lock')
    fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    os.close(fd)
    stage = final.parent / ('.' + release_id + '-' + uuid4().hex)
    try:
        if final.exists(): raise ValueError('release already exists; choose a new ID')
        stage.mkdir()
        run(['docker', 'compose', '-f', 'compose.yaml', '-f', 'config/compose.vision-tools.yaml',
             'run', '--rm', '--no-deps', '--entrypoint', 'python', '--user', f'{os.getuid()}:{os.getgid()}',
             '-w', '/workspace', 'vision', 'scripts/release_assets.py', '--output',
             '/workspace/' + stage.relative_to(ROOT).as_posix()])
        snapshot(stage)
        for listing in listing_ids: export_listing(stage, listing)
        # Include evidence reports when available, without copying arbitrary local test output.
        evidence = ROOT / 'docs/evidence/ms2'
        if evidence.exists(): shutil.copytree(evidence, stage / 'evidence')
        seal(stage, {'schema_version': 'ibb-release-v1', 'release_id': release_id, 'created_at': now(),
             'git_revision': git_revision(), 'git_dirty': bool(run(['git','status','--porcelain'],capture=True).strip()),
             'selected_public_listings': listing_ids, 'vector_database': 'Qdrant 1.15.5 (Chroma equivalent)',
             'tool_lock_sha256': digest(ROOT / 'tools/versioning/uv.lock')})
        verify_release(stage)
        # rename refuses an existing nonempty release directory, including concurrent exports.
        stage.rename(final)
    finally:
        if stage.exists(): shutil.rmtree(stage)
        lock.unlink()
    return verify_release(final)


def restore_assets(folder, dest):
    verify_release(folder)
    if dest.exists(): raise ValueError('restore destination must not exist')
    dest.parent.mkdir(parents=True, exist_ok=True)
    stage = dest.parent / ('.' + dest.name + '-' + uuid4().hex)
    try:
        shutil.copytree(folder / 'workspace', stage)
        shutil.copytree(folder / 'listings', stage / 'data/listing_examples')
        shutil.copytree(folder / 'qdrant', stage / 'data/qdrant_restore')
        stage.rename(dest)
    finally:
        if stage.exists(): shutil.rmtree(stage)
    return {'restored': str(dest), 'next': 'Use matching source Git revision and restore Qdrant; no live volumes changed.'}


def dvc_command(*args, capture=False):
    binary = Path(sys.executable).with_name('dvc')
    env={**os.environ,'DVC_SITE_CACHE_DIR':str(ROOT/'.cache/dvc-site'),'DVC_NO_ANALYTICS':'1'}
    result=subprocess.run([str(binary) if binary.exists() else 'dvc',*map(str,args)],cwd=ROOT,
                          env=env,check=True,text=True,stdout=subprocess.PIPE if capture else None)
    return result.stdout if capture else None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('command', choices=['export','verify','push','pull','restore','remote','roundtrip'])
    p.add_argument('--release-id', default='ms2-data-v1')
    p.add_argument('--listing-id', action='append', help='Explicit public listing ID; default: previously selected 820232774546')
    p.add_argument('--dest', type=Path)
    p.add_argument('--gcs-url', help='Private gs://bucket/prefix; credentials use local ADC')
    args = p.parse_args()
    folder = ROOT / 'data/releases' / identifier(args.release_id)
    pointer = folder.with_suffix('.dvc').relative_to(ROOT).as_posix()
    if args.command == 'remote':
        from urllib.parse import urlparse
        url = urlparse(args.gcs_url or '')
        if url.scheme != 'gs' or not url.netloc or url.query or url.fragment:
            p.error('--gcs-url must be gs://bucket/prefix')
        if not (ROOT / '.dvc').exists(): dvc_command('init')
        dvc_command('remote','add','--force','--default','gcs',args.gcs_url.rstrip('/') + '/dvc')
        # Non-secret backup prefix; use the same ADC identity as DVC.
        write(ROOT / 'config/versioning.json', {'gcs_base_url': args.gcs_url.rstrip('/')})
        result = {'remote_configured': True}
    elif args.command == 'export': result = export(args.release_id, args.listing_id or ['820232774546'])
    elif args.command == 'verify': result = verify_release(folder)
    elif args.command == 'restore':
        if args.dest is None: p.error('--dest required')
        result = restore_assets(folder, args.dest.resolve())
    elif args.command == 'push':
        from scripts.runtime_backup import cloud_bucket
        cloud_bucket()  # Also enforce privacy for direct CLI invocation.
        verify_release(folder)
        if not (ROOT / '.dvc').exists(): dvc_command('init')
        dvc_command('add', folder.relative_to(ROOT))
        dvc_command('push', pointer)
        result = {'uploaded': args.release_id, 'release_tag_allowed': False,
                  'next': 'Run version-roundtrip using an empty cache before tagging.'}
    elif args.command == 'pull':
        dvc_command('pull', pointer)
        result = verify_release(folder)
    else:
        # A separate Git checkout and empty DVC cache prove remote completeness.
        with tempfile.TemporaryDirectory(prefix='ibb-dvc-roundtrip-') as temp:
            clone = Path(temp) / 'checkout'
            run(['git', 'clone', '--no-hardlinks', '--quiet', str(ROOT), str(clone)])
            for rel in ('.dvc/config', pointer):
                dst = clone / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / rel, dst)
            env = {**os.environ, 'DVC_NO_ANALYTICS':'1','DVC_SITE_CACHE_DIR':str(Path(temp)/'site-cache')}
            binary = Path(sys.executable).with_name('dvc')
            for command in (['config','--local','cache.dir',str(Path(temp)/'empty-cache')], ['pull',pointer]):
                subprocess.run([str(binary),*command],cwd=clone,env=env,check=True)
            result = verify_release(clone / folder.relative_to(ROOT))
            result.update(empty_cache_remote_roundtrip=True, checked_at=now(),
                          manifest_sha256=digest(folder / 'manifest.json'))
            write(ROOT / 'docs/evidence/ms2/dvc_roundtrip.json', result)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    try: main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
