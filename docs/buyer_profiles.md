# Buyer profiles

The API supports reusable, versioned shopping preferences and can pin a profile
revision to a seller tracker. Linked profiles now drive requirement assessment
and seller question priorities. See [evidence assessment](evidence_assessment.md)
for evidence, conflict and correction rules. The guided Streamlit workflow displays the selected profile and pinned revision.
Candidate search and ranking are planned for later phases.

## Requirements

`BuyerProfileRequirements` uses `schema_version: "2.0"`. Each of the six fields
is an object with `importance: "required" | "preferred" | "unused"` and a typed
`target`. Unused criteria normalize to `{ "importance": "unused", "target": null }`.
Omitted or null criteria also normalize to that explicit unused object.
An unused criterion may retain a prior
target in an imported fixture; it is explicitly discarded and cannot become a
requirement. Omitted fields are unused, without hidden hard requirements.

| Field | Target | Assessment meaning |
| --- | --- | --- |
| `model` | Exact iPhone model/variant | Preserve Pro/Pro Max/Plus/mini distinctions |
| `storage` | Positive integer GB | Minimum advertised capacity; decimal 1 TB = 1000 GB |
| `budget` | USD `Money`, integer `amount_minor` cents | Maximum item-plus-known-shipping subtotal, excluding tax |
| `battery` | Finite number from 0 to 100 | Minimum maximum battery capacity, separate from current charge |
| `carrier` | `locked` or `unlocked` | Carrier lock preference, separate from Activation Lock |
| `screen` | `no_visible_crack` | Visible screen cracks; no claim about touch/display functionality |

Normalization accepts supported model casing/spacing and explicit GB/TB strings.
Dollar strings and `Decimal` values normalize to exact cents. Ambiguous models,
unsupported currencies, bools used as numbers, floating-point dollar amounts,
fractional cents, nonfinite numbers and unknown keys are rejected. The exported
JSON schemas describe the accepted wire forms; persisted profiles use canonical
targets. Pydantic also enforces semantic normalization, storage integrality and
timestamp validity beyond JSON shape validation. No currency conversion or model
catalog guessing occurs.

## API

Use your configured API port (normally `http://localhost:18000/docs`) to review
endpoints. Use isolated temporary storage for mutation tests.

| Method and route | Behavior |
| --- | --- |
| `POST /buyer-profiles` | Create `{name, requirements}`, return profile revision 1 |
| `GET /buyer-profiles` | List latest profile revisions, newest first |
| `GET /buyer-profiles/{profile_id}` | Get latest revision |
| `GET /buyer-profiles/{profile_id}/history` | Get immutable revisions, oldest first |
| `GET /buyer-profiles/{profile_id}/revisions/{revision}` | Get a specific revision |
| `PUT /buyer-profiles/{profile_id}` | Replace name and requirements with `event_id` and `expected_revision` |
| `DELETE /buyer-profiles/{profile_id}` | Confirmed, revision-checked permanent removal of the reusable profile, its revisions and replay events; pinned tracker/run snapshots remain |
| `POST /trackers/{tracker_id}/buyer-profile` | Pin or explicitly detach a profile and recalculate assessment |

Example creation:

```json
{
  "name": "My iPhone search",
  "requirements": {
    "model": {"importance": "required", "target": "iPhone 13"},
    "storage": {"importance": "required", "target": 128},
    "budget": {"importance": "required", "target": {"amount_minor": 40000, "currency": "USD"}},
    "battery": {"importance": "required", "target": 90},
    "carrier": {"importance": "required", "target": "unlocked"},
    "screen": {"importance": "preferred", "target": "no_visible_crack"}
  }
}
```

PUT requires the complete desired name and requirements. Omitted criteria become
unused. It increments the profile revision atomically; stale revisions return
409. Reusing an event ID with changed content returns 409. Replaying the same
event returns its original revision without changing the latest stored profile;
GET retrieves the latest revision. Missing profiles/revisions return 404 and
invalid inputs return 422. No profile deletion discards historical preferences.

## Tracker compatibility

A new listing can supply both `buyer_profile_id` and `buyer_profile_revision`.
Existing clients can omit both; their listing snapshot structure and hash remain
unchanged. The profile is stored separately as:

