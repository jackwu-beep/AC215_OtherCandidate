"""Immutable requirement references for saved previews and inspection runs."""
import copy


def requirement_reference(profile_snapshot=None, goals=None, context=None):
    profile = profile_snapshot.get('profile') if profile_snapshot else None
    return copy.deepcopy({'version':1,
        'mode':'buyer_profile' if profile else 'manual' if goals is not None else 'unassigned',
        'profile':profile, 'goals':goals or {}, 'context':context or {}})
