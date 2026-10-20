"""Restore to a fresh Qdrant volume, verify all vectors and run the saved query."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.versioning_common import identifier, now, read, write


def worker(root, snapshot, url, rebuild=False):
    import time
    import numpy as np
    from qdrant_client import QdrantClient, models
    sys.path.insert(0,str(ROOT/'services/rag/src'))
    from inspectbeforebuy_rag.retrieval import Retrieval
    from inspectbeforebuy_rag.corpus import sha256
    index=read(root/'data/manifests/rag_index_v2.json')
    for key in ('chunks','vectors'):
        if sha256(root/index[key+'_path'])!=index[key+'_sha256']: raise ValueError('RAG restore artifact mismatch')
    client=QdrantClient(url=url,timeout=120)
    deadline=time.monotonic()+60
    while True:
        try:
            client.get_collections()
            break
        except Exception:
            if time.monotonic()>deadline: raise
            time.sleep(1)
    if client.get_collections().collections: raise ValueError('restore requires empty Qdrant')
    method='saved_embeddings' if rebuild else 'native_snapshot'
    if not rebuild:
        try:
            import httpx
            with snapshot.open('rb') as stream:
                response=httpx.post(url+'/collections/'+index['collection']+'/snapshots/upload',
                                    params={'priority':'snapshot','wait':'true'},
                                    files={'snapshot':('collection.snapshot',stream,'application/octet-stream')},timeout=120)
            response.raise_for_status()
        except Exception as error:
            # A failed upload may leave a partial collection. Only our empty target is touched.
            if client.collection_exists(index['collection']): client.delete_collection(index['collection'])
            method='saved_embeddings_after_snapshot_failure'
    if method!='native_snapshot':
        chunks=[json.loads(line) for line in (root/index['chunks_path']).read_text().splitlines()]
        vectors=np.load(root/index['vectors_path'],allow_pickle=False)
        if vectors.shape!=(len(chunks),384) or not np.isfinite(vectors).all(): raise ValueError('invalid vectors')
        revision=read(root/'data/manifests/rag_models_v1.json')['embedding']['revision']
        client.create_collection(index['collection'],vectors_config=models.VectorParams(size=384,distance=models.Distance.COSINE))
        client.upsert(index['collection'],points=[models.PointStruct(id=c['chunk_id'],vector=v.tolist(),
                      payload={**c,'index_hash':index['index_hash'],'embedding_revision':revision}) for c,v in zip(chunks,vectors)],wait=True)
    client.close()
    os.environ['QDRANT_URL']=url
    os.environ.pop('QDRANT_LOCAL_PATH',None)
    retrieval=Retrieval(root)
    try:
        verified=retrieval.verify()
        query=read(ROOT/'docs/evidence/ms2/rag_example.json')['query']
        response=retrieval.retrieve(**query)
        expected=read(ROOT/'docs/evidence/ms2/rag_example.json')['retrieval']
        ids=lambda r:[c['chunk_id'] for c in r['results']]
        if ids(response)!=ids(expected): raise ValueError('restored retrieval ranking differs')
        return {'verified':verified,'recovery_method':method,'query':query,
                'restored_chunk_ids':ids(response),'retrieval_matches_saved_example':True}
    finally: retrieval.close()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--release-id',default='ms2-data-v1')
    p.add_argument('--project',required=True)
    p.add_argument('--cleanup',action='store_true',help='Remove only the new disposable volume after validation')
    p.add_argument('--rebuild',action='store_true',help='Exercise fallback using saved embeddings, without re-embedding')
    p.add_argument('--worker',action='store_true')
    p.add_argument('--url')
    args=p.parse_args()
    release=ROOT/'data/releases'/identifier(args.release_id)
    if args.worker:
        print(json.dumps(worker(release/'workspace',release/'qdrant/collection.snapshot',args.url,args.rebuild),indent=2))
        return
    from scripts.data_versioning import verify_release
    verify_release(release)
    project=identifier(args.project).lower()
    volume=project+'_qdrant_data'
    container=project+'-qdrant-restore'
    def docker(*command,capture=False):
        result=subprocess.run(['docker',*map(str,command)],cwd=ROOT,check=True,text=True,
                              stdout=subprocess.PIPE if capture else None)
        return result.stdout if capture else None
    if volume in docker('volume','ls','--format','{{.Name}}',capture=True).splitlines():
        raise ValueError('restore volume exists; choose a fresh project')
    live=docker('compose','ps','-q','qdrant',capture=True).strip()
    details=json.loads(docker('inspect',live,capture=True))[0]
    network=next(iter(details['NetworkSettings']['Networks']))
    docker('volume','create',volume)
    started=False
    try:
        docker('run','-d','--name',container,'--network',network,'-v',volume+':/qdrant/storage',details['Config']['Image'])
        started=True
        command=['compose','-f','compose.yaml','-f','config/compose.rag-tools.yaml','run','--rm','--no-deps',
                 '--entrypoint','python','-w','/workspace','rag','scripts/qdrant_recovery.py','--worker',
                 '--release-id',args.release_id,'--project',project,'--url','http://'+container+':6333']
        if args.rebuild: command.append('--rebuild')
        result=json.loads(docker(*command,capture=True))
        result.update(checked_at=now(),isolated_volume=volume,main_collection_unchanged=True)
        write(ROOT/'docs/evidence/ms2'/('qdrant_rebuild.json' if args.rebuild else 'qdrant_restore.json'),result)
        print(json.dumps(result,indent=2))
    finally:
        if started: docker('rm','-f',container)
        if args.cleanup: docker('volume','rm',volume)


if __name__=='__main__': main()
