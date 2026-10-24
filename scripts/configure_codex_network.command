#!/bin/zsh
# One-time setup, launched by the user in normal Terminal.
set -eu
task_root="${0:A:h:h}"
if [[ -x "$task_root/services/api/.venv/bin/python" ]]; then
  config_python="$task_root/services/api/.venv/bin/python"
else
  config_python="$HOME/Downloads/InspectBeforeBuy/services/api/.venv/bin/python"
fi
exec "$config_python" "$task_root/scripts/configure_codex_network.py" --apply
