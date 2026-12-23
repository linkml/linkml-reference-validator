# Example: checking a project report against local sources

This folder is the example project from the how-to guide
[Checking a Markdown Report Against Local Sources](../../docs/how-to/check-markdown-reports.md).
The background is in
[Fact-Checking Project Reports](../../docs/use-cases/project-reports.md).

A monthly report quotes local markdown sources in markers such as
`[source: file:sources/metrics/2026-11-30-db-stats.md "Diseases: 200"]`, and
`linkml-reference-validator validate text-file` checks that each quote is
really in its source.

| Path | What it is |
| --- | --- |
| `sources/` | The meeting notes, issue copy and metrics the report cites |
| `drafts/2026-11-monthly.md` | The agent's first draft. Two of its claims are wrong. |
| `drafts/skipped.md` | Three malformed markers that the regex check would skip |
| `reports/2026-11-monthly.md` | The report after the fixes in step 4 of the how-to |
| `scripts/report_claims.py` | Lints markers, strips them for the stakeholder copy, and prints the review table |
| `scripts/check-report.sh` | Runs the lint and the LRV check together |
| `scripts/check-report-hook.sh` | A Claude Code hook that runs `check-report.sh` after the agent writes a report. Needs `jq`. |

## Try it

With LRV installed, from this folder:

```bash
scripts/check-report.sh drafts/2026-11-monthly.md
```

This fails, with two invalid excerpts. The finished report passes:

```bash
scripts/check-report.sh reports/2026-11-monthly.md
```

To see the review table, and the copy that would go to stakeholders:

```bash
python3 scripts/report_claims.py review reports/2026-11-monthly.md
```

```bash
python3 scripts/report_claims.py strip reports/2026-11-monthly.md
```

## Using it in your own project

Copy `scripts/` into your project and keep your sources and reports in
`sources/` and `reports/` beside it. The scripts are examples, not part of
LRV, so change them as you need.

## How it's tested

The how-to lists these files in full. `tests/test_project_reports_example.py`
checks that each file here is identical to its listing in the docs, and that
running the scripts and the real CLI gives the output the docs show. If you
change a script, change its listing in the docs in the same commit.
