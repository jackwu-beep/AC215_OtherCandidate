import csv
import hashlib
import io
import json
from pathlib import Path
import shutil

from contracts.purchase_quality import AnnotationSheet, QualityCase, QualityGold
from contracts.conditions import matches


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def artifact(root, relative):
    root = Path(root).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError('quality_artifact_outside_pool_or_missing')
    return path


def annotation_csv(case):
    target = io.StringIO()
    writer = csv.DictWriter(target, fieldnames=['candidate_id', 'eligibility', 'worth_investigating', 'value_grade', 'source_ids', 'reason'])
    writer.writeheader()
    for row in case['candidates']:
        writer.writerow({'candidate_id': row['candidate_id']})
    return target.getvalue()


def read_annotations(path, case_id, annotator_id, *, attests_independent):
    labels = []
    for row in csv.DictReader(Path(path).read_text().splitlines()):
        if row['worth_investigating'] not in ('true', 'false'):
            raise ValueError('quality_annotation_boolean_required')
        labels.append({'candidate_id': row['candidate_id'], 'eligibility': row['eligibility'],
            'worth_investigating': row['worth_investigating'] == 'true',
            'value_grade': int(row['value_grade']) if row['value_grade'] else None,
            'source_ids': [s.strip() for s in row['source_ids'].split(';') if s.strip()], 'reason': row['reason']})
    return AnnotationSheet(case_id=case_id, annotator_id=annotator_id, attests_independent=attests_independent, labels=labels).model_dump()


def merge_annotations(case, sheets, *, adjudication=None, developer_ids=()):
    case = QualityCase.model_validate(case).model_dump()
    sheets = [AnnotationSheet.model_validate(s).model_dump() for s in sheets]
    if len(sheets) != 2 or len({s['annotator_id'] for s in sheets}) != 2 or any(s['annotator_id'] in developer_ids for s in sheets):
        raise ValueError('quality_two_independent_annotators_required')
    universe = {c['candidate_id'] for c in case['candidates']}
    source_ids = {'listing:' + i for i in universe} | {e['source_id'] for e in case['evidence_schedule']}
    if adjudication:
        adjudication = AnnotationSheet.model_validate(adjudication).model_dump()
        if adjudication['annotator_id'] in [s['annotator_id'] for s in sheets] or adjudication['annotator_id'] in developer_ids:
            raise ValueError('quality_independent_adjudicator_required')
    for sheet in sheets + ([adjudication] if adjudication else []):
        if sheet['case_id'] != case['case_id'] or {r['candidate_id'] for r in sheet['labels']} != universe:
            raise ValueError('quality_annotation_must_cover_same_pool')
        if any(set(row['source_ids']) - source_ids for row in sheet['labels']):
            raise ValueError('quality_annotation_source_unknown')
        for row in sheet['labels']:
            if row['eligibility'] == 'PASS':
                events = [e for e in case['evidence_schedule'] if e['candidate_id']==row['candidate_id']
                    and e['source_id'] in row['source_ids'] and e['binding_reviewed']
                    and e['available_after_seconds']<=case['deadline_seconds']]
                entries = [entry for event in events for entry in event['observations']]
                superseded = {identity for entry in entries for identity in entry['supersedes']}
                for requirement in case['requirements']:
                    kind = requirement['evidence_kind']
                    if kind not in ('observation','buyer_confirmation'):
                        continue
                    current = [e for e in entries if e['evidence_id'] not in superseded
                        and e['attribute']==requirement['attribute'] and e['subject']==row['candidate_id']
                        and e['kind']==kind and e['time']=='current' and e['certainty']=='asserted']
                    if not current or any(matches(e['value'],requirement) is not True for e in current):
                        raise ValueError('quality_actual_unit_attribute_not_proven:'+requirement['attribute'])
    one, two = [{r['candidate_id']: r for r in s['labels']} for s in sheets]
    final = {r['candidate_id']: r for r in adjudication['labels']} if adjudication else {}
    disputed, labels = [], []
    for identity in sorted(universe):
        a, b = one[identity], two[identity]
        keys = ('eligibility', 'worth_investigating', 'value_grade')
        if any(a[k] != b[k] for k in keys):
            disputed.append(identity)
            if identity not in final:
                raise ValueError('quality_unresolved_annotation_disagreement')
            labels.append(final[identity])
        else:
            labels.append({**a, 'source_ids': sorted(set(a['source_ids'] + b['source_ids'])),
                'reason': (a['reason'] + '\n' + b['reason'])[:2000]})
    return QualityGold(case_id=case['case_id'], annotator_ids=[s['annotator_id'] for s in sheets],
        adjudicator_id=adjudication['annotator_id'] if adjudication else None, labels=labels,
        disputed_candidate_ids=disputed).model_dump()


