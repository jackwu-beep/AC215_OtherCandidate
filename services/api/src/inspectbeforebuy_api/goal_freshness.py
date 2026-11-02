from datetime import datetime


def deadline_policy(goal, clock):
    deadline = goal.get('deadline_at')
    if not deadline:
        return None
    timestamp = datetime.fromisoformat(deadline.replace('Z', '+00:00')).timestamp()
    if timestamp - clock <= 3600:
        return None
    available = max(0, goal['limits']['candidate_details'] - goal.get('detail_count', 0))
    reserve = min(3, goal['limits']['investigations'], goal['limits']['candidate_details'] // 4, available)
    return {'mode': 'decision_window', 'reserved_reads': reserve, 'refresh_at': timestamp - 1800}


def discovery_limit(goal):
    reserve = (goal.get('freshness_policy') or {}).get('reserved_reads', 0)
    return max(0, goal['limits']['candidate_details'] - reserve)


def refresh_due(goal, clock):
    policy = goal.get('freshness_policy') or {}
    return policy.get('mode') != 'decision_window' or clock >= policy['refresh_at']


def reviewed_option(goal, candidate):
    result = candidate.get('result') or {}
    return (candidate.get('result_fresh') and not candidate.get('result_invalidated')
        and candidate['requirements_revision'] == goal['requirements_revision']
        and result.get('suitability') == 'SUITABLE' and result.get('coverage_reviewed'))
