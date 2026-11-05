from .goal_candidates import advertised, priority, snapshot_total


def uncertain_value(goal, candidate):
    from .goal_review import risk_priority
    if risk_priority(candidate):
        return False
    key, _, _ = priority(goal, candidate)
    if key[0] or key[1]:
        return False
    facts = advertised(candidate)
    required = {r['attribute'] for r in (goal.get('intent') or {}).get('requirements', goal.get('requirements', []))}
    desired = {r['attribute'] for r in goal.get('value_priorities', [])}
    if 'storage_gb' in required | desired and facts.get('storage_gb') is None:
        return True
    return snapshot_total(candidate.get('snapshot') or {}) is None and bool(facts.get('item_price'))


def allocate(goal, ready, all_candidates, slots, capacity):
    from .goal_review import risk_priority
    promising = any((c.get('admitted') or c.get('case_id')) and not risk_priority(c)
        and c.get('status') not in ('REJECTED', 'UNAVAILABLE', 'OUT_OF_SCOPE')
        and (c.get('result') or {}).get('suitability') != 'UNSUITABLE'
        and (c.get('user_feedback') or {}).get('decision') != 'reject' for c in all_candidates)
    clean_ready = any(not risk_priority(c) for c in ready)
    ready = [c for c in ready if not risk_priority(c) or not (promising or clean_ready) or (c.get('user_feedback') or {}).get('decision') == 'deeper']
    ready = sorted(ready, key=lambda c: (not ((c.get('user_feedback') or {}).get('decision') == 'deeper'), tuple(c.get('priority') or priority(goal, c)[0])))
    existing = [c for c in ready if c.get('admitted') or c.get('case_id')]
    fresh = [c for c in ready if not c.get('admitted') and not c.get('case_id')]
    chosen = [(c, 'resume_existing_case') for c in existing[:capacity]]
    count = min(slots, max(0, capacity - len(chosen)))
    selected = fresh[:count]
    explored = any(c.get('allocation_reason') == 'bounded_exploration' for c in all_candidates)
    if count and goal['limits']['investigations'] >= 2 and not explored and not any(uncertain_value(goal, c) for c in selected):
        exploratory = next((c for c in fresh[count:] if uncertain_value(goal, c)), None)
        if exploratory and (count >= 2 or slots == 1):
            selected[-1] = exploratory
    for candidate in selected:
        reason = 'bounded_exploration' if not explored and uncertain_value(goal, candidate) else 'highest_supported_priority'
        explored = explored or reason == 'bounded_exploration'
        chosen.append((candidate, reason))
    return chosen