def validate_splits(cases):
    seen = {}
    for case in cases:
        for candidate in case['candidates']:
            for key in (('listing', candidate['candidate_id']), ('seller', candidate['seller_group'])):
                if key in seen and seen[key] != case['split']:
                    raise ValueError('quality_cross_split_listing_or_seller_leak')
                seen[key] = case['split']


def freeze_bundle(pool_root, output, cases, golds, *, code_root):
    output, pool_root, code_root = Path(output), Path(pool_root), Path(code_root)
    if output.exists():
        raise ValueError('quality_bundle_must_be_new')
    cases = [QualityCase.model_validate(c).model_dump() for c in cases]
    golds = [QualityGold.model_validate(g).model_dump() for g in golds]
    validate_splits(cases)
    from .quality import evaluate
    evaluate(cases, golds, [])
    paths = {}
    for case in cases:
        rows = [(c['snapshot_file'], c['snapshot_sha256']) for c in case['candidates']]
        rows += [(e['artifact_file'], e['artifact_sha256']) for e in case['evidence_schedule']]
        for name, checksum in rows:
            path = artifact(pool_root, name)
            if sha256(path.read_bytes()) != checksum:
                raise ValueError('quality_snapshot_changed')
            if name in paths and paths[name] != checksum or name == 'inputs.json':
                raise ValueError('quality_artifact_identity_changed_or_reserved_path')
            paths[name] = checksum
    output.mkdir(parents=True)
    for folder in ('public', 'private'):
        (output / folder).mkdir()
    for name in paths:
        target = output / 'public' / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(artifact(pool_root, name), target)
    (output / 'public/inputs.json').write_text(json.dumps(cases, indent=2))
    (output / 'private/gold.json').write_text(json.dumps(golds, indent=2))
    files = {str(p.relative_to(output)): sha256(p.read_bytes()) for p in output.rglob('*') if p.is_file()}
    code = [*sorted((code_root / 'contracts').glob('*.py')), *sorted((code_root / 'services/api/src').rglob('*.py')),
        *sorted((code_root / 'services/app/src').rglob('*.py')), *sorted((code_root / 'scripts').glob('*.py'))]
    manifest = {'schema_version': 'purchase-quality-bundle-v1', 'files': files,
        'code_sha256': {str(p.relative_to(code_root)): sha256(p.read_bytes()) for p in code},
        'cases': len(cases), 'candidates': sum(len(c['candidates']) for c in cases),
        'source_modes': sorted({c['source_mode'] for c in cases}),
        'annotations_are_attested_not_independently_authenticated': True}
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2))
    return manifest


def load_bundle(root, *, private=False, code_root=None):
    root = Path(root)
    manifest = json.loads((root / 'manifest.json').read_text())
    for name, checksum in manifest['files'].items():
        if not private and name.startswith('private/'):
            continue
        if sha256(artifact(root, name).read_bytes()) != checksum:
            raise ValueError('quality_frozen_bundle_changed')
    if code_root:
        for name, checksum in manifest['code_sha256'].items():
            if sha256(artifact(code_root, name).read_bytes()) != checksum:
                raise ValueError('quality_frozen_code_changed')
    cases = json.loads((root / 'public/inputs.json').read_text())
    if private:
        return cases, json.loads((root / 'private/gold.json').read_text()), manifest
    return cases, manifest
