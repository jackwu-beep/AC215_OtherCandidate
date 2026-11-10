# Capacity synchronization and idle refresh repair

Local working-tree verification on 2026-11-09. These changes have not been pushed, submitted as a PR, or deployed. Production acceptance is still pending.

## Capacity

The existing production goal has `iphone 15pro 512g` as its product phrase, but its saved conditions contain only battery health and carrier unlock. The earlier parser repair did not cover this legacy goal or the separate product field.

Product storage and RAM now participate in scope checks even when an older goal lacks the corresponding saved condition. A 128GB listing cannot remain visible in the 512GB shortlist or remain recommended. Reading the goal preserves its saved conditions, revision, history and analysis allowance. The header shows the capacity from the product phrase. Editing the goal seeds the missing condition; saving uses the existing revision and invalidation workflow.

New-purchase analysis includes the separate search phrase. Preview and specification updates reject conflicting product and condition values. Changing product capacity refreshes its control without losing an unsaved battery edit. Multiple capacities do not silently become the last value. Multi-variant listings require the exact selected variant; conflicting listing capacities remain uncertain.

Actual local response: [capacity-verification.json](capacity-verification.json). The simulated legacy goal still has no saved storage condition: two 128GB items are hidden, two 512GB items remain candidates, and two multi-capacity items require confirmation.

![Legacy goal edit seeds 512GB](legacy-edit-storage.png)

## Idle refresh

The previous refresh fingerprint included case revisions and listing-read receipts. Changing these bookkeeping values could trigger a full application rerun despite unchanged card content. Those values are now excluded; evidence, item contents, images, price, eligibility, errors and work status still trigger updates. Card content stays opaque during Streamlit stale rendering; actual disabled controls and status labels retain their behavior.

The controlled browser reproduction used real Streamlit 1.65.0 and simulated API responses. A local proxy delayed requests by 650 ms, delivery after a new-session message by 650 ms, and the first content update by 1,100 ms. This exposes the rerender waiting period. It is a local reproduction, not a capture of production API responses.

| Scenario | Observed interval | Card fade samples | Result |
| --- | ---: | ---: | --- |
| Previous UI, changing bookkeeping only | 12.35 s | 164 / 2,200 | Reproduced grey cards |
| Fixed UI, changing bookkeeping only | 13.31 s | 0 / 2,300 | No stale cards; images stayed loaded |
| Fixed UI, actual displayed status changes | 15.06 s | 0 / 2,700 | Status changed; card opacity stayed 1; images stayed loaded |

These are sampled DOM observations, not video frame counts or latency benchmarks. The final scenario observed 161 stale-render samples while the cards remained opaque. It verified both `Evidence needed` and `Analysis needs attention`, so the repair does not freeze visible state.

Measurements: [browser-verification.json](browser-verification.json).

Before:

![Previous UI fades during idle refresh](before-idle-grey.png)

After, during a visible update:

![Fixed cards remain opaque during refresh](after-visible-update.png)

## Automated verification

- 149 API and workflow regression tests passed with isolated local PostgreSQL enabled, zero skipped
- 43 app tests passed, zero skipped
- Final 48-test capacity, input, workspace and shopping-control rerun passed after the last multi-capacity edit repair, zero skipped
- Existing seller-message recovery, question limit, handoff, freshness and review tests passed
- `git diff --check` passed

The new cases are in `test/test_goal_capacity_sync.py` and are included in the existing PR test workflow. No workflow was triggered remotely during this repair.

Run the focused checks from the repository root with the API environment containing the app test dependencies:

```sh
PYTHONPATH=services/api/src:services/app/src:. IBB_ENV_FILE=/dev/null \
  services/api/.venv/bin/python -m unittest \
  test.test_goal_capacity_sync test.test_goal_input \
  test.test_goal_workspace_interaction test.test_goal_shopping_controls

PYTHONPATH=services/app/src \
  services/app/.venv/bin/python -m unittest discover -s services/app/tests
```

The browser fixture used synthetic listings and model responses. No production goal was edited and no seller message was sent.