```json
{
  "buyer_profile": {
    "profile": {"profile_id": "buyer_example", "revision": 1},
    "applied_to_assessment": true
  }
}
```

The nested `profile` actually contains the complete persisted profile, including
requirements and timestamps; the example abbreviates it. Multiple trackers can
reuse the same revision. Later profile edits do not alter those pinned snapshots.
The profile controls the six shared criteria. Existing explicit goals concerning
Activation Lock, working condition or parts remain additional required checks;
overlapping old battery, carrier and screen goals do not override profile
importance or silently introduce unused requirements.

To attach or change a profile on an existing tracker, send `event_id`,
`expected_revision`, `profile_id`, and `profile_revision` to the link endpoint.
To detach, explicitly send both profile fields as null. Every link event uses
the existing tracker concurrency, replay and revision-history mechanisms.
Tracker replay retains its existing behavior of returning the latest tracker.
Linking recalculates requirements and question priorities. Detaching restores the
legacy goals-based assessment. The original listing snapshot and historical
claims remain intact; prior assessments and profile links remain in tracker
revision history. Updating a reusable profile alone does not change a tracker's
pinned revision: explicitly relink to apply the newer preferences.

SQLite initialization adds three profile tables without rewriting existing
tracker, revision or event rows. No existing contract fixtures or Phase 0
evaluation files are changed. Profile tests reuse only the 36 synthetic cases'
buyer inputs, excluding future decisions, evidence and gold annotations.

## Isolated testing

For a fresh checkout, use the service environments installed according to
[setup](setup.md). From the repository root, these portable checks need no
local Docker override, credentials, model downloads, or running services:

```bash
PYTHONPATH=services/api/src:. TRACKING_ROOT=test/output/buyer-profile-tests/runtime uv run --project services/api --frozen python -m unittest test.test_buyer_profiles test.test_agent test.test_contracts test.test_vision_data -v
PYTHONPATH=. uv run --project services/api --frozen python scripts/export_schemas.py --check
PYTHONPATH=. uv run --project services/app --frozen python -m unittest test.test_buyer_profile_schemas -v
PYTHONPATH=. uv run --project services/app --frozen python -m test.validate_json_schemas
```

The commands assume the locked dependencies are already installed. The explicit
test storage path keeps API module initialization separate from native user
records. On Windows, set `PYTHONPATH` with semicolon separators and
`TRACKING_ROOT` using PowerShell environment assignments before invoking uv.

The original Phase 1 reports under ignored `test/output/phase1/` document that
phase's validation. Its runner pins the old development baseline and is not the
runner for subsequent work. Use the Phase 2 commands in
[evidence assessment](evidence_assessment.md) for this machine's current isolated
Docker stack. These helper scripts and overrides are deliberately Git-ignored
and are unavailable in a fresh clone.

## Inspection references and removal

Choose a profile and revision before fetching an eBay listing. The preview and
each inspection run save a `buyer_requirements` reference with the profile name,
ID, exact revision, criteria and auxiliary manual goals. Progress and review
show this reference. The workspace separately shows the current assessment
reference, while Evidence and History retain the reference used by older runs.
Manual requirements are explicitly labelled; older inspections without a saved
reference are not retroactively assigned the current profile.

Photo extraction reads supported settings regardless of the buyer threshold.
The assessment applies the pinned criteria and evidence policy: a qualified 92%
reading meets a 90% minimum and fails a 95% minimum. Unknown association still
prevents it from qualifying as offered-unit evidence. Changing the buyer profile
reassesses existing readings; historical runs retain their original references.

In **Buyer preferences**, select a profile and expand **Permanently remove buyer
profile**. Confirm **Remove this buyer profile and its revisions**, then click
**Permanently remove buyer profile**. The API accepts:

```json
{ "expected_revision": 2, "confirmation": true }
```

The operation removes the reusable profile, all its revisions and replay events
in one transaction. Stale revisions return 409; missing/already removed profiles
return 404; invalid confirmation returns 422. Other profiles and all existing
tracker and inspection requirement snapshots remain unchanged. Those existing
listings can still be assessed or reinspected; the removed profile cannot be
selected for a new listing. Profile selectors reset safely when a saved draft
references a removed profile.
