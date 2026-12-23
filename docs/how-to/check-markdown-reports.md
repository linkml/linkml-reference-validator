# Checking a Markdown Report Against Local Sources

This guide shows how to check the factual claims in a markdown report, such as a
monthly status report, against markdown source files kept in the same project.
Each claim quotes the source it came from, and `validate text-file` confirms the
quote is really there.

This is most useful when an agent drafts the report: an invented claim, a wrong
date or a quote from the wrong file fails the check before the report goes out.
For the background and the reasoning behind the conventions, see
[Fact-Checking Project Reports](../use-cases/project-reports.md).

This guide assumes every source is a local markdown file. Other kinds of
source are covered under [Going further](#going-further).

## Who does what

Two parties appear in this guide:

- **You** are the person responsible for the report, such as a project
  manager. You set things up once, keep `sources/` up to date, review the
  claims, and send the report.
- **The agent** is the AI assistant that drafts the report. It adds the
  markers, runs the checks, fixes what fails, and makes the copy to send.

| Step | Who | When |
| --- | --- | --- |
| [Before you start](#before-you-start) | You | Once |
| [1. Put your sources in one folder](#1-put-your-sources-in-one-folder) | You | Whenever a source changes |
| [2. Add a source marker to each claim](#2-add-a-source-marker-to-each-claim) | The agent | While drafting |
| [3. Run the check](#3-run-the-check) | The agent | After each draft |
| [4. Fix the failures](#4-fix-the-failures) | The agent | After each failed check |
| [5. Catch markers the check skips](#5-catch-markers-the-check-skips) | You save the script once; the agent runs it | After each draft |
| [6. Run both checks with one command](#6-run-both-checks-with-one-command) | You save the script once; the agent runs it | After each draft |
| [7. Review each claim beside its excerpt](#7-review-each-claim-beside-its-excerpt) | You | Before sending |
| [8. Make the copy to send](#8-make-the-copy-to-send) | The agent, or you | Before sending |

Without an agent, you do every step yourself, and the steps are the same. With
a skill or a hook, you never type the commands in steps 3 to 8 (see
[Let the agent run the steps](#let-the-agent-run-the-steps)). They're shown so
you can see what runs.

## Before you start

You need:

- LRV installed (`pip install linkml-reference-validator`), so that
  `linkml-reference-validator --help` works
- Python 3, for the small helper script in step 5
- A project folder, ideally a git repository, that you run every command from

The example project in this guide is also in the LRV repository, in
[`examples/project-reports`](https://github.com/linkml/linkml-reference-validator/tree/main/examples/project-reports).
It has the sources, the draft and finished reports, and the scripts from steps
5 and 6. You can copy the scripts from there instead of from this page. LRV's
test suite checks that those files match this page, and that running them
gives the output shown here.

## 1. Put your sources in one folder

Keep everything a report may cite under `sources/`, and the reports themselves
under `reports/`:

```text
my-project/
├── sources/
│   ├── meetings/2026-11-18-weekly-sync.md
│   ├── issues/issue-234.md
│   └── metrics/2026-11-30-db-stats.md
├── reports/
│   └── 2026-11-monthly.md
└── scripts/
```

Any markdown or plain-text file works as a source: meeting notes, a decision
log, a design doc, a copy of an issue, or numbers written out by a script. For
example, `sources/meetings/2026-11-18-weekly-sync.md`:

```markdown
# Weekly sync, 18 Nov 2026

Attendees: Ann, Bob, Carla

## Loader

- Ann can't start the MONDO loader until Bob merges the schema change for
  synonym types. Bob expects to merge it by 25 Nov.
- Carla will review the loader PR once it exists.

## Release

- Agreed to slip the December release to 12 Dec.
```

`sources/issues/issue-234.md`:

```markdown
# Load MONDO synonyms (#234)

state: open
labels: loader, blocked
assignees: ann

Load exact and related synonyms from MONDO into the synonym table.
```

`sources/metrics/2026-11-30-db-stats.md`:

```markdown
# Database statistics, 30 Nov 2026

Diseases: 200
Synonyms: 1,431
Genes: 512
```

Three rules for this folder:

- **Never let the agent write or edit files in `sources/`.** If it does, the
  agent is checking its claims against its own writing. Sources come from
  people, or from export scripts.
- **Write numbers into a file with a script.** Don't let the agent count. A
  claim like "200 diseases" should quote a file that a script generated.
- **Nobody edits a source to make a check pass.** If a source is wrong, fix it
  for its own sake and record why.

LRV reads `file:` references straight from disk and never copies them into its
cache, so private notes stay in your project (see
[Using Local Files](use-local-files-and-urls.md#local-files-are-not-cached)).

## 2. Add a source marker to each claim

While drafting, the agent follows each factual claim with a marker giving the
file and the exact words the claim rests on:

```text
<claim> [source: file:<path> "<excerpt>"]
```

For example, `reports/2026-11-monthly.md`:

```markdown
# Disease DB: November 2026 report

## Highlights

- The database now holds 200 diseases [source: file:sources/metrics/2026-11-30-db-stats.md "Diseases: 200"].
- Issue 234 (loading MONDO synonyms) is blocked [source: file:sources/issues/issue-234.md "labels: loader, blocked"] because Ann is waiting for Bob to merge the synonym-type schema change [source: file:sources/meetings/2026-11-18-weekly-sync.md "Ann can't start the MONDO loader until Bob merges the schema change for synonym types"].
- The December release moves to 12 Dec [source: file:sources/meetings/2026-11-18-weekly-sync.md "slip the December release to 12 Dec"].

## Risks

- Bob expects to merge the schema change by 20 Nov [source: file:sources/meetings/2026-11-18-weekly-sync.md "Bob expects to merge it by 20 Nov"].
- Carla has already approved the loader PR [source: file:sources/meetings/2026-11-18-weekly-sync.md "Carla approved the loader PR"].
- Loader work may slip into January [assessment].
- Carla hasn't said when she can review the loader PR [unsourced: asked by email on 27 Nov, no reply yet].
```

Two of these claims are wrong. Step 3 finds them.

These are the rules for writing markers. Put them in the agent's
instructions, such as the [skill](#let-the-agent-run-the-steps), and follow
them yourself when you edit a report:

- **Start the path with `file:`** and write it relative to the project root.
- **Copy the excerpt word for word**, in straight `"..."` or curly `“...”`
  quotes. Differences in case, punctuation and spacing are ignored. You can use
  `...` to skip words and `[...]` for an editorial note, as described in
  [Editorial Conventions](../concepts/editorial-conventions.md).
- **Don't put a double quote inside an excerpt.** Quote around it, or use `...`.
- **Keep each marker on one line.** The check reads one line at a time, so
  don't hard-wrap reports. With Prettier, set `proseWrap: never`.
- **Use one marker per fact.** A "because" sentence usually needs two.
- **Include the identifying words**: `"Diseases: 200"`, not `"200"`.
- **Quote numbers as the source writes them**: `"Synonyms: 1,431"`, not
  `"1431"`.
- **Tag opinions and forecasts with `[assessment]`** instead of a source. The
  check in step 5 then knows the statement was left unsourced on purpose.
- **Tag facts that have nothing to quote with `[unsourced: <reason>]`**, such
  as "no reply yet". Keep the tag on one line, with no `[` or `]` in the
  reason. It's for facts no document records, not a way around a failed check:
  nothing verifies the claim, so you see the reason in step 7.

## 3. Run the check

The agent runs this from the project root:

```bash
linkml-reference-validator validate text-file reports/2026-11-monthly.md \
  --regex '\[source:[ \t]*(\S+)[ \t]+["“]([^"“”\n]+)["”]\]' \
  --ref-group 1 --text-group 2
```

The regex finds each marker. Capture group 1 is the reference and group 2 is
the excerpt. The output (header trimmed):

```text
Found 6 match(es) to validate

Line 5: - The database now holds 200 diseases [source: file:sources/metrics/2026-11-30-d...
  ✓ VALID: Supporting text validated successfully in file:sources/metrics/2026-11-30-db-stats.md

Line 6: - Issue 234 (loading MONDO synonyms) is blocked [source: file:sources/issues/iss...
  ✓ VALID: Supporting text validated successfully in file:sources/issues/issue-234.md

Line 6: - Issue 234 (loading MONDO synonyms) is blocked [source: file:sources/issues/iss...
  ✓ VALID: Supporting text validated successfully in file:sources/meetings/2026-11-18-weekly-sync.md

Line 7: - The December release moves to 12 Dec [source: file:sources/meetings/2026-11-18...
  ✓ VALID: Supporting text validated successfully in file:sources/meetings/2026-11-18-weekly-sync.md

Line 11: - Bob expects to merge the schema change by 20 Nov [source: file:sources/meeting...
  ✗ INVALID: Text part not found as substring: 'Bob expects to merge it by 20 Nov'

Line 12: - Carla has already approved the loader PR [source: file:sources/meetings/2026-1...
  ✗ INVALID: Text part not found as substring: 'Carla approved the loader PR'

============================================================
Validation Summary:
  Total validations: 6
  Valid: 4
  Invalid: 2
  Errors: 2

✗ Some validations failed
```

The command exits with status 0 when every marker it found passes, and 1
otherwise.

## 4. Fix the failures

The agent fixes each failure by going back to the source, never by editing
the excerpt until it passes. The table says what each message means and what
to do.

| Message | Cause | What to do |
| --- | --- | --- |
| `Text part not found as substring: '...'` | The excerpt isn't in the file. | Reopen the source. Copy the real words into the excerpt, correct the claim to match, or delete the claim. |
| `Text part occurs only inside longer words: '...'` | The excerpt starts or ends partway through a word or number, for example `"Open issues: 1"` against `Open issues: 12`. | Quote whole words and whole numbers. |
| `Could not fetch reference: file:...`, after `File not found: ...` | The file doesn't exist at that path. | Fix the path, or run the command from the project root. If the cited file was never written, the claim has no source. |
| `Could not fetch reference: sources/...`, after `No source found for reference type: ...` | The path has no `file:` prefix. | Add `file:`. |
| `No matches found in file.` | The regex found no markers at all. | Check the marker syntax with step 5. This case exits with status 0, so it can look like a pass, but the lint in step 5 fails. |

In the example, the meeting notes say Bob expects to merge "by 25 Nov", and
that Carla "will review the loader PR once it exists". So the agent corrects
the date in the claim and the excerpt, deletes the Carla claim, and runs the
check again:

```text
Validation Summary:
  Total validations: 5
  Valid: 5
  Invalid: 0
  Errors: 0

✓ All validations passed!
```

## 5. Catch markers the check skips

The check only reports on markers its regex matches. A marker it doesn't match
is skipped without a warning, so a false claim can get through. These three are
all skipped:

```markdown
- [Source: file:sources/meetings/2026-11-18-weekly-sync.md "Carla approved the loader PR"]
- [source: file:sources/issues/issue-234.md "the "synonym-type" schema change"]
- [source: file:sources/meetings/2026-11-18-weekly-sync.md "Carla
  approved the loader PR"]
```

The first has a capital S, the second has a double quote inside the excerpt,
and the third is split across two lines.

You save this script once, as `scripts/report_claims.py`. Its `lint` mode
fails on three things:

- a marker the check would skip, or a malformed `[unsourced: ...]` tag, such as
  one with no reason
- a bullet with no marker, `[assessment]` or `[unsourced: ...]`
- a report with no well-formed markers at all, which the check would pass with
  `No matches found in file.`

It counts `[source:` in any case, or `[source` followed by a quote, as an
attempted marker. An ordinary link such as `[Source code](https://…)` isn't
flagged. A mistyped mode stops with a usage message. The other two modes are
used in steps 7 and 8.

```python
"""Lint, strip, or tabulate [source: ...] claim markers in a markdown report.

Usage: python3 scripts/report_claims.py {lint|strip|review} REPORT.md
"""
import re
import sys

# Keep this identical to the --regex passed to `validate text-file`.
CLAIM = re.compile(r'\[source:[ \t]*(\S+)[ \t]+["“]([^"“”\n]+)["”]\]')
# Anything that looks like an attempt at a marker: "[source:" in any case, or
# "[source" followed by a quote before the next "]". An ordinary link such as
# [Source code](https://...) doesn't match, but a rare link whose text starts
# with "Source" and contains a quote is flagged.
LOOSE = re.compile(r'\[\s*sources?(?:\s*:|\b[^\]\n]*["“])', re.IGNORECASE)
ASSESSMENT = "[assessment]"
# A fact with nothing to quote, and why: "[unsourced: no reply yet]".
UNSOURCED = re.compile(r"\[unsourced:[ \t]*([^\s\[\]][^\[\]\n]*)\]")
LOOSE_UNSOURCED = re.compile(r"\[\s*unsourced\b", re.IGNORECASE)
CLAIM_OR_UNSOURCED = re.compile(f"{CLAIM.pattern}|{UNSOURCED.pattern}")
BULLET = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+")
MODES = ("lint", "strip", "review")


def lint(text: str) -> list[str]:
    """Report malformed markers and tags, untagged bullets, and a report with no markers."""
    problems = []
    for n, line in enumerate(text.splitlines(), start=1):
        strict = len(CLAIM.findall(line))
        loose = len(LOOSE.findall(line))
        unsourced = len(UNSOURCED.findall(line))
        if len(LOOSE_UNSOURCED.findall(line)) > unsourced:
            problems.append(f"line {n}: malformed [unsourced: <reason>] tag")
        if loose > strict:
            problems.append(f"line {n}: malformed [source: ...] marker (will not be checked)")
        elif BULLET.match(line) and not (
            strict or ASSESSMENT in line or LOOSE_UNSOURCED.search(line)
        ):
            problems.append(
                f"line {n}: bullet has no [source: ...], {ASSESSMENT} or [unsourced: ...]"
            )
    if not CLAIM.search(text):
        problems.append("no well-formed [source: ...] markers, so nothing would be checked")
    return problems


def strip(text: str) -> str:
    """Remove every marker and tag, leaving the prose untouched."""
    text = re.sub(r"[ \t]*" + CLAIM.pattern, "", text)
    text = re.sub(r"[ \t]*" + UNSOURCED.pattern, "", text)
    return re.sub(r"[ \t]*" + re.escape(ASSESSMENT), "", text)


def review(text: str) -> str:
    """One table row per marker or [unsourced: ...] tag: the claim, and what it rests on."""
    rows = ["| Line | Claim | Excerpt | Source |", "| --- | --- | --- | --- |"]
    for n, line in enumerate(text.splitlines(), start=1):
        start = 0
        for m in CLAIM_OR_UNSOURCED.finditer(line):
            claim = strip(BULLET.sub("", line[start : m.start()])).strip()
            if m.group(1):
                evidence = [m.group(2), f"`{m.group(1)}`"]
            else:
                evidence = [f"None: {m.group(3)}", "**Unsourced**"]
            cells = [str(n), claim, *evidence]
            rows.append("| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |")
            start = m.end()
    return "\n".join(rows) + "\n"


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in MODES:
        sys.exit("usage: report_claims.py {lint|strip|review} REPORT.md")
    mode, path = sys.argv[1], sys.argv[2]
    text = open(path, encoding="utf-8").read()
    problems = lint(text)
    for p in problems:
        print(f"{path}: {p}", file=sys.stderr)
    if problems:
        sys.exit(1)
    if mode == "strip":
        sys.stdout.write(strip(text))
    elif mode == "review":
        sys.stdout.write(review(text))
```

The agent runs it after each draft. On a report with only those three
markers:

```bash
python3 scripts/report_claims.py lint reports/skipped.md
```

```text
reports/skipped.md: line 1: malformed [source: ...] marker (will not be checked)
reports/skipped.md: line 2: malformed [source: ...] marker (will not be checked)
reports/skipped.md: line 3: malformed [source: ...] marker (will not be checked)
reports/skipped.md: no well-formed [source: ...] markers, so nothing would be checked
```

It exits with status 1 when it finds a problem.

## 6. Run both checks with one command

You save this once as `scripts/check-report.sh` and make it executable
(`chmod +x scripts/check-report.sh`):

```bash
#!/usr/bin/env bash
# Usage: scripts/check-report.sh reports/2026-11-monthly.md
set -euo pipefail
cd "$(dirname "$0")/.."
python3 scripts/report_claims.py lint "$1"
linkml-reference-validator validate text-file "$1" \
  --regex '\[source:[ \t]*(\S+)[ \t]+["“]([^"“”\n]+)["”]\]' \
  --ref-group 1 --text-group 2
```

The script moves to the project root first, so the `file:` paths resolve
wherever it's called from. From then on, the agent runs one command per draft,
with a report path relative to the project root or an absolute one:

```bash
scripts/check-report.sh reports/2026-11-monthly.md
```

It exits with status 0 only when the lint and the check both pass.

## 7. Review each claim beside its excerpt

A pass means every excerpt is in its source. It doesn't mean every claim
follows from its excerpt. This passes, because the excerpt is real:

```markdown
- Bob will merge by 20 Nov [source: file:sources/meetings/2026-11-18-weekly-sync.md "Bob expects to merge it by 25 Nov"].
```

So before sending, you read each claim beside its excerpt. The agent can list
them for you with the `review` mode:

```bash
python3 scripts/report_claims.py review reports/2026-11-monthly.md
```

| Line | Claim | Excerpt | Source |
| --- | --- | --- | --- |
| 5 | The database now holds 200 diseases | Diseases: 200 | `file:sources/metrics/2026-11-30-db-stats.md` |
| 6 | Issue 234 (loading MONDO synonyms) is blocked | labels: loader, blocked | `file:sources/issues/issue-234.md` |
| 6 | because Ann is waiting for Bob to merge the synonym-type schema change | Ann can't start the MONDO loader until Bob merges the schema change for synonym types | `file:sources/meetings/2026-11-18-weekly-sync.md` |
| 7 | The December release moves to 12 Dec | slip the December release to 12 Dec | `file:sources/meetings/2026-11-18-weekly-sync.md` |
| 11 | Bob expects to merge the schema change by 25 Nov | Bob expects to merge it by 25 Nov | `file:sources/meetings/2026-11-18-weekly-sync.md` |
| 13 | Carla hasn't said when she can review the loader PR | None: asked by email on 27 Nov, no reply yet | **Unsourced** |

This takes far less time than rereading the sources. An **Unsourced** row has
no excerpt to compare: LRV hasn't checked it, so decide whether the reason is
good enough to send the claim without a source.

**Optional: have a second agent go first.** In a fresh session, give an agent
only this table and ask it to flag each row whose claim says more than its
excerpt does, and to list those rows first. It shouldn't be the session that
wrote the report. This helps you decide where to look hardest, but it's one
model's opinion of another's work: it can miss a wrong claim, so you still read
every row.

## 8. Make the copy to send

Once you've reviewed the claims, the agent, or you, strips the markers.
`strip` runs the lint but not LRV, so chain it after the full check. Then a
report that fails is never stripped:

```bash
scripts/check-report.sh reports/2026-11-monthly.md && python3 scripts/report_claims.py strip reports/2026-11-monthly.md > reports/2026-11-monthly.stakeholder.md
```

```markdown
# Disease DB: November 2026 report

## Highlights

- The database now holds 200 diseases.
- Issue 234 (loading MONDO synonyms) is blocked because Ann is waiting for Bob to merge the synonym-type schema change.
- The December release moves to 12 Dec.

## Risks

- Bob expects to merge the schema change by 25 Nov.
- Loader work may slip into January.
- Carla hasn't said when she can review the loader PR.
```

Only the markers and tags are removed, so the copy says exactly what was
checked and reviewed. It no longer shows which claims were unsourced: if
readers should know, say so in the prose. Don't
have the agent tidy or reword it: that can put back the kind of claim the check
just removed. To change the wording, edit the checked report and repeat steps 6
to 8.

**Check for edits made after stripping.** Once the copy is pasted into a Google
Doc or an email, people keep editing it, and nothing checks those edits. Just
before it goes out, download the final text as markdown and compare it with a
fresh copy from the checked report. Here the download is
`~/Downloads/2026-11-monthly.md`; use wherever yours went:

```bash
python3 scripts/report_claims.py strip reports/2026-11-monthly.md | diff - ~/Downloads/2026-11-monthly.md
```

No output means the text is the same. Google Docs may change the markdown
formatting, such as the bullet characters, so some differences can be harmless.
If a claim has changed, make the same change in the checked report, with its
source, and repeat steps 6 to 8.

## Let the agent run the steps

Nobody needs to remember these commands.

- **A skill** tells the agent to add markers while drafting, run
  `scripts/check-report.sh`, fix failures from the sources, show the review
  table, and strip the markers only after the check passes. The PM just asks it
  to "check the November report". See the
  [draft skill](../use-cases/project-reports.md#a-skill-for-the-agent-proposed).
- **A Claude Code hook** runs `scripts/check-report.sh` every time the agent
  writes or edits a file in `reports/` with its file tools, and hands any
  failures back to the agent. It doesn't run when the agent writes the report
  with a shell command. The hook script needs `jq`. See
  [Run it automatically with a Claude Code hook](../use-cases/project-reports.md#run-it-automatically-with-a-claude-code-hook).

## Going further

Some of these work today and some are proposals. All of them reduce the manual
work of keeping sources in `sources/`.

**Web pages (works today).** A marker can cite a public page with `url:`, for
example `[source: url:https://example.com/pricing "Team plan includes 10 seats"]`.
LRV fetches the page and caches it in `cache_dir`. See
[Validating URLs](validate-urls.md).

**Google Docs (clunky today).** Download a doc with **File → Download →
Markdown (.md)** into `sources/`, named after the document ID in its URL, and
cite that file. Exporting every doc every month is tedious. A proposed
`gdrive:<fileId>` prefix, with a tab name for a Sheet, would let a marker name
the document directly and have LRV fetch it.

**GitHub issues (partly possible today).** Save an issue as markdown with a
`gh api` script, as shown in
[Fact-Checking Project Reports](../use-cases/project-reports.md#github-issues).
Or define a `GHISSUE` [JSON API source](add-reference-source.md) to fetch an
issue live, which reads the fields you list, such as its state, labels and
body, but not its comments. A proposed `gh:owner/repo#234` prefix would read
them all together.

**A built-in claim syntax (proposed).** A command such as `validate markdown`
could recognize the marker itself, so no one writes a regex. It could also
report malformed markers instead of skipping them, accept markers that wrap
across lines, and perhaps accept an HTML span form. See
[Why a regex, and what else is possible](../use-cases/project-reports.md#why-a-regex-and-what-else-is-possible).

## See also

- [Fact-Checking Project Reports](../use-cases/project-reports.md): the use
  case and the reasoning behind these conventions
- [Using Local Files and URLs](use-local-files-and-urls.md)
- [Editorial Conventions](../concepts/editorial-conventions.md)
- [`validate text-file`](../reference/cli.md#validate-text-file)
