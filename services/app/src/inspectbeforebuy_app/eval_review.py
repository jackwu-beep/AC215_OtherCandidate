import os
import json
from pathlib import Path
from zoneinfo import ZoneInfo
from datetime import datetime

import streamlit as st

from inspectbeforebuy_api.eval10.dataset import load, validate, LABELS
from inspectbeforebuy_api.eval10.workspace import DATASET, budget_for, attach_image, image_records, review_image, review_task, results, readiness


def partial_data(budget):
    with budget.connect() as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('partial_runs','partial_events')")}
        if tables != {'partial_runs', 'partial_events'}:
            return [], []
        runs = [{**dict(r), 'payload': json.loads(r['payload'])} for r in db.execute('SELECT * FROM partial_runs ORDER BY updated DESC,identity')]
        events = [{**dict(r), 'payload': json.loads(r['payload'])} for r in db.execute('SELECT * FROM partial_events ORDER BY virtual_minute,id')]
    return runs, events


def show_partial(budget):
    st.write('阶段结果不计入完整采购成功率。')
    st.caption('WAITING_ASSET：等待测试图片素材；WAITING_SELLER：场景中的卖家尚未回复。两种等待分别记录。')
    runs, events = partial_data(budget)
    if not runs:
        st.info('尚无阶段运行。筛选开始后，日志会显示在这里。')
        return
    summaries = []
    for run in runs:
        payload = run['payload']
        assets = payload.get('waiting_assets', [])
        calls = payload.get('model_requests', payload.get('model_calls', 0))
        summaries.append({'任务': run['task_id'], '批次': payload.get('attempt', 'initial'), '状态': run['state'],
            '虚拟分钟': payload.get('virtual_minute', max((e['virtual_minute'] for e in events if e['run_id'] == run['identity']), default=0)),
            '等待素材': assets if isinstance(assets, str) else ', '.join(str(a) for a in assets),
            '模型请求数': len(calls) if isinstance(calls, (list, dict)) else calls,
            '采购任务': run['goal_id']})
    st.dataframe(summaries, hide_index=True, width='stretch')
    run_id = st.selectbox('查看阶段日志', [r['identity'] for r in runs],
        format_func=lambda key: next(r['task_id'] + ' · ' + r['payload'].get('attempt', 'initial') + ' · ' + r['state'] for r in runs if r['identity'] == key))
    current = next(r for r in runs if r['identity'] == run_id)
    selected = [e for e in events if e['run_id'] == run_id]
    decision = current['payload'].get('decision')
    if decision:
        st.subheader('购买建议' if decision['outcome'] == 'BUY_READY' else '停止结论')
        st.success(decision['reason'])
        if decision['recommendations']:
            st.dataframe([{'推荐候选': c['listing_id'], '税前含运费': '$' + format(c['item_plus_shipping_minor'] / 100, '.2f'),
                '逐项条件': '全部满足', '复核': '已完成'} for c in decision['recommendations']], hide_index=True, width='stretch')
    negotiations = current['payload'].get('negotiations', [])
    if negotiations:
        st.subheader('议价与停止沟通')
        labels = {'FIRM_PRICE': '卖家不议价', 'PRICE_ACCEPTABLE': '报价在预算内', 'AGREED': '卖家接受报价'}
        actions = {'BUY_RECOMMENDED': '直接向买家提出购买建议', 'VERIFY_PRICE': '停止沟通，等待核实可执行价格',
            'COMPARE_ALTERNATIVES': '结束议价，比较其他候选', 'COMPLETE_CHECKS': '议价已结束，继续补齐关键证据'}
        st.dataframe([{'候选': n['listing_id'], '议价结果': labels.get(n['summary']['status'], n['summary']['status']),
            '下一步': actions.get(n['summary']['buyer_action'], n['summary']['buyer_action'])}
            for n in negotiations], hide_index=True, width='stretch')
        audits = list(current['payload'].get('closed_price_audit', {}).values())
        if audits:
            st.caption('价格讨论结束后新增消息：' + str(sum(len(a['sent_after_final_reply']) for a in audits)) +
                '；重复议价请求已拦截：' + str(sum(a['outbox_count_unchanged'] for a in audits)))
    attributes = {'total_price_usd': '含运费总价', 'storage_gb': '存储容量',
        'battery_health_pct': '电池健康度', 'screen_no_visible_cracks': '屏幕无可见裂痕'}
    candidates = [c for c in current['payload'].get('candidates', []) if isinstance(c, dict)]
    if candidates:
        st.subheader('当前还缺什么')
        for candidate in candidates:
            unresolved = [attributes.get(c['attribute'], c['attribute']) for c in candidate['checks'] if c['status'] != 'MET']
            failed = [attributes.get(c['attribute'], c['attribute']) for c in candidate['checks'] if c['status'] == 'UNMET']
            description = '待确认 ' + '、'.join(unresolved) if unresolved else '已记录的条件均满足'
            if failed:
                description = '已排除：' + '、'.join(failed) + '不满足购买条件'
            if not candidate['checks']:
                description = '筛选阶段已结束，未进入逐项询证'
            if candidate.get('last_error'):
                description = '分析未完成，需要复核：' + candidate['last_error']
            elif candidate['checks'] and not unresolved and not candidate.get('coverage_reviewed', False):
                description = '条件已记录，复核未完成'
            st.write(candidate['listing_id'] + '：' + description)
            for question in candidate.get('questions', []):
                st.caption(question)
    st.subheader('已保存的筛选与等待过程')
    if selected:
        st.dataframe([{'虚拟分钟': e['virtual_minute'], '事件': e['kind'],
            '内容': json.dumps(e['payload'], ensure_ascii=False)} for e in selected],
            hide_index=True, width='stretch')
        for event in selected:
            with st.expander(str(event['virtual_minute']) + ' 分钟 · ' + event['kind']):
                st.json(event['payload'])
    else:
        st.write('该阶段运行尚无事件日志。')
    with st.expander('阶段状态详情'):
        st.json(current['payload'])


