# GCP Linux path

The scaffold uses the same CPU containers on a GCP Linux VM. This document keeps
the future path available; no VM, billing resource, firewall rule or deployment
has been created by Step 01.

## Runtime contract

Use a supported Linux VM with Docker Engine and Compose v2.24+. Ubuntu 22.04+
AMD64 is the simplest initial path; ARM64 is included in the image manifests and
dependency lock environments. The current Torch packages are CPU builds.

Use an existing project/VM and the team's budget. Clone the repository, check out
`milestone2`, copy the configuration template without replacing an existing
`.env`, then run the same validation and start commands:

```bash
git clone https://github.com/jackwu-beep/InspectBeforeBuy.git
cd InspectBeforeBuy
git switch milestone2
uv python install 3.11
python3 -m test.check_locks
python3 -m test.doctor
python3 scripts/build_native.py
docker compose up -d
```

Install the same uv version from `.uv-version`. Keep API keys on the VM or a
later secret-manager integration, not in Git or VM startup scripts in the repo.

## Browser access

Ports bind to VM loopback by default. From a local machine with gcloud configured,
replace PROJECT_ID, VM_NAME and ZONE and forward the UI/API ports:

```bash
gcloud compute ssh VM_NAME --project PROJECT_ID --zone ZONE -- \
  -L 8501:127.0.0.1:8501 -L 8000:127.0.0.1:8000
```

Then open http://localhost:8501 locally. No public ingress rule is needed for
this demonstration route. A later team-access deployment can deliberately
change the bind address and access controls.

## Later GPU training

For a CUDA VM, add a separate tested accelerator configuration and corresponding
lock/image versions. Do not overwrite the CPU baseline with GPU dependencies or
assume an MPS-trained checkpoint will load without a portable state_dict and
explicit CPU/device mapping. Model training and GPU provisioning are later steps.
