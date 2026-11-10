import re
import unicodedata


def model_key(value):
    text=unicodedata.normalize('NFKC',value).casefold()
    text=re.sub(r'(\bgalaxy\s*s\s*\d+)\s*\+',r'\1 plus',text)
    text=re.sub(r'(?<=[a-z])(?=\d{2,}\s*(?:gb|tb|[gt])\b)',' ',text)
    families=[('iphone',r'i\s*phone\s*(\d+)\s*(pro\s*max|pro|plus|mini|max)?(?![a-z0-9])'),
        ('pixel',r'pixel\s*(\d+)\s*(pro\s*fold|pro\s*xl|pro|fold|xl|a)?(?![a-z0-9])'),
        ('galaxy',r'galaxy\s*(s\s*\d+)\s*(ultra|plus|fe)?(?![a-z0-9])')]
    for family,pattern in families:
        match=re.search(pattern,text)
        if match:
            return family,re.sub(r'\s+','',match[1]),re.sub(r'\s+','',match[2] or '')
    if re.search(r'mac\s*book',text):
        series=re.search(r'mac\s*book\s*(air|pro)\b',text)
        chip=re.search(r'\bm\d+(?:\s*(?:pro|max|ultra))?\b',text)
        size=re.search(r'\b(1[1-6](?:\.\d+)?)\s*(?:inch|inches|in\b|["″])',text)
        year=re.search(r'\b20[12]\d\b',text)
        return 'macbook',series[1] if series else '',re.sub(r'\s+','',chip[0]) if chip else '',size[1] if size else '',year[0] if year else ''
    roman={'i':'1','ii':'2','iii':'3','iv':'4','v':'5','vi':'6','vii':'7'}
    patterns=[('sony',r'(?<![a-z0-9])(?:a(?:lpha)?\s*)7\s*([crs]?)\s*(?:mark\s*)?(vii|iii|ii|iv|vi|i|v|[1-7])?(?![a-z0-9])'),
        ('nikon',r'\bz\s*([5-9])\s*(?:mark\s*)?(iii|ii|i|[1-3])?(?![a-z0-9])'),
        ('canon',r'\b(?:eos\s*)?r\s*([35678])\s*(?:mark\s*)?(iii|ii|i|[1-3])?(?![a-z0-9])'),
        ('fujifilm',r'\bx\s*100\s*()(?:mark\s*)?(vii|iii|ii|iv|vi|i|v|[1-7])?(?![a-z0-9])')]
    for family,pattern in patterns:
        match=re.search(pattern,text)
        if match:
            generation=roman.get(match[2],match[2]) or '1'
            return family,match[1],generation
    return None


def model_keys(value):
    text=unicodedata.normalize('NFKC',value).casefold()
    pattern=r'i\s*phone\s*\d+|pixel\s*\d+|galaxy\s*s\s*\d+|mac\s*book|(?<!\w)(?:a(?:lpha)?\s*7\s*[crs]?|z\s*[5-9]|(?:eos\s*)?r\s*[35678]|x\s*100)'
    starts=[m.start() for m in re.finditer(pattern,text,re.I)]
    keys=[]
    for start,end in zip(starts,[*starts[1:],len(text)]):
        fragment=text[start:end]
        key=model_key(fragment)
        if key:
            keys.append(key)
            if key[0]=='macbook':
                keys.extend((key[0],key[1],re.sub(r'\s+','',m[0]),*key[3:]) for m in re.finditer(r'\bm\d+(?:\s*(?:pro|max|ultra))?\b',fragment))
    return list(dict.fromkeys(keys))


def identity_status(wanted,actual):
    if not actual:
        return 'UNCERTAIN'
    if wanted[0]=='macbook' and actual[0]=='macbook':
        if any(expected and value and expected!=value for expected,value in zip(wanted[1:],actual[1:])):
            return 'MISMATCH'
        return 'UNCERTAIN' if any(expected and not value for expected,value in zip(wanted[1:],actual[1:])) else 'MATCH'
    return 'MATCH' if wanted==actual else 'MISMATCH'


def storage_values(candidate,attribute='storage_gb'):
    from .goal_listing_assessment import listing_claims
    claim = listing_claims(candidate).get(attribute)
    if claim:
        return sorted({e['value'] for e in claim['entries']})
    return []


def tokens(value):
    text = unicodedata.normalize('NFKC',value).casefold()
    text = re.sub(r'\bmark\s+(?=[ivx]+\b|\d)','',text)
    roman = {'ii':'2','iii':'3','iv':'4','v':'5','vi':'6','vii':'7','viii':'8','ix':'9','x':'10'}
    suffix = '|'.join(sorted(roman,key=len,reverse=True))
    text = re.sub(r'\b([a-z]*\d[a-z0-9]*)[ -]+(' + suffix + r')\b',lambda m:m[1]+roman[m[2]],text)
    text = re.sub(r'\b([a-z]*\d[a-z0-9]*?)(' + suffix + r')\b',lambda m:m[1]+roman[m[2]],text)
    text = re.sub(r'\b([a-z]{2,})[ -]+(\d{1,4})\b',r'\1\2',text)
    return re.findall(r'[a-z0-9]+',text)


