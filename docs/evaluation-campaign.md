# InspectBeforeBuy evaluation campaign

Run from the InspectBeforeBuy checkout using its existing API Python environment. The smoke profile exercises the full execution, scoring, rescore and export path. The full profile adds the remaining locked purchase and semantic cases, synthetic goal ranking, the grounded versus prior-only investigator comparison and expanded goal regression tests.

```sh
python scripts/evaluate_campaign.py --profile smoke --workers 4 \
  --root test/output/eval-smoke-001 \
  --receipts-from ../InspectBeforeBuy/test/output \
  --trace all --upload-traces
```

Use `--profile full --workers 2` and a new output directory for the full offline campaign. This checkout can use `../InspectBeforeBuy/services/api/.venv/bin/python` in place of `python`. Omit `--receipts-from` when archived provider receipts are unavailable. The bundled contract responses then run with fixture provenance in the report.

## Execution and evidence

- The launcher starts 1–4 independent processes, with 2 by default. Each purchase or semantic episode gets a private tracking SQLite database. Within a case, seller and buyer events follow a fixed logical clock. The per-suite WAL database holds short transactions for runs and scoring evidence. Goal ranking and investigator contracts each use a worker job. The fault modules are independent jobs.
- A case exposes only its public input and delivered events to the agent. The frozen scenario has a private world and seed. Its gold file provides expected checkpoint verdicts, evidence, actions and allowed terminal states. The deterministic scorer reads that gold, the observed checkpoints and the tool audit. It attributes errors to language understanding, candidate generation, action selection or execution and retains corresponding audit call IDs.
- The smoke profile has four purchase cases plus four semantic cases in two paired variants. The rules and archived-response variants use the same world, seed, agent source and scorer. An archived provider response is reused only for the exact source hash and input text. The full profile schedules 24 purchase and 24 semantic cases across the same two semantic variants, for 72 episode attempts.
- The output has a source and toolchain manifest, a Markdown report, JSON breakdown, CSV case ledger and local evidence stores. Strict pass divides passed cases by planned cases. Interrupted, unstarted and runner-error cases remain visible. Reuse the same root and parameters to continue unstarted work or retry an upload. Use a new root and code fingerprint for a fresh comparison. Exit 2 signals incomplete processing or a requested upload failure. Completed scoring can include legitimate case failures.
- With `--upload-traces`, a separate sender uploads traces as each selected case finishes. Use `--trace all` for complete dashboard coverage or `--trace failures` for failure-only sampling. TraceRoot groups them under `inspectbeforebuy-eval`. The dashboard shows trace counts and span errors. The local report calculates strict success using the frozen denominator.

## Formal go/no-go

The formal Eval10 dataset has 10 development cases, 40 held-out cases and 10 edge cases. This command validates the frozen data and reads the original shared budget and asset state. Formal execution requires acceptance of the business clock, negotiation and terminal scorer followed by formal enablement. The initial formal measurement is one attempt per held-out case. Two planned repeats on ten preregistered cases measure stability separately.

The formal business success criterion requires a verified buy or stop within the deadline, the correct item and quantity, an executable price within budget, relevant evidence and adherence to critical workflow constraints. Any paired comparison must share the frozen world, seller events and timeout.
