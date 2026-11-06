import json
import shutil
from pathlib import Path

from .quality_bundle import artifact, sha256


def load_snapshot(pool, candidate):
    data = artifact(pool,candidate['snapshot_file']).read_bytes()
    if sha256(data) != candidate['snapshot_sha256']:
        raise ValueError('quality_review_snapshot_changed')
    value = json.loads(data)
    value = value.get('snapshot',value)
    if value['item']['item_id'] != candidate['candidate_id']:
        raise ValueError('quality_review_candidate_mismatch')
    return value


def money(value):
    if not value:
        return '未知'
    amount,currency = value.get('amount_minor'),value.get('currency')
    if type(amount) is not int or amount < 0 or not isinstance(currency,str) or not currency:
        raise ValueError('quality_review_invalid_money')
    return currency+' '+format(amount/100,'.2f')


def prices(snapshot):
    facts=snapshot['item'].get('listing_facts') or {}
    item,shipping=facts.get('item_price'),facts.get('shipping_price')
    item_text,shipping_text=money(item),money(shipping)
    same=bool(item and shipping and item['currency']==shipping['currency'])
    subtotal={'amount_minor':item['amount_minor']+shipping['amount_minor'],'currency':item['currency']} if same else None
    lower=subtotal or item
    sale=facts.get('sale_type','unknown')
    fixed=sale=='fixed_price'
    return {'item_price':item,'shipping_price':shipping,'sale_type':sale,
        'item_price_display':item_text,'shipping_display':shipping_text,
        'known_lower_bound':lower,'known_lower_bound_display':money(lower),
        'before_tax_total':subtotal if fixed else None,
        'before_tax_total_display':money(subtotal) if fixed else '未知（报价非固定最终价格）',
        'sale_type_display':{'fixed_price':'固定价格','auction':'竞拍当前报价，不是最终成交价'}.get(sale,'报价类型未知'),
        'tax_status':'未含税；到手总价尚需税费确认',
        'shipping_status':'已知' if shipping else '运费未知，已知商品价仍须展示',
        'currency_status':'币种不同，不能直接相加' if item and shipping and not same else '原币种；未换汇'}


def source_record(case,candidate,snapshot):
    item=snapshot['item']
    return {'candidate_id':candidate['candidate_id'],'source_id':'listing:'+candidate['candidate_id'],
        'snapshot_sha256':candidate['snapshot_sha256'],'snapshot_file':candidate['snapshot_file'],
        'captured_at':snapshot.get('fetched_at',case['collected_at']),
        'listing_url':snapshot.get('raw',{}).get('itemWebUrl',''),
        'title':item.get('title',''),'listing_facts':item.get('listing_facts',{}),
        'price_evidence':prices(snapshot),'requirements':case['requirements'],'budget_scope':case['budget_scope'],
        'evidence_schedule':[e for e in case.get('evidence_schedule',[]) if e['candidate_id']==candidate['candidate_id']]}


def copy_evidence(pool,case,candidate,output):
    result=[]
    for event in case.get('evidence_schedule',[]):
        if event['candidate_id']!=candidate['candidate_id']:
            continue
        source=artifact(pool,event['artifact_file'])
        if sha256(source.read_bytes())!=event['artifact_sha256']:
            raise ValueError('quality_review_evidence_changed')
        target=Path(output)/'assets'/(event['artifact_sha256']+source.suffix)
        target.parent.mkdir(parents=True,exist_ok=True)
        if not target.exists():shutil.copyfile(source,target)
        result.append({**event,'review_file':str(target.relative_to(output))})
    return result


def price_text(value):
    return '\n'.join(label+': '+value[key] for label,key in (
        ('商品单价／当前报价','item_price_display'),('运费','shipping_display'),
        ('税前固定总价','before_tax_total_display'),('已知价格下界','known_lower_bound_display'),
        ('报价类型','sale_type_display'),('税费','tax_status'),('运费状态','shipping_status'),('币种','currency_status')))