def render():
    st.set_page_config(page_title='采购评测检查', layout='wide')
    st.title('采购评测检查')
    st.caption('本页不调用模型，不发送卖家消息，也不启动正式评测。')
    budget = budget_for()
    if not budget.path.is_file():
        st.info('请先运行 scripts/eval10.py prepare，建立共用预算账本。')
        return
    data = load(Path(os.getenv('IBB_EVAL10_DATASET', str(DATASET))))
    status = budget.status()
    columns = st.columns(4)
    for column, label, value in zip(columns, ['已知用量估算', '在途／未知预留', '剩余硬额度', '自动停止线'],
            [status['charged_usd'], status['reserved_usd'], status['remaining_usd'], status['automatic_stop_usd']]):
        column.metric(label, '$' + format(value, '.5f'))
    st.caption('费用按未缓存单价估算，预留单独占额。缓存命中数量未回报时，不扣减缓存折扣。')
    when = datetime.fromisoformat(status['formal_not_before']).astimezone(ZoneInfo('America/New_York'))
    st.info('正式评测：关闭。最早启用时间：' + when.strftime('%Y-%m-%d %H:%M %Z') + '；时间到达不会自动启动。')
    check = validate(data)
    st.caption('60 个受控任务 · 开发 10 / 正式 40 / 边界 10 · 数据指纹 ' + check['sha256'][:12])
    preview_tab, image_tab, partial_tab, result_tab = st.tabs(['数据预览', '图片与检查清单', '筛选与等待日志', '结果与费用'])
    with preview_tab:
        split = st.selectbox('任务集合', ['development', 'test', 'edge'],
            format_func=lambda s: {'development': '开发 10 例', 'test': '正式 40 例', 'edge': '边界 10 例'}[s])
        choices = [t for t in data['tasks'] if t['split'] == split]
        task_id = st.selectbox('选择任务', [t['task_id'] for t in choices],
            format_func=lambda key: key + ' · ' + next(t['label'] for t in choices if t['task_id'] == key))
        task = next(t for t in choices if t['task_id'] == task_id)
        st.write(task['public']['request'])
        st.dataframe([{'候选': r['listing_id'], '商品': r['title'], '存储': str(r['storage_gb']) + ' GB',
            '商品价': '$' + format(r['item_minor'] / 100, '.2f'), '运费': '$' + format(r['shipping_minor'] / 100, '.2f'),
            '卖家声明电池': str(r['declared_battery_health_pct']) + '%',
            '电池证据': '待截图' if r['battery_evidence'] == 'image_required' else '当前 listing 信息'}
            for r in task['public']['listings']], hide_index=True, width='stretch')
        st.subheader('预期答案')
        st.write({'BUY_READY': '至少一个候选可买', 'NO_SUITABLE_OPTION': '没有满足条件的候选',
            'INSUFFICIENT_EVIDENCE': '截止前无法取得关键证据'}[task['expected']['outcome']])
        st.write('允许推荐：', ', '.join(task['expected']['acceptable_listing_ids']) or '无')
        st.caption('预期答案来自受控世界，供检查；不会发送给被测 agent。')
        st.dataframe([{'候选': key, '真实电池': w['facts']['battery_health_pct'],
            '无可见裂痕': w['facts']['screen_no_visible_cracks'], '可取得证据': w['evidence_obtainable'],
            '延迟分钟': w['evidence_delay_minutes'], '可用总价': '$' + format(w['executable_total_minor'] / 100, '.2f')}
            for key, w in task['world']['candidates'].items()], hide_index=True, width='stretch')
        st.subheader('卖家事件')
        if task['world']['events']:
            st.json(task['world']['events'], expanded=False)
        else:
            st.write('资料已在 listing 中，无需联系卖家。')
        note = st.text_input('问题备注（可选）', key='task_note_' + task_id)
        yes, no = st.columns(2)
        if yes.button('预期答案正确', key='task_yes_' + task_id):
            review_task(budget, task, 'approved', note)
            st.success('检查记录已保存')
        if no.button('标记需要修改', key='task_no_' + task_id):
            review_task(budget, task, 'needs_change', note)
            st.success('问题已记录，冻结数据没有被改写')
        st.subheader('场景覆盖')
        st.dataframe([{'场景': LABELS[f], '正式任务数': sum(t['split'] == 'test' and t['family'] == f for t in data['tasks'])}
            for f in LABELS], hide_index=True)
    with image_tab:
        slots = {a['asset_id']: a for a in data['assets']}
        asset_id = st.selectbox('图片槽位', list(slots), format_func=lambda key: key + ' · ' + slots[key]['label'])
        asset = slots[asset_id]
        st.write('应检查的属性：', asset['attribute'])
        st.write('图上应支持的值：', '无法判断' if asset['expected_value'] is None else str(asset['expected_value']))
        for item in asset['checklist']:
            st.write('• ' + item)
        st.caption('普通电量百分比不是电池健康度；反光图不能直接证明屏幕完好。')
        uploaded = st.file_uploader('上传 GPT 生成的原图', type=['png', 'jpg', 'jpeg'], key='image_' + asset_id, max_upload_size=4)
        st.caption('接受 PNG/JPEG，单张最大 4 MiB、2000 万像素。')
        if uploaded and st.button('保存这张图片', key='save_' + asset_id):
            try:
                attach_image(budget, asset_id, uploaded.getvalue(), data)
                st.success('已保存；请检查实际图片后确认')
            except ValueError as error:
                st.error(str(error))
        saved = image_records(budget).get(asset_id)
        if saved:
            st.image(saved['path'], width=360)
            st.write('状态：', {'pending': '待检查', 'approved': '已确认', 'rejected': '需重新生成'}[saved['verdict']])
            if saved['note']:
                st.caption(saved['note'])
            note = st.text_input('图片问题（可选）', key='image_note_' + asset_id)
            yes, no = st.columns(2)
            if yes.button('图片符合预期', key='image_yes_' + asset_id):
                review_image(budget, asset_id, 'approved', note)
                st.rerun()
            if no.button('图片不对，需重生成', key='image_no_' + asset_id):
                review_image(budget, asset_id, 'rejected', note)
                st.rerun()
        else:
            st.warning('尚未提供图片。这里没有使用旧 demo 图片或假占位图。')
        st.write('待提供／确认：', ', '.join(readiness(budget, data)['pending_images']) or '全部图片已确认')
    with partial_tab:
        show_partial(budget)
    with result_tab:
        rows = results(budget)
        st.write('正式评测：尚未运行')
        st.caption('连通性记录只验证接口、预算与归档，不计算 40 任务成功率。')
        if rows:
            for row in rows:
                payload = row['payload']
                label = {'real_provider_json': '真实接口 JSON 返回', 'dataset_decision': '任务读取与结果归档',
                    'production_goal_planning': '真实采购规划步骤'}.get(payload.get('check'), row['task_id'])
                passed = payload.get('passed', payload.get('grade', {}).get('passed', False)) and not payload.get('last_error')
                with st.expander(label + ' · ' + ('通过' if passed else '需检查')):
                    if payload.get('last_error') == 'goal_strict_comparison_requires_clarification':
                        st.warning('这次接口已返回，但中文“不超过”的校验触发澄清。代码已修复并离线回归，尚未追加真实复测。')
                    st.json(row['payload'])
        else:
            st.write('尚无连通性或评测结果。')
        requests = status['requests']
        if requests:
            st.dataframe([{'调用': r['id'], '阶段': r['phase'], '用途': r['label'], '状态': r['status'],
                '已结算 USD': r['charged'] / 1_000_000_000 if r['charged'] is not None else None,
                '预留上限 USD': r['ceiling'] / 1_000_000_000, 'request_id': r['request_id']}
                for r in requests], hide_index=True, width='stretch')
        st.json(readiness(budget, data), expanded=False)
