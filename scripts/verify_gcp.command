#!/bin/zsh
# Double-click to run real GCP acceptance in the user's Terminal.
# Uses the existing .env and service-account file; at most three model calls.
set -eu
task_root="${0:A:h:h}"
cd "$task_root"
mode="${1:---run}"
if [[ "$mode" != "--run" && "$mode" != "--preview" ]]; then
  print -u2 'Usage: verify_gcp.command [--run|--preview]'
  exit 2
fi

if [[ -x "$task_root/services/api/.venv/bin/python" ]]; then
  api_python="$task_root/services/api/.venv/bin/python"
elif [[ -x "$HOME/Downloads/InspectBeforeBuy/services/api/.venv/bin/python" ]]; then
  api_python="$HOME/Downloads/InspectBeforeBuy/services/api/.venv/bin/python"
else
  print -u2 'API Python environment missing. Set up services/api/.venv first.'
  exit 1
fi

auth_deps="$task_root/test/output/google-auth-native"
export PYTHONPATH="$task_root/services/api/src:$task_root:$auth_deps"
export PYTHONDONTWRITEBYTECODE=1
if [[ "$mode" == "--preview" ]]; then
  exec "$api_python" scripts/check_llm_live.py
fi

if ! "$api_python" -c 'from google.oauth2 import service_account' >/dev/null 2>&1; then
  if command -v uv >/dev/null 2>&1; then
    UV_CACHE_DIR="$task_root/test/output/uv-native-cache" uv pip install \
      --python "$api_python" --target "$auth_deps" --no-deps \
      -r services/api/requirements-google-auth.txt
  else
    "$api_python" -m pip install --target "$auth_deps" --no-deps \
      -r services/api/requirements-google-auth.txt
  fi
fi

print 'Running real GCP DeepSeek acceptance (maximum 3 model calls).'
print 'Report: test/output/gcp-real-integration.json'
exec "$api_python" scripts/check_llm_live.py --run --output test/output/gcp-real-integration.json
