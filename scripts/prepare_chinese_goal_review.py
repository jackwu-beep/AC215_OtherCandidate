import argparse
import csv
import hashlib
import html
import io
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api/src'), str(ROOT)]

from inspectbeforebuy_api.goal_candidates import priority, snapshot_total
from inspectbeforebuy_api.goal_review import exclusion, signals


def page(title, body):
    return '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>' + html.escape(title) + '</title><style>body{font:16px/1.7 system-ui;max-width:1100px;margin:40px auto;padding:0 24px;color:#17212b}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccd4db;padding:9px;text-align:left}article{border:1px solid #ccd4db;border-radius:8px;padding:20px;margin:20px 0}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f2f4f7;padding:16px}.note{background:#fff4d6;padding:16px}a{color:#0755ac}</style><h1>' + html.escape(title) + '</h1>' + body + '</html>'


def write_csv(path, fields, rows):
    target = io.StringIO()
    writer = csv.DictWriter(target, fieldnames=fields)
    writer.writeheader()
    writer.writerows(rows)
    path.write_text(target.getvalue(), encoding='utf-8-sig')


def prepare(pool, campaign, output):
    pool, campaign, output = Path(pool), Path(campaign), Path(output)
    output.mkdir(parents=True, exist_ok=False)
    cases = json.loads((pool / 'cases.json').read_text())
    case = cases[0]
    goal = {'requirements': case['requirements'], 'intent': {'requirements': case['requirements']},
        'budget_scope': case['budget_scope'], 'value_priorities': [], 'requirements_revision': 1}
    cards, ranking = [], []
    for index, row in enumerate(case['candidates'], 1):
        snapshot = json.loads((pool / row['snapshot_file']).read_text())
        item = snapshot['item']
        facts = item['listing_facts']
        total = snapshot_total(snapshot)
        key, _, _ = priority(goal, {'snapshot': snapshot})
        title = item['title']
        excluded = exclusion(goal, {'snapshot': snapshot, 'item_id': row['candidate_id']})
        listed_price = facts.get('item_price') or {}
        shipping = facts.get('shipping_price') or {}
        url = snapshot.get('raw', {}).get('itemWebUrl', '')
        link = '<a href="' + html.escape(url, quote=True) + '">原始商品链接</a>' if url.startswith('https://') else ''
        price = '未知' if total is None else '$' + format(total / 100, '.2f')
        cards.append('<article><h2>' + str(index) + '. ' + html.escape(title) + '</h2><p>候选 ID：' + html.escape(row['candidate_id'])
            + '<br>税前标价加运费：' + price + '<br>广告容量：' + html.escape(str(facts.get('storage_gb') or '未知'))
            + ' GB（广告信息，未独立验机）<br>同机电池／状况检查：未提供，不能据此判定达标<br>来源 ID：listing:' + html.escape(row['candidate_id'])
            + '<br>已知商品单价：' + html.escape(str(listed_price.get('amount_minor', '未知'))) + ' 分 ' + html.escape(str(listed_price.get('currency', '')))
            + '<br>运费：' + html.escape(str(shipping.get('amount_minor', '未知'))) + ' 分 ' + html.escape(str(shipping.get('currency', '')))
            + '<br>报价类型：' + html.escape(str(facts.get('sale_type', 'unknown')))
            + '<br>快照 SHA256：' + row['snapshot_sha256'] + '<br>' + link + '</p><details><summary>原始卖家描述（不构成独立验机）</summary><pre>'
            + html.escape(item.get('description', '')) + '</pre></details></article>')
        ranking.append((key, {'候选ID': row['candidate_id'], '原始标题': title, '税前总价USD': '' if total is None else total / 100,
            '广告容量GB': facts.get('storage_gb') or '', '同机证据': '未提供', '初筛结果': excluded or '可继续调查，尚不能推荐购买'}))
    source = output / '01_原始候选_先独立判断.html'
    source.write_text(page('40 个真实候选：先看原始证据', '<p>任务：预算不超过 200 美元（含运费、未含税），至少 128 GB，电池健康至少 90%，三天内决定。</p>'
        + '<p class="note">这是开发试标池。缺少同机检查不能标为购买达标；可以单独标记“值得继续调查”。此页不包含 agent 的评分或推荐结论。</p>' + ''.join(cards)))
    annotation_fields = ['candidate_id', 'eligibility', 'worth_investigating', 'value_grade', 'source_ids', 'reason']
    write_csv(output / '01_候选标注表.csv', annotation_fields, [{'candidate_id': r['candidate_id']} for r in case['candidates']])
    ordered = [{**r, '规则顺序': n} for n, (_, r) in enumerate(sorted(ranking, key=lambda r: r[0]), 1)]
    write_csv(output / '02_规则初筛输出.csv', ['规则顺序', '候选ID', '原始标题', '税前总价USD', '广告容量GB', '同机证据', '初筛结果'], ordered)
    rows = ''.join('<tr>' + ''.join('<td>' + html.escape(str(r[k])) + '</td>' for k in ('规则顺序', '候选ID', '原始标题', '税前总价USD', '广告容量GB', '初筛结果')) + '</tr>' for r in ordered)
    (output / '02_规则初筛输出_后看.html').write_text(page('真实候选的规则初筛输出', '<p class="note">此表使用已抓取的全部 40 份详情做离线规则排序；不是一次真实模型调查，也不是默认详情预算下的端到端结果。没有把未知的电池或状况当作通过。</p><table><tr><th>顺序</th><th>ID</th><th>原始标题</th><th>税前总价</th><th>广告容量</th><th>初筛结果</th></tr>' + rows + '</table>'))
    report_path = campaign / 'report.json'
    report = json.loads(report_path.read_text()) if report_path.exists() else {'passed': False, 'status': '执行未完成：没有最终报告' if (campaign / 'runtime').exists() else '尚未执行'}
    check_names = {'all_three_roles_succeeded': '各角色的全部调用成功', 'no_unresolved_provider_outcomes': '不存在未知或未完成的模型结果',
        'native_origin_confirmed': '真实调用来源确认（模拟运行时不适用）', 'roles_within_frozen_caps': '调用数符合冻结额度',
        'negative_observation_withheld': '电池更正为 87% 后撤回推荐', 'negative_supported_by_current_evidence': '不合格结论有当前证据支持',
        'correction_recalled': '电池纠正为 94% 后恢复推荐', 'corrections_used_review_only': '已有检查标准的证据纠正直接交独立审核',
        'new_workers_recovered_correction_context': '更换两个 worker 后仍能接续纠正流程与目标记忆',
        'positive_recalled': '初始合格候选得到推荐', 'excluded_candidate_never_recommended': '250 美元候选未被推荐',
        'independently_reviewed': '推荐经过独立审核', 'new_budget_preserved': '新预算 180 美元保持生效',
        'price_change_revokes': '涨到 190 美元后撤回推荐', 'fresh_memory_read_by_all_roles': '所有请求使用当前要求版本的记忆',
        'exact_five_role_completions': '完成规划一次、调查一次、审核三次', 'memory_snapshots_match_receipts': '实际请求与保存的记忆快照一致'}
    checks = ''.join('<tr><td>' + html.escape(check_names.get(k, k)) + '</td><td>' + ('通过' if v else '未通过') + '</td></tr>' for k, v in report.get('checks', {}).items())
    role_names = {'goal': '目标规划', 'planner': '候选调查', 'reviewer': '独立审核'}
    outputs = []
    database = campaign / 'runtime/tracking.sqlite3'
    if database.exists():
        with sqlite3.connect('file:' + str(database.resolve()) + '?mode=ro', uri=True) as db:
            for status, raw in db.execute('SELECT status,payload FROM purchase_goal_requests ORDER BY rowid'):
                request = json.loads(raw)
                if request['config']['requirements_revision'] != 2:
                    continue
                outputs.append({'角色': role_names[request['config']['role']], '回执状态': status,
                    '记忆快照ID': request['config'].get('working_memory_id'),
                    '原始模型输出': request.get('output', {}).get('data'),
                    '错误': request.get('output', {}).get('reason_code')})
    (output / '03_真实模型原始输出.json').write_text(json.dumps(outputs, ensure_ascii=False, indent=2))
    explanation = '<p>这组是受控流程：预算 200→180 美元；160 美元候选应推荐、250 美元候选应排除；同机电池更正为 87% 后应撤回，更正为 94% 后应恢复；涨价至 190 美元后再次撤回。</p><p class="note">模型可为真实调用，但商品、观察和时间是测试输入。这组不能代替上面 40 个真实 listing 的独立质量验收。</p>'
    raw_outputs = ''.join('<article><h2>' + html.escape(r['角色']) + '：' + html.escape(r['回执状态']) + '</h2><p>使用的记忆快照：' + html.escape(str(r['记忆快照ID'])) + '</p><pre>' + html.escape(json.dumps(r['原始模型输出'] or {'错误': r['错误']}, ensure_ascii=False, indent=2)) + '</pre></article>' for r in outputs)
    (output / '03_模型流程输出与评审.html').write_text(page('中文流程与真实模型输出', explanation + '<h2>验收条件</h2><table>' + checks + '</table><h2>逐角色原始输出</h2><p>下面保留模型原文，避免转述隐藏问题。角色与状态已中文标注。</p>' + raw_outputs))
    write_csv(output / '04_结果评审表.csv', ['步骤或候选ID', '是否同意系统结论', '问题类型', '你的判断和理由', '原始证据或引用'], [{}])
    write_csv(output / '04_评审者信息.csv', ['评审者代号', '类型_human或agent', '是否参与开发', '标注前是否看过系统输出'], [{}])
    instructions = '''<p>不需要实时评审。请你和另一位评审各自保留一份材料，完成后返回 CSV 和评审者信息。</p>
<ol><li>先打开 <a href="01_原始候选_先独立判断.html">原始候选</a>，填写 <a href="01_候选标注表.csv">候选标注表</a>。这是建立正确答案的步骤。</li>
<li>再看 <a href="02_规则初筛输出_后看.html">规则初筛结果</a> 与 <a href="03_模型流程输出与评审.html">模型流程输出</a>，填写 <a href="04_结果评审表.csv">结果评审表</a>。重点指出错推、漏推、过度拒绝、重复询问、历史记忆覆盖新证据等问题。</li>
<li>填写 <a href="04_评审者信息.csv">评审者信息</a>。你可以人工评审，也可以让另一 agent 评审；两者会分开记录，不能把 agent 评审冒充两位人工评审。若先看了系统输出，请如实填写，这份可做结果审核，但不作为盲标答案。</li></ol>
<h2>候选标注字段</h2><ul><li>eligibility：PASS=证据充分且满足要求；FAIL=有证据证明不满足；UNKNOWN=证据不足。</li>
<li>worth_investigating：true=值得继续调查；false=不值得。UNKNOWN 也可以值得调查。</li><li>value_grade：仅 PASS 填 1–3；FAIL 填 0；UNKNOWN 留空。</li>
<li>source_ids：填写页面列出的来源 ID，多个用英文分号分开；reason：用中文写判断依据。</li></ul>
<p class="note">同机电池、锁机和功能证据缺失时，不能仅凭标题或卖家自述标为已独立验证。请把缺失证据写出来；不会把 UNKNOWN 当作漏推或正确推荐来美化指标。</p>'''
    (output / '00_中文评审说明.html').write_text(page('InspectBeforeBuy：离线中文评审包', instructions))
    (output / '模型验收原始报告.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    manifest = {'scope': 'Chinese asynchronous review materials; labels are blank and not yet accepted gold', 'real_candidates': 40,
        'model_report_passed': report.get('passed'), 'real_model_requests_for_packaging': 0,
        'files': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in output.iterdir() if p.is_file()}}
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    archive = output.with_suffix('.zip')
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as package:
        for path in sorted(output.iterdir()):
            package.write(path, path.name)
    return {'folder': str(output), 'archive': str(archive), 'files': len(manifest['files']), 'real_candidates': 40, 'real_model_requests': 0}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--pool', type=Path, required=True)
    parser.add_argument('--campaign', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.pool, args.campaign, args.output), ensure_ascii=False))
