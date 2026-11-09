# Vision PR integration review

[PR #7](https://github.com/jackwu-beep/AC215_OtherCandidate/pull/7) was open and absent from both `milestone3` and `main` when reviewed on November 9. It contains W&B tracking, experiment artifacts and screenshots, reviewed dataset expansion, fine-tuning, grayscale preprocessing and registered Vision response identities. The original contributor commits and evidence are retained. [PR #9](https://github.com/jackwu-beep/AC215_OtherCandidate/pull/9) supplies the seller-message, storage and UI fixes.

## Integration changes

- Resolve the README conflict by retaining both the Vision contribution and investigation-recovery documentation.
- Keep `artifacts/vision/current.json` on the verified `resnet18-head-v2` RGB release. The PR's previous default required `layer4.pt`, which is intentionally absent from Git. Pulling code must not select an incomplete model bundle.
- Retain the grayscale candidate, training results, model registry and strict mixed-metadata rejection. Installing the complete W&B artifact, checking its hashes and explicitly activating/deploying it are separate promotion steps. The current Cloud Run Vision model is unchanged by the agent release.
- Make the layer4 deployment-staging test use explicit fixture bytes in a temporary repository. This tests copying and checksum rejection without requiring private inference weights; it does not establish model quality.
- Add a dedicated Vision PR test job for tracking, augmentation, data isolation, evaluation and real gradient behavior using local fixtures. The W&B SDK boundary is faked and no external tracking account is needed in CI.
- Add Vision/API/provenance/staging regressions to the API PR checks. Install pinned account-encryption dependencies, the OCR executable, English OCR data and fixture fonts on the Linux runner. The first PR #9 run exposed the missing CI dependencies; checks were fixed and rerun before merging.
- Keep the existing marketplace handoff and human-review requirements. A registered `no_crack` result remains provisional and does not by itself establish a safe device or purchase approval.

## Verification

See [verification.json](verification.json): 223 combined API/integration tests with real isolated PostgreSQL, 42 app unit tests, 37 Vision workflow tests and 5 fine-tuning tests passed without skips. The default RGB model loads with all parameters frozen; trying to load the incomplete candidate is rejected.

The original candidate's full real-weight serving replay is preserved as contributor evidence, not claimed as rerun during this integration. Its asset-dependent serving tests require the downloaded artifact. No paid training, real seller send or Vision cloud deployment was performed by these local checks.

Experiment tracking is now represented by code and recorded W&B evidence. Successful serverless training and Vertex ML pipeline execution remain separate Milestone 3 deliverables; merging these changes does not manufacture those execution records.
