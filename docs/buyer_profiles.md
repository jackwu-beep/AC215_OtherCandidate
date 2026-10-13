# Phase 1 buyer profiles

The API supports reusable, versioned shopping preferences independently of
the existing seller tracker. The original Streamlit interface and evidence
planner are unchanged. This phase provides storage and validation, not candidate
matching, filtering, ranking, or revised evidence decisions.

## Requirements

`BuyerProfileRequirements` uses `schema_version: "2.0"`. Each of the six fields
is an object with `importance: "required" | "preferred" | "unused"` and a typed
`target`. Unused criteria normalize to `{ "importance": "unused", "target": null }`.
Omitted or null criteria also normalize to that explicit unused object.
An unused criterion may retain a prior
target in an imported fixture; it is explicitly discarded and cannot become a
requirement. Omitted fields are unused, without hidden hard requirements.

| Field | Target | Meaning for future assessment |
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

Use the isolated API at `http://localhost:18000/docs` to review and try endpoints.
The original API at port 8000 remains on its previous image.

| Method and route | Behavior |
| --- | --- |
| `POST /buyer-profiles` | Create `{name, requirements}`, return profile revision 1 |
| `GET /buyer-profiles` | List latest profile revisions, newest first |
| `GET /buyer-profiles/{profile_id}` | Get latest revision |
| `GET /buyer-profiles/{profile_id}/history` | Get immutable revisions, oldest first |
| `GET /buyer-profiles/{profile_id}/revisions/{revision}` | Get a specific revision |
| `PUT /buyer-profiles/{profile_id}` | Replace name and requirements with `event_id` and `expected_revision` |
| `POST /trackers/{tracker_id}/buyer-profile` | Pin or explicitly detach a profile without changing assessment |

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
    "applied_to_assessment": false
  }
}
```

The nested `profile` actually contains the complete persisted profile, including
requirements and timestamps; the example abbreviates it. Multiple trackers can
reuse the same revision. Later profile edits do not alter those pinned snapshots.

To attach or change a profile on an existing tracker, send `event_id`,
`expected_revision`, `profile_id`, and `profile_revision` to the link endpoint.
To detach, explicitly send both profile fields as null. Every link event uses
the existing tracker concurrency, replay and revision-history mechanisms.
Tracker replay retains its existing behavior of returning the latest tracker.
Goals, evidence, questions, listing snapshot and assessment stay unchanged.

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

The following Docker commands are specific to this machine's existing Phase 0
and Phase 1 setup. The helper scripts and overrides are deliberately Git-ignored
and are unavailable in a fresh clone.

The ignored Phase 1 runner layers API source/contract mounts over the existing
isolated Docker configuration, reusing installed dependencies and separate test
volumes. It does not rebuild or restart the original application.

```bash
python3 data/cache/phase1/manage.py prepare
python3 data/cache/phase1/manage.py start
python3 data/cache/phase1/manage.py tests test.test_buyer_profiles test.test_agent test.test_contracts test.test_vision_data
python3 data/cache/phase1/manage.py tests test.test_buyer_profile_schemas --service app
python3 data/cache/phase1/manage.py schemas
python3 data/cache/phase1/manage.py checks
```

After an approved API source edit, `python3 data/cache/phase1/manage.py refresh`
reloads only the isolated API and verifies its saved profile history and links.

Reports are saved under ignored `test/output/phase1/`. Keep both local Compose
files when starting the isolated stack so it continues using the updated API.
Phase 0's strict unchanged-source audit is retained; Phase 1 uses its own audit
allowing only the reviewed Phase 1 source changes. Phase 2 requires approval.
