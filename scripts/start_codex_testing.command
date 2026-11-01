#!/bin/zsh
# User-launched interactive Codex session with project writes and networking.
# This configures the new session; it cannot alter an existing Work sandbox.
set -eu
task_root="${0:A:h:h}"
mode="${1:---start}"
if (( $# > 1 )) || [[ "$mode" != "--start" && "$mode" != "--preview" ]]; then
  print -u2 'Usage: start_codex_testing.command [--start|--preview]'
  exit 2
fi

codex_executable='/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex'
if [[ ! -x "$codex_executable" ]]; then
  codex_executable="$(command -v codex || true)"
fi
if [[ -z "$codex_executable" || ! -x "$codex_executable" ]]; then
  print -u2 'Codex CLI is unavailable. Install or repair the desktop app first.'
  exit 1
fi
if [[ ! -f "$task_root/docs/codex-local-testing.md" ]]; then
  print -u2 'Testing handoff instructions are missing.'
  exit 1
fi

codex_arguments=(
  --no-daemon
  --cd "$task_root"
  --sandbox workspace-write
  --ask-for-approval on-request
  --config 'sandbox_workspace_write.network_access=true'
  --no-alt-screen
)
if [[ "$mode" == "--preview" ]]; then
  print -r -- "Executable: $codex_executable"
  print -r -- "Workspace: $task_root"
  print 'New interactive session: workspace-write; networking requested; approvals on-request.'
  print 'Existing Work session unchanged. Host requirements still apply.'
  print 'Next agent reads docs/codex-local-testing.md and verifies its own networking.'
  exit 0
fi
if [[ "${CODEX_SANDBOX_NETWORK_DISABLED:-0}" == "1" ]]; then
  print -u2 'This process is inside a network-disabled sandbox. Launch this file yourself from your normal Terminal.'
  exit 78
fi

print 'Starting a new Codex testing session with the existing project and .env.'
print 'Project writes remain sandboxed. Host requirements may still deny networking.'
exec "$codex_executable" "${codex_arguments[@]}" \
  'Continue InspectBeforeBuy integration testing. Read docs/codex-local-testing.md first, then execute its acceptance steps autonomously. Respond in concise Chinese. Verify command networking yourself before claiming it is fixed.'
