def cache_fields(usage):
    usage = usage if isinstance(usage, dict) else {}
    hits = []
    if 'prompt_cache_hit_tokens' in usage:
        hits.append(usage['prompt_cache_hit_tokens'])
    if usage.get('cache_usage_status') == 'reported' and 'cache_hit_tokens' in usage:
        hits.append(usage['cache_hit_tokens'])
    details = usage.get('prompt_tokens_details')
    if isinstance(details, dict) and 'cached_tokens' in details:
        hits.append(details['cached_tokens'])
    google = (usage.get('extra_properties') or {}).get('google') if isinstance(usage.get('extra_properties'), dict) else None
    for metadata in (usage.get('provider_usage_metadata'), google):
        if isinstance(metadata, dict) and 'cachedContentTokenCount' in metadata:
            hits.append(metadata['cachedContentTokenCount'])
    status = 'unreported'
    hit = miss = None
    if hits:
        total = usage.get('prompt_tokens')
        valid = (type(total) is int and total >= 0 and all(type(value) is int and 0 <= value <= total for value in hits)
            and len(set(hits)) == 1)
        if valid:
            hit, miss = hits[0], total - hits[0]
            if 'prompt_cache_miss_tokens' in usage:
                valid = type(usage['prompt_cache_miss_tokens']) is int and usage['prompt_cache_miss_tokens'] == miss
        status = 'reported' if valid else 'invalid'
        if not valid:
            hit = miss = None
    return {'cache_usage_status': status, 'cache_hit_tokens': hit, 'cache_miss_tokens': miss}
