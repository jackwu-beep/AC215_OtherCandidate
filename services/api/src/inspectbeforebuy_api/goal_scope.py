import re
import unicodedata


def model_key(value):
    text=unicodedata.normalize('NFKC',value).casefold()
    families=[('iphone',r'i\s*phone\s*(\d+)\s*(pro\s*max|pro|plus|mini|max)?'),
        ('pixel',r'pixel\s*(\d+)\s*(pro\s*xl|pro|xl|a)?'),
        ('galaxy',r'galaxy\s*(s\s*\d+)\s*(ultra|plus|fe)?')]
    for family,pattern in families:
        match=re.search(pattern,text)
        if match:
            return family,re.sub(r'\s+','',match[1]),re.sub(r'\s+','',match[2] or '')
    return None


def storage_values(candidate,attribute='storage_gb'):
    from .goal_listing_assessment import listing_claims
    claim = listing_claims(candidate).get(attribute)
    if claim:
        return sorted({e['value'] for e in claim['entries']})
    text=candidate.get('title','')
    values=set()
    for m in re.finditer(r'(\d+(?:\.\d+)?)\s*(GB|TB)\b',text,re.I):
        before=text[:m.start()]
        prefix=re.search(r'(?:RAM|memory|内存)\s*$',before,re.I) and not re.search(r'\d+\s*GB\s*(?:RAM|memory|内存)\s*$',before,re.I)
        ram=bool(prefix or re.match(r'\s*(?:RAM|memory|内存)\b',text[m.end():],re.I))
        if ram==(attribute=='memory_gb'):
            values.add(float(m[1])*(1024 if m[2].casefold()=='tb' else 1))
    for m in re.finditer(r'((?:\d+\s*[/|]\s*)+\d+)\s*GB\b',text,re.I):
        if attribute=='storage_gb':
            values.update(float(v) for v in re.findall(r'\d+',m[1]))
    return sorted(values)


def tokens(value):
    text = unicodedata.normalize('NFKC',value).casefold()
    roman = {'ii':'2','iii':'3','iv':'4','v':'5','vi':'6','vii':'7','viii':'8','ix':'9','x':'10'}
    suffix = '|'.join(sorted(roman,key=len,reverse=True))
    text = re.sub(r'\b([a-z]*\d[a-z0-9]*)[ -]+(' + suffix + r')\b',lambda m:m[1]+roman[m[2]],text)
    text = re.sub(r'\b([a-z]*\d[a-z0-9]*?)(' + suffix + r')\b',lambda m:m[1]+roman[m[2]],text)
    text = re.sub(r'\b([a-z]{2,})[ -]+(\d{1,4})\b',r'\1\2',text)
    return re.findall(r'[a-z0-9]+',text)


def scope(goal,candidate):
    query = goal.get('search_query')
    if not query:
        return None
    if candidate.get('search_query') and candidate['search_query'].casefold() != query.casefold():
        return {'status':'MISMATCH','reason':'Found for a previous search phrase.','basis':'search_scope'}
    desired = tokens(query)
    title = tokens(candidate.get('title',''))
    summary = candidate.get('summary') or {}
    leaves = set(summary.get('leafCategoryIds') or [])
    categories = [c.get('categoryName','') for c in summary.get('categories',[]) if c.get('categoryId') in leaves]
    words = {'part','replacement','accessory','case','cover','cage','strap','protector','cable','adapter','charger','battery','bag','lens','frame','box','manual','screen','display'}
    singular = lambda t: {'batteries':'battery','accessories':'accessory','lenses':'lens'}.get(t,t[:-1] if t.endswith('s') else t)
    category_words = {singular(t) for c in categories for t in tokens(c)}
    if 'acc' in category_words:
        category_words.add('accessory')
    accessory = category_words & words
    requested_accessory = words & {singular(t) for t in desired}
    if accessory and not requested_accessory:
        named = (words - {'accessory'}) & {singular(t) for t in title}
        return {'status':'MISMATCH' if named else 'UNCERTAIN',
            'reason':'Accessory category needs review: ' + ', '.join(categories),'basis':'ebay_category'}
    wanted=model_key(query)
    identity_uncertain=None
    if wanted and not requested_accessory:
        title_model=model_key(candidate.get('title',''))
        from .goal_candidates import advertised
        claimed=model_key(str(advertised(candidate).get('model') or ''))
        if claimed and title_model and claimed!=title_model:
            identity_uncertain={'status':'UNCERTAIN','reason':'The title and selected listing model conflict.','basis':'model_conflict'}
        elif (claimed or title_model) and (claimed or title_model)!=wanted:
            return {'status':'MISMATCH','reason':'Different model or variant from your requested product.','basis':'model_identity'}
        elif not (claimed or title_model):
            identity_uncertain={'status':'UNCERTAIN','reason':'Confirm the exact model and variant.','basis':'model_identity'}
    models = [t for t in desired if re.search('[a-z]',t) and re.search('[0-9]',t)]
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
    for row in (goal.get('intent') or {}).get('requirements',goal.get('requirements',[])):
        if row['attribute'] not in ('storage_gb','memory_gb'):
            continue
        values=storage_values(candidate,row['attribute'])
        label='storage' if row['attribute']=='storage_gb' else 'RAM'
        outcomes=[matches(value,row) for value in values]
        if values and all(v is False for v in outcomes):
            return {'status':'MISMATCH','reason':'Listed '+label+' does not match your current condition.','basis':'configuration'}
        if len(values)!=1:
            return {'status':'UNCERTAIN','reason':'Select or confirm a matching '+label+' variant and its exact price.','basis':'configuration'}
    return identity_uncertain or {'status':'MATCH','reason':'Returned for your search phrase; condition still needs investigation.','basis':'search_result'}
