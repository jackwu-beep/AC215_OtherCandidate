import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'services/rag/src'))


def ensure_index(engine):
    from qdrant_client.http.exceptions import ApiException
    engine.wait_backend()
    try:
        return {**engine.verify(), 'reused': True}
    except (OSError, ValueError, ApiException):
        engine.index()
        return {**engine.verify(), 'reused': False}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=('collect', 'models', 'index', 'ensure-index', 'eval', 'verify'))
    parser.add_argument('--local', action='store_true')
    args = parser.parse_args()
    if args.local:
        os.environ['QDRANT_LOCAL_PATH'] = str(ROOT / 'data/cache/qdrant_native')
    if args.command == 'collect':
        from inspectbeforebuy_rag.corpus import collect
        result = collect(ROOT)
        print(json.dumps({'corpus_version': result['corpus_version'], 'documents': len(result['documents']),
                          'sections': result['sections'], 'corpus_hash': result['corpus_hash']}, indent=2))
    elif args.command == 'models':
        from inspectbeforebuy_rag.models import bootstrap
        result = bootstrap(ROOT)
        print(json.dumps({role: {'model_id': v['model_id'], 'revision': v['revision']} for role, v in result.items()}, indent=2))
    else:
        from inspectbeforebuy_rag.retrieval import Retrieval
        engine = Retrieval(ROOT)
        try:
            if args.command == 'index':
                print(json.dumps(engine.index(), indent=2))
            elif args.command == 'ensure-index':
                print(json.dumps(ensure_index(engine), indent=2))
            elif args.command == 'eval':
                from inspectbeforebuy_rag.evaluation import evaluate
                result = evaluate(engine, ROOT)
                print(json.dumps(result, indent=2))
                if not result['acceptance']['passed']:
                    return 1
            else:
                print(json.dumps(engine.verify(), indent=2))
        finally:
            engine.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