def search_key(query):
    from .goal_conditions import parse_explicit
    from .spec_values import normalize
    from contracts.conditions import canonical_value
    text=normalize(query or '')
    rows,spans=parse_explicit(text,with_spans=True)
    identity=model_key(text)
    for start,end in sorted(spans,reverse=True):
        text=text[:start]+' '*(end-start)+text[end:]
    words=tokens(text)
    if identity:
        brands={'iphone':{'apple','iphone'},'pixel':{'google','pixel'},'galaxy':{'samsung','galaxy'},
            'macbook':{'apple','macbook','mac','book','air','pro'},'sony':{'sony','alpha'},'nikon':{'nikon'},'canon':{'canon','eos'},'fujifilm':{'fujifilm','fuji'}}
        remove=brands.get(identity[0],set())|{'mark'}
        family=identity[0]
        if family in ('iphone','pixel','galaxy'):
            remove|={identity[1],identity[2],family+identity[1],family+identity[1]+identity[2],*tokens(identity[2])}
        elif family in ('sony','nikon','canon','fujifilm'):
            base={'sony':'7'+identity[1],'nikon':'z'+identity[1],'canon':'r'+identity[1],'fujifilm':'x100'}[family]
            remove|={base,base+identity[2],*({'a'+base,'a'+base+identity[2],'alpha'+base,'alpha'+base+identity[2]} if family=='sony' else set())}
        elif family=='macbook':
            remove|={identity[2],identity[3],identity[3]+'inch',identity[4]}
        words=[w for w in words if w not in remove]
    conditions=sorted((r['attribute'],r['operator'],str(canonical_value(r['target'],r['attribute']))) for r in rows)
    return identity,tuple(words),tuple(conditions)


