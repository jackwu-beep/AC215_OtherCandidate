# MS5 local rehearsal, December 12 ET

These receipts came from a working tree based on `af9170a` with the candidate
pipeline under development. The revision identifies the base checkout. Subsequent
changes include a fresh head for changed splits, a database startup wait and a GKE
version check. Use CI for the exact submitted revision.

- [Training receipt](release.json) and [evaluation](evaluation.json). The original
  split selected round 4 and threshold 0.5. Validation macro F1 was 0.9820, crack
  recall 36/37 and coverage 59/59. The reused test split scored 56/58.
- [Playwright and HTTP](summary.json). All six tests passed in an isolated Compose
  project, including image inference, ownership, dependency failure and restart.
- [Kubernetes](kubernetes.json). Six local arm64 deployments on kind with real
  service probes and Vision replica changes 1 → 2 → 1. The log uses UTC.
  This measures readiness only. It provides no GKE, public URL or throughput claim.
