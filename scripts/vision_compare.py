"""One predeclared frozen-feature comparison; never changes the serving model."""
import platform
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'services/vision/src')]


def compare(root):
    import torch
    import torchvision
    from torchvision.models import mobilenet_v3_small, MobileNet_V3_Small_Weights
    from inspectbeforebuy_vision.preparation import read_json, sha256, verified_split, write_json
    from inspectbeforebuy_vision.model import Predictor, state_digest
    from inspectbeforebuy_vision.preprocessing import decode_image, transform
    from inspectbeforebuy_vision.training import features, fit_head, metrics

    config = read_json(root / 'config/vision_v1.json')
    split = verified_split(root)
    pointer = (root / 'artifacts/vision/current.json').read_bytes()
    version = 'mobilenetv3-small-head-v1'
    out = root / 'artifacts/vision' / version
    report_dir = root / 'artifacts/vision/comparison-v1'
    if out.exists() or report_dir.exists():
        raise ValueError('comparison already exists; preserve it and use a separately versioned experiment')
    torch.set_num_threads(config['cpu_threads'])
    torch.use_deterministic_algorithms(True)
    torch.manual_seed(config['seed'])
    weights = MobileNet_V3_Small_Weights.IMAGENET1K_V1
    path = root / 'data/cache/vision' / weights.url.rsplit('/', 1)[-1]
    path.parent.mkdir(parents=True, exist_ok=True)
    prefix = path.stem.rsplit('-', 1)[-1]
    if not path.exists():
        pending = path.with_suffix('.download')
        torch.hub.download_url_to_file(weights.url, str(pending), hash_prefix=prefix)
        pending.replace(path)
    if not sha256(path).startswith(prefix): raise ValueError('MobileNet backbone checksum mismatch')
    full = mobilenet_v3_small(weights=None)
    full.load_state_dict(torch.load(path, map_location='cpu', weights_only=True))
    mobile = torch.nn.Sequential(full.features, full.avgpool, torch.nn.Flatten(1))
    mobile.requires_grad_(False)
    mobile.eval()
    before = state_digest(mobile)
    samples = {name: [s for s in split['samples'] if s['split'] == name] for name in ('train','val','test')}
    x,y = features(mobile, root, samples['train'], config)
    vx,vy = features(mobile, root, samples['val'], config)
    head, training = fit_head(x,y,vx,vy,config)
    if state_digest(mobile) != before or any(p.requires_grad for p in mobile.parameters()) or mobile.training:
        raise ValueError('comparison backbone changed')
    training.update(backbone_unchanged=True, test_used_in_training_or_selection=False)
    out.mkdir(parents=True)
    torch.save(head.state_dict(), out / 'classifier_head.pt')
    write_json(out / 'training.json', training)
    manifest = {'schema_version':'vision-comparison-model-v1','architecture':'mobilenet_v3_small',
                'model_version':version,'backbone_weights':'IMAGENET1K_V1',
                'backbone_path':path.relative_to(root).as_posix(),'backbone_url':weights.url,
                'backbone_sha256':sha256(path),'head_sha256':sha256(out/'classifier_head.pt'),
                'feature_dimension':int(x.shape[1]),'split_sha256':sha256(root/config['split_manifest']),
                'config':config,'config_sha256':sha256(root/'config/vision_v1.json'),
                'confidence_threshold':training['selected_threshold'],'selected_epoch':training['selected_epoch'],
                'runtime_compatible':False,'environment':{'torch':torch.__version__,'torchvision':torchvision.__version__,
                'python':platform.python_version(),'device':'cpu'}}
    write_json(out / 'manifest.json', manifest)
    baseline = Predictor(root, root/'artifacts/vision/resnet18-head-v2')
    rows = []
    for name, backbone, classifier, threshold, artifact in (
        ('resnet18-head-v2',baseline.backbone,baseline.head,baseline.manifest['confidence_threshold'],
         root/'data/cache/vision/resnet18-f37072fd.pth'),
        (version,mobile,head,manifest['confidence_threshold'],path)):
        results = {}
        with torch.inference_mode():
            for part in ('val','test'):
                fx, labels = features(backbone,root,samples[part],config)
                probs=classifier(fx).softmax(1)
                pred=probs.argmax(1).tolist()
                gated=[p if float(v.max())>=threshold else -1 for p,v in zip(pred,probs)]
                results[part]={'ordinary':metrics(labels.tolist(),pred),
                               'with_abstention':metrics(labels.tolist(),gated)}
            image=decode_image((root/samples['val'][0]['path']).read_bytes(),max_bytes=20*1024*1024)
            def prediction(): return classifier(backbone(transform(image,config['preprocessing']).unsqueeze(0)))
            for _ in range(10): prediction()
            elapsed=[]
            for _ in range(50):
                start=time.perf_counter()
                prediction()
                elapsed.append((time.perf_counter()-start)*1000)
        row={'model_version':name,**results,'threshold':threshold,
             'backbone_parameters':sum(p.numel() for p in backbone.parameters()),
             'head_parameters':sum(p.numel() for p in classifier.parameters()),
             'backbone_artifact_bytes':artifact.stat().st_size,
             'head_artifact_bytes':(root/'artifacts/vision'/name/'classifier_head.pt').stat().st_size,
             'cpu_latency_ms':{'median':statistics.median(elapsed),'p95':sorted(elapsed)[47],
                               'warmups':10,'repeats':50,'batch_size':1,
                               'scope':'decoded validation image -> preprocessing -> backbone -> head; no file I/O'}}
        rows.append(row)
        if name==version: write_json(out/'evaluation.json',row)
    # Predeclared decision uses validation only; test is descriptive after selection.
    ranked=sorted(rows,key=lambda r:(-r['val']['with_abstention']['macro_f1'],
                                    -r['val']['with_abstention']['coverage'],r['cpu_latency_ms']['median']))
    report={'comparison_version':'frozen-feature-comparison-v1','split_sha256':manifest['split_sha256'],
            'config_sha256':manifest['config_sha256'],'models':rows,
            'selection_rule':'validation macro F1, then validation coverage, then median CPU latency',
            'validation_preferred_model':ranked[0]['model_version'],
            'active_model_unchanged':True,'serving_model':'resnet18-head-v2',
            'environment':{'platform':platform.platform(),'cpu_threads':config['cpu_threads'],**manifest['environment']},
            'limitations':['single seed; small biased public dataset','test partition already reported for baseline; no test-led tuning',
                          'latency is local CPU timing, not HTTP latency','MobileNet is an offline comparison, not a serving adapter']}
    if (root/'artifacts/vision/current.json').read_bytes()!=pointer:
        raise ValueError('comparison changed active model')
    report_dir.mkdir()
    write_json(report_dir/'comparison.json',report)
    return report


if __name__ == '__main__':
    import json
    print(json.dumps(compare(ROOT),indent=2))