def scope(goal,candidate):
    item=(candidate.get('snapshot') or {}).get('item') or candidate.get('display_item') or {}
    if item.get('title'):
        candidate={**candidate,'title':item['title']}
    query = goal.get('search_query')
    if not query:
        return None
    if candidate.get('search_query') and search_key(candidate['search_query']) != search_key(query):
        return {'status':'MISMATCH','reason':'Found for a previous search phrase.','basis':'search_scope'}
    from .spec_values import normalize
    from .goal_conditions import parse_explicit,product_conditions
    normalized=normalize(query)
    _,spans=parse_explicit(normalized,with_spans=True)
    product=normalized
    for start,end in sorted(spans,reverse=True):
        product=product[:start]+' '*(end-start)+product[end:]
    primary=re.split(r'\b(?:with|including|plus|bundle)\b|含|带',product,maxsplit=1,flags=re.I)[0]
    desired = tokens(primary)
    title = tokens(candidate.get('title',''))
    summary = candidate.get('summary') or {}
    leaves = set(summary.get('leafCategoryIds') or [])
    categories = [c.get('categoryName','') for c in summary.get('categories',[]) if c.get('categoryId') in leaves]
    words = {'part','replacement','accessory','case','cover','cage','strap','protector','cable','adapter','charger','battery','bag','lens','frame','box','manual','screen','display'}
    singular = lambda t: t if t in words else {'batteries':'battery','accessories':'accessory','lenses':'lens'}.get(t,t[:-1] if t.endswith('s') else t)
    category_words = {singular(t) for c in categories for t in tokens(c)}
    if 'acc' in category_words:
        category_words.add('accessory')
    accessory = category_words & words
    requested_accessory = words & {singular(t) for t in desired}
    if accessory and not requested_accessory:
        named = (words - {'accessory'}) & {singular(t) for t in title}
        return {'status':'MISMATCH' if named else 'UNCERTAIN',
            'reason':'Accessory category needs review: ' + ', '.join(categories),'basis':'ebay_category'}
    if not requested_accessory and re.search(r'\b(?:box\s+only|empty\s+box|packaging\s+only|parts?\s+only)\b|仅包装|仅空盒',candidate.get('title',''),re.I):
        return {'status':'MISMATCH','reason':'This listing offers packaging or parts rather than the requested product.','basis':'offered_product'}
    if not requested_accessory and re.search(r'\b(?:case|cover|protector|charger|cable)\s*$',candidate.get('title',''),re.I) and not re.search(r'\bwith\b',candidate.get('title',''),re.I):
        return {'status':'MISMATCH','reason':'This listing offers an accessory rather than the requested product.','basis':'offered_product'}
    offered_title=candidate.get('title','')
    if not requested_accessory:
        parts=r'case|cover|protector|charger|cable|screen|display|battery|cage|strap|adapter|frame|manual'
        damaged=re.search(r'\b(?:dummy|replica|parts?\s+or\s+repair|for\s+parts?|non[- ]?working)\b',offered_title,re.I)
        component=re.search(r'\b(?:'+parts+r')\s*[.!]?$',offered_title,re.I)
        bundled=component and re.search(r'\b(?:with|includes?|bundle)\b',offered_title[:component.start()],re.I)
        if damaged or component and not bundled:
            return {'status':'MISMATCH','reason':'The offered item is a component, display dummy or repair item rather than the requested device.','basis':'offered_product'}
    wanted=model_key(query)
    identity_uncertain=None
    if wanted and not requested_accessory:
        if len(model_keys(query))>1:
            return {'status':'UNCERTAIN','reason':'Choose one exact model and variant before relying on this search.','basis':'model_identity'}
        title_model=model_key(candidate.get('title',''))
        from .goal_candidates import advertised
        claimed_text=str(advertised(candidate).get('model') or '')
        claimed=model_key(claimed_text)
        if len(model_keys(claimed_text))>1:
            return {'status':'UNCERTAIN','reason':'The listing model identifies multiple variants; confirm the exact offered unit.','basis':'model_conflict'}
        selected=candidate.get('item_id','').split('|')[-1] not in ('','0')
        if len(model_keys(offered_title))>1:
            if not selected or not claimed:
                return {'status':'UNCERTAIN','reason':'Select or confirm the exact offered model and variant.','basis':'model_identity'}
            title_model=None
        if claimed and title_model and (identity_status(claimed,title_model)=='MISMATCH' or identity_status(title_model,claimed)=='MISMATCH'):
            identity_uncertain={'status':'UNCERTAIN','reason':'The title and selected listing model conflict.','basis':'model_conflict'}
        else:
            actual=claimed or title_model
            if claimed and title_model and claimed[0]=='macbook' and title_model[0]=='macbook':
                actual=tuple(a or b for a,b in zip(claimed,title_model))
            if actual and actual[0]=='macbook':
                processor=advertised(candidate).get('cpu_model')
                if processor and not actual[2]:
                    actual=model_key('MacBook '+actual[1]+' '+str(processor)) or actual
            if identity_status(wanted,actual)=='MISMATCH':
                return {'status':'MISMATCH','reason':'Different model or variant from your requested product.','basis':'model_identity'}
            if identity_status(wanted,actual)=='UNCERTAIN':
                identity_uncertain={'status':'UNCERTAIN','reason':'Confirm the exact model and variant.','basis':'model_identity'}
    model_query=product
    models = [t for t in tokens(model_query) if re.search('[a-z]',t) and re.search('[0-9]',t)]
    before_for = re.split(r'\bfor\b',candidate.get('title',''),maxsplit=1,flags=re.I)
    if len(before_for)==2 and models and not requested_accessory:
        prefix = set(tokens(before_for[0]))
        if not any({m,re.sub(r'^[a-z]+(?=\d)','',m)} & prefix for m in models):
            return {'status':'MISMATCH','reason':'The title offers a compatible accessory for the requested model.','basis':'title_compatibility'}
    for model in [] if wanted else models:
        variants = {model,re.sub(r'^[a-z]+(?=\d)','',model)}
        if variants & set(title):
            continue
        bases = {re.sub(r'\d+$','',v) for v in variants}
        related = [t for t in title if t in bases or any(re.fullmatch(re.escape(base)+r'\d+',t) for base in bases if base)]
        if related:
            return {'status':'MISMATCH','reason':'The listed model differs from your search phrase.','basis':'title_model_token'}
        return {'status':'UNCERTAIN','reason':'Confirm the exact model; the title does not establish the requested model.','basis':'title_model_token'}
    from contracts.conditions import matches
    requirements=(goal.get('intent') or {}).get('requirements',goal.get('requirements',[]))
    for row in [*requirements,*product_conditions(query)]:
        if row['attribute'] in ('cpu_model','lens_mount','lens_included','condition'):
            from .goal_listing_assessment import listing_claims
            claim=listing_claims(candidate).get(row['attribute'],{})
            if claim.get('state')=='CONFLICT' or claim.get('value') is None:
                return {'status':'UNCERTAIN','reason':'Confirm the requested '+row['attribute'].replace('_',' ')+'.','basis':'configuration'}
            if matches(claim['value'],row) is False:
                return {'status':'MISMATCH','reason':'The listed '+row['attribute'].replace('_',' ')+' does not match your condition.','basis':'configuration'}
            continue
        if not row['attribute'].endswith('_gb'):
            continue
        values=storage_values(candidate,row['attribute'])
        label={'storage_gb':'storage','memory_gb':'RAM','video_memory_gb':'graphics memory'}.get(row['attribute'],'capacity')
        outcomes=[matches(value,row) for value in values]
        if values and all(v is False for v in outcomes):
            return {'status':'MISMATCH','reason':'Listed '+label+' does not match your current condition.','basis':'configuration'}
        if len(values)!=1:
            return {'status':'UNCERTAIN','reason':'Select or confirm a matching '+label+' variant and its exact price.','basis':'configuration'}
    return identity_uncertain or {'status':'MATCH','reason':'Returned for your search phrase; condition still needs investigation.','basis':'search_result'}
