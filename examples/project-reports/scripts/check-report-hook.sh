#!/usr/bin/env bash
# scripts/check-report-hook.sh: check a report whenever the agent writes or edits one.
cd "${CLAUDE_PROJECT_DIR:-.}"
f=$(jq -r '.tool_input.file_path // empty')
case "$f" in
  *.stakeholder.md) exit 0 ;;
  "$PWD"/reports/*.md | reports/*.md) ;;
  *) exit 0 ;;
esac
scripts/check-report.sh "$f" >&2 || exit 2
