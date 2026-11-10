# Cloud Run production acceptance

The November 10 release serves the [buyer workspace](https://ibb-goals-app-rkftlu6lmq-ue.a.run.app/) and uses `resnet18-layer4-gray-v1` for phone-screen predictions. The [release run](https://github.com/jackwu-beep/AC215_OtherCandidate/actions/runs/42867957714) deployed the Agent services. The [Vision receipt](final-cloud-version-proof.json) records the active revision, image digest, serving metadata and an intact-screen prediction.

![Cloud Run buyer workspace showing a successful screen photo prediction](hosted-browser-photo.png)

A real Chrome PNG upload through the hosted workspace displayed `Model finding: crack`. The [correlated Cloud Logging entries](photo-request.json) record HTTP 200, the API and Vision revisions, image size, prediction time and model version. Authenticated API JPEG uploads returned `crack` and `no_crack` for the respective smoke-test images and stored the original bytes privately. A second user could read neither the goal nor the photos. The images were fixtures and were kept separate from evidence about the advertised unit.

The [shortlist](hosted-shortlist.png) came from an iPhone 15 Pro search with a 512 GB capacity requirement, battery health of at least 90% and carrier unlock. The Agent used real eBay search and listing reads, normalized the capacity, left missing evidence open and advanced with the browser closed. Comparison and marketplace handoff were exercised. The purchase remained a trial goal.

The hosted UI and the course trial account’s authenticated `GET /v1/me` each returned HTTP 200. The account reported `resnet18-layer4-gray-v1`. See [teaching staff access](../../cloud-release.md#teaching-staff-access).

Open [Agent Cloud Logging](../../cloud-release.md#monitoring) and [Vision Cloud Logging](../../vision_deployment.md#monitoring-and-logs) for the commands and fields.
