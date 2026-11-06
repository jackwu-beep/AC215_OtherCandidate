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
from inspectbeforebuy_api.ebay import parse_listing_url, safe_image_url
from inspectbeforebuy_api.goal_listing_assessment import listing_claims
from inspectbeforebuy_api.simulation.quality_review import copy_evidence, load_snapshot, price_text, source_record


def page(title, body):
    return '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>' + html.escape(title) + '</title><style>body{font:16px/1.7 system-ui;max-width:1100px;margin:40px auto;padding:0 24px;color:#17212b}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccd4db;padding:9px;text-align:left;overflow-wrap:anywhere}article{border:1px solid #ccd4db;border-radius:8px;padding:20px;margin:20px 0}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f2f4f7;padding:16px}.note{background:#fff4d6;padding:16px}a{color:#0755ac}.buyer-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,360px),1fr));gap:20px}.buyer-card{margin:0;min-width:0;display:flex;flex-direction:column}.buyer-card h2{font-size:20px}.photos{display:flex;flex-wrap:wrap;gap:12px}.photos img{max-width:100%;height:240px;object-fit:contain}.proof img{max-width:100%;max-height:440px;object-fit:contain}.open-listing{display:block;padding:12px;margin:12px 0;background:#eaf2f4;border-radius:8px;text-align:center;font-weight:600}details{margin-top:16px}summary{cursor:pointer}</style><h1>' + html.escape(title) + '</h1>' + body + '</html>'


LABELS={'storage_gb':('存储容量','GB'),'memory_gb':('内存','GB'),'battery_health_pct':('电池健康度','%'),
    'total_price_usd':('预算上限／范围','美元'),'shutter_count':('快门次数','次'),'model':('型号',''),
    'carrier_unlocked':('运营商解锁',''),'lens_mount':('镜头卡口',''),'lens_included':('是否包含镜头',''),
    'condition':('成色',''),'cpu_model':('处理器','')}


def readable_requirements(case):
    rows=[]
    for requirement in case['requirements']:
        label,unit=LABELS.get(requirement['attribute'],(requirement['attribute'],requirement.get('unit','')))
        target=requirement.get('target');op=requirement['operator']
        value=('是' if target else '否') if type(target) is bool else str(target)
        if op=='between':value=str(target[0])+' 到 '+str(target[1])+'（包含两端）'
        word={'eq':'正好／明确为','gte':'至少','gt':'大于','lte':'不超过','lt':'少于','between':'介于','known':'需要明确资料'}.get(op,op)
        proof='商品页明确规格／卖家声明' if requirement['evidence_kind']=='seller_statement' else '对应这件商品的图片、检测或检查证据' if requirement['evidence_kind']=='observation' else '买家确认'
        rows.append('<li><strong>'+html.escape(label)+'：</strong>'+html.escape(word+' '+value+' '+unit)+'；依据：'+proof+'</li>')
    if not any(r['attribute']=='total_price_usd' for r in case['requirements']):rows.append('<li><strong>预算：未设置。</strong>商品价格和运费仍会列出，供你判断。</li>')
    return '<ul>'+''.join(rows)+'</ul>'


def review_url(url):
    try:
        identity,variant,_=parse_listing_url(url)
        return 'https://www.ebay.com/itm/'+identity+('?var='+variant if variant else '')
    except ValueError:return ''


