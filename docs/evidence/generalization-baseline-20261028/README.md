# Historical generalization baseline

These are byte-for-byte copies of the six controlled DeepSeek baseline reports
from `test/output/deepseek-generalization-20261028/`. The original truncated wire
response for g01 is included because the offline replay needs it. Checksums and
provenance are in [source-hashes.json](source-hashes.json). The scenarios and gold
remain in [the frozen suite](../../../test/fixtures/generalization/v1/manifest.json).

All six historical scores remain failures. In particular, g01 received an
incomplete model response. Archiving these files does not turn them into passing
results, new model calls, or real marketplace Recall/Precision acceptance.

`check_generalization_retest.py` reads this archive before reserving a request.
`replay_generalization_repair.py` also reads it, rather than another developer's
ignored output directory. The unit suite mocks provider completions and uses a
temporary request ledger; it never resumes or spends this historical campaign.

Mutable provider-budget databases, credentials and live runtime databases are
deliberately excluded. Continuing a paid campaign requires its original ledger
and explicit scope through the normal runtime handoff, not a fresh Git clone.
