#!/usr/bin/env bash
# Usage: scripts/check-report.sh reports/2026-11-monthly.md
set -euo pipefail
cd "$(dirname "$0")/.."
python3 scripts/report_claims.py lint "$1"
linkml-reference-validator validate text-file "$1" \
  --regex '\[source:[ \t]*(\S+)[ \t]+["“]([^"“”\n]+)["”]\]' \
  --ref-group 1 --text-group 2