def buyer_card(index,row,snapshot,source,events,notes):
    item=snapshot['item'];raw=snapshot.get('raw',{});price=source['price_evidence']
    url=review_url(source['listing_url'])
    link='<a class="open-listing" href="'+html.escape(url,quote=True)+'" target="_blank" rel="noopener noreferrer">在 eBay 打开这件商品 ↗</a>' if url else '<p>未提供可核对的商品链接</p>'
    availability=source['availability'];stock=availability[0] if availability else {}
    state={'IN_STOCK':'抓取时在售','OUT_OF_STOCK':'抓取时已无库存'}.get(stock.get('estimatedAvailabilityStatus'),'抓取时未提供可靠在售状态')
    quantity=stock.get('estimatedRemainingQuantity',stock.get('estimatedAvailableQuantity'))
    if quantity is not None:state+='；剩余 '+str(quantity)+' 件'
    claims=listing_claims({'snapshot':snapshot,'item_id':row['candidate_id'],'title':item['title']})
    facts=[('在售状态',state),('商品单价／当前报价',price['item_price_display']),('运费',price['shipping_display']),
        ('税前固定总价',price['before_tax_total_display']),('报价方式',price['sale_type_display']),('税费',price['tax_status']),
        ('卖家标注成色',{'Used':'二手','New':'全新','For parts or not working':'配件机／不能正常使用'}.get(item.get('condition'),str(item.get('condition') or '未说明'))),('材料保存时间',str(source['captured_at']))]
    returns=raw.get('returnTerms') or {}
    facts.append(('卖家退货政策',{True:'卖家接受退货，具体条款见原文',False:'卖家标注不接受退货'}.get(returns.get('returnsAccepted'),'抓取资料未明确；请查看商品页')))
    location=raw.get('itemLocation') or {}
    if location:facts.append(('发货地',' / '.join(str(location[k]) for k in ('city','stateOrProvince','country') if location.get(k))))
    for attr in ('model','storage_gb','memory_gb','battery_health_pct','shutter_count','lens_mount','cpu_model'):
        claim=claims.get(attr)
        if claim:
            label,unit=LABELS.get(attr,(attr,''));value=claim.get('value')
            shown=(format(value,'g') if type(value) in (int,float) else str(value))+' '+unit if value is not None else '有多种说法，请核对原文'
            facts.append((label+'（商品页写法）',shown))
    seller=raw.get('seller') or {}
    if isinstance(seller,dict) and seller.get('username'):
        facts.append(('卖家',seller['username']))
        if seller.get('feedbackPercentage') is not None:facts.append(('卖家好评比例',str(seller['feedbackPercentage'])+'%（'+str(seller.get('feedbackScore','未知'))+' 条反馈）'))
    essential=['商品单价／当前报价','运费','税前固定总价','存储容量（商品页写法）','电池健康度（商品页写法）','快门次数（商品页写法）','在售状态','报价方式','卖家标注成色','卖家退货政策']
    indexed=dict(facts)
    table='<table>'+''.join('<tr><th>'+html.escape(k)+'</th><td>'+html.escape(indexed[k])+'</td></tr>' for k in essential if k in indexed)+'</table>'
    table+='<details><summary>更多参数、卖家反馈和保存时间</summary><table>'+''.join('<tr><th>'+html.escape(k)+'</th><td>'+html.escape(v)+'</td></tr>' for k,v in facts if k not in essential)+'</table></details>'
    translated=''
    if notes:
        original=item['title']+'\n'+item.get('description','')+'\n'+json.dumps(events,ensure_ascii=False)
        if any(not n.get('source_quote') or n['source_quote'] not in original for n in notes.get('seller_notes',[])):
            raise ValueError('review_translation_requires_original_quote')
        translated='<h3>卖家说了什么（中文说明）</h3><ul>'+''.join('<li>'+html.escape(n['text'])+'<details><summary>对应的原文</summary><blockquote>'+html.escape(n['source_quote'])+'</blockquote></details></li>' for n in notes.get('seller_notes',[]))+'</ul>'
        if notes.get('unknowns'):translated+='<h3>还不知道的事</h3><ul>'+''.join('<li>'+html.escape(t)+'</li>' for t in notes['unknowns'])+'</ul>'
    proof=''
    for event in events:
        file=html.escape(event['review_file'],quote=True)
        proof+='<div class="proof"><h3>已保存的图片／补充证据</h3><a href="'+file+'" target="_blank" rel="noopener">'
        if Path(event['review_file']).suffix.lower() in ('.jpg','.jpeg','.png','.webp'):proof+='<img src="'+file+'" alt="这件商品的原始图片证据，点击放大">'
        else:proof+='打开原始材料'
        proof+='</a><p>来源：'+html.escape(event['source_id'])+'。请自己核对图片内容、归属和有效性。</p></div>'
    gallery=[url for url in item.get('gallery',[]) if safe_image_url(url)]
    photos='<details><summary>查看卖家全部 '+str(len(gallery))+' 张照片（需要联网）</summary><div class="photos">'+''.join('<a href="'+html.escape(url,quote=True)+'" target="_blank" rel="noopener"><img loading="lazy" src="'+html.escape(url,quote=True)+'" alt="卖家照片 '+str(n)+'"></a>' for n,url in enumerate(gallery,1))+'</div></details>'
    original='<details><summary>查看卖家的完整说明和商品参数（原文）</summary><pre>'+html.escape(item.get('description',''))+'</pre></details>'
    aspects=raw.get('localizedAspects') or []
    original=original.replace('</details>','<table>'+''.join('<tr><th>'+html.escape(str(a.get('name','')))+'</th><td>'+html.escape(str(a.get('value','')))+'</td></tr>' for a in aspects)+'</table><p>退货条款原文</p><pre>'+html.escape(json.dumps(returns,ensure_ascii=False,indent=2))+'</pre></details>')
    questions='<h3>请你判断</h3><p>① 值不值得继续调查：值得／不值得／不确定？<br>② 你的理由是什么？<br>③ 你还想确认什么？</p><p>“值得调查”不等于“已经可以购买”。缺资料时可以先选“不确定”。</p>'
    return '<article class="buyer-card"><h2>商品 '+str(index)+' · '+html.escape(item['title'])+'</h2>'+link+table+translated+proof+photos+original+questions+'</article>'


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
    notes_path=pool/'review-context.zh.json'
    reader_notes=json.loads(notes_path.read_text()) if notes_path.exists() else {}
    goal = {'requirements': case['requirements'], 'intent': {'requirements': case['requirements']},
        'budget_scope': case['budget_scope'], 'value_priorities': [], 'requirements_revision': 1}
    cards, ranking, sources, buyer_cards = [], [], [], []
    for index, row in enumerate(case['candidates'], 1):
        snapshot = load_snapshot(pool,row)
        item = snapshot['item']
        facts = item['listing_facts']
        source_record_value = source_record(case,row,snapshot)
        source_record_value['availability']=snapshot.get('raw',{}).get('estimatedAvailabilities',[])
        source_record_value['listing_created_at']=snapshot.get('raw',{}).get('itemCreationDate')
        sources.append(source_record_value)
        price_details = source_record_value['price_evidence']
        events=copy_evidence(pool,case,row,output)
        buyer_cards.append(buyer_card(index,row,snapshot,source_record_value,events,reader_notes.get(row['candidate_id'])))
        evidence_links=''.join('<p>补证来源：'+html.escape(e['source_id'])+' · 可获取时间：'+str(e['available_after_seconds'])
            +' 秒 · <a href="'+html.escape(e['review_file'],quote=True)+'">查看原始补证材料</a></p><pre>'
            +html.escape(json.dumps(e['observations'],ensure_ascii=False,indent=2))+'</pre>' for e in events)
        total = snapshot_total(snapshot)
        key, _, _ = priority(goal, {'snapshot': snapshot})
        title = item['title']
        excluded = exclusion(goal, {'snapshot': snapshot, 'item_id': row['candidate_id']})
        url = snapshot.get('raw', {}).get('itemWebUrl', '')
        link = '<a href="' + html.escape(url, quote=True) + '">原始商品链接</a>' if url.startswith('https://') else ''
        cards.append('<article><h2>' + str(index) + '. ' + html.escape(title) + '</h2><p>候选 ID：' + html.escape(row['candidate_id'])
            + '</p><pre>' + html.escape(price_text(price_details)) + '</pre><p>广告容量：' + html.escape(str(facts.get('storage_gb') or '未知'))
            + ' GB（广告信息，未独立验机）<br>补证材料：'+('见下方原始文件，需核对归属和有效性' if events else '未提供')+'<br>来源 ID：listing:' + html.escape(row['candidate_id'])
            + '<br>选定商品／变体：' + html.escape(row['candidate_id'])
            + '<br>采集时间：' + html.escape(str(source_record_value['captured_at']))
            + '<br>商品创建时间：'+html.escape(str(source_record_value['listing_created_at'] or '未知'))
            + '<br>库存／数量原始记录：'+html.escape(json.dumps(source_record_value['availability'],ensure_ascii=False))
            + '<br>快照 SHA256：' + row['snapshot_sha256'] + '<br>' + link + '</p><details><summary>原始卖家描述（不构成独立验机）</summary><pre>'
            + html.escape(item.get('description', '')) + '</pre></details>'+evidence_links+'</article>')
        ranking.append((key, {'候选ID': row['candidate_id'], '原始标题': title, '税前总价USD': '' if total is None else total / 100,
            '商品单价或当前报价':price_details['item_price_display'],'运费':price_details['shipping_display'],
            '报价类型':price_details['sale_type_display'],'已知价格下界':price_details['known_lower_bound_display'],
            '税费状态':price_details['tax_status'],'币种说明':price_details['currency_status'],
            '广告容量GB': facts.get('storage_gb') or '', '同机证据': '有待评审补证' if events else '未提供', '初筛结果': excluded or '可继续调查，尚不能推荐购买'}))
    source = output / '01_原始候选_先独立判断.html'
    source_label='真实 eBay 商品的冻结记录' if case['source_mode']=='marketplace_snapshot' else '模拟测试样例，不是实时商品'
    intro='<p>请按下面的要求查看商品和照片，再独立判断是否值得继续调查。无需技术背景，查看材料不产生模型调用。</p><p>资料来源：'+source_label+'</p><h2>这次想买什么</h2>'+readable_requirements(case)
    if reader_notes.get('__task__'):
        if reader_notes['__task__'].get('source_quote')!=case['request']:raise ValueError('review_task_translation_mismatch')
        intro+='<p>'+html.escape(reader_notes['__task__']['text'])+'</p>'
    intro+='<details><summary>查看原始任务</summary><p>'+html.escape(case['request'])+'</p></details><p class="note">价格和状态记录于材料保存时间，最新情况以 eBay 页面为准。请先独立判断，再看系统结果。</p>'
    (output/'00_先看这页_中文买家版.html').write_text(page('先看商品，再给出你的判断',intro+'<div class="buyer-grid">'+''.join(buyer_cards)+'</div><h2>怎样交回意见</h2><p>最简单：直接回复“商品 1：值得／不值得／不确定；理由；还想确认什么”，商品 2 同样填写。也可以填写 <a href="给评审填写.csv">中文意见表</a>。请附评审者代号，以及是否在判断前看过系统结果。</p><p>这张简表先收集调查意见。“不确定”不会被自动当作“不值得”。正式购买推荐评分还需要逐项核对证据；如需完成这一步，再看 <a href="00_中文评审说明.html">详细填写说明</a>。不熟悉的项目可以先留空，我们会单独复核。</p>'))
    write_csv(output/'给评审填写.csv',['商品编号','candidate_id','商品链接','是否值得继续调查_值得或不值得或不确定','你的理由','还想确认什么','评审者代号','是否已看系统结果'],
        [{'商品编号':n,'candidate_id':r['candidate_id'],'商品链接':review_url(r['listing_url'])} for n,r in enumerate(sources,1)])
    source.write_text(page(str(len(sources))+' 个候选：先看原始证据', '<p>任务：'+html.escape(case['request'])+'</p><pre>'+html.escape(json.dumps(case['requirements'],ensure_ascii=False,indent=2))+'</pre>'
        + '<p class="note">这是开发试标池。缺少同机检查不能标为购买达标；可以单独标记“值得继续调查”。此页不包含 agent 的评分或推荐结论。</p>' + ''.join(cards)))
    annotation_fields = ['candidate_id', 'eligibility', 'worth_investigating', 'value_grade', 'source_ids', 'reason']
    write_csv(output / '01_候选标注表.csv', annotation_fields, [{'candidate_id': r['candidate_id']} for r in case['candidates']])
    ordered = [{**r, '规则顺序': n} for n, (_, r) in enumerate(sorted(ranking, key=lambda r: r[0]), 1)]
    fields=['规则顺序','候选ID','原始标题','商品单价或当前报价','运费','报价类型','税前总价USD','已知价格下界','税费状态','币种说明','广告容量GB','同机证据','初筛结果']
    write_csv(output / '02_规则初筛输出.csv', fields, ordered)
    rows = ''.join('<tr>' + ''.join('<td>' + html.escape(str(r[k])) + '</td>' for k in fields) + '</tr>' for r in ordered)
    (output / '02_规则初筛输出_后看.html').write_text(page('候选的规则初筛输出', '<p class="note">此表使用已抓取的全部详情做离线规则排序；不是一次真实模型调查，也不是默认详情预算下的端到端结果。没有把未知的电池或状况当作通过。</p><table><tr>'+''.join('<th>'+k+'</th>' for k in fields)+'</tr>' + rows + '</table>'))
    (output / '01_来源与价格证据.json').write_text(json.dumps(sources,ensure_ascii=False,indent=2))
    report_path = campaign / 'report.json'
    if not report_path.exists() and (campaign/'execution.json').exists():
        report_path=campaign/'execution.json'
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
    databases=[campaign/'runtime/tracking.sqlite3',campaign/case['case_id']/'runtime/tracking.sqlite3']
    for database in databases:
        if not database.exists():continue
        with sqlite3.connect('file:' + str(database.resolve()) + '?mode=ro', uri=True) as db:
            for status, raw in db.execute('SELECT status,payload FROM purchase_goal_requests ORDER BY rowid'):
                request = json.loads(raw)
                outputs.append({'角色': role_names[request['config']['role']], '回执状态': status,
                    '要求版本':request['config']['requirements_revision'],
                    '记忆快照ID': request['config'].get('working_memory_id'),
                    '原始模型输出': request.get('output', {}).get('data'),
                    '错误': request.get('output', {}).get('reason_code')})
    (output / '03_真实模型原始输出.json').write_text(json.dumps(outputs, ensure_ascii=False, indent=2))
    if 'new_budget_preserved' in report.get('checks',{}):
        explanation='<p>关联运行是独立的受控记忆更正流程，包含预算、同机电池更正与涨价；不能作为上述真实候选池的购买质量结果。</p>'
    else:
        explanation='<p>关联任务：'+html.escape(case['request'])+'</p><p>候选来源：'+html.escape(case['source_mode'])+'</p><p>运行范围：'+html.escape(str(report.get('scope',report.get('status','未执行'))))+'</p>'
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
<p class="note">只按任务列出的条件和逐字段证据要求判断。容量等明确规格可以使用 listing 证据，除非该条件明确要求 observation；电池等 observation 条件需要对应出售设备的证据。不要擅自加入锁机、外观或维修等额外硬条件。初始“值得调查”只根据调查前可见信息标注，最终 eligibility 根据截止前允许获得的证据标注。请核对单价、运费、币种及报价类型；运费或总价未知不等于商品单价未知。</p>'''
    (output / '00_中文评审说明.html').write_text(page('InspectBeforeBuy：离线中文评审包', instructions))
    (output / '模型验收原始报告.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    manifest = {'scope': 'Chinese asynchronous review materials; labels are blank and not yet accepted gold', 'real_candidates': len(sources),
        'model_report_passed': report.get('passed'), 'real_model_requests_for_packaging': 0,
        'files': {str(p.relative_to(output)): hashlib.sha256(p.read_bytes()).hexdigest() for p in output.rglob('*') if p.is_file()}}
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    archive = output.with_suffix('.zip')
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as package:
        for path in sorted(output.rglob('*')):
            if path.is_file():package.write(path,str(path.relative_to(output)))
    return {'folder': str(output), 'archive': str(archive), 'files': len(manifest['files']), 'real_candidates': len(sources), 'real_model_requests': 0}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--pool', type=Path, required=True)
    parser.add_argument('--campaign', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.pool, args.campaign, args.output), ensure_ascii=False))
