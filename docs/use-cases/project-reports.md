# Fact-Checking Project Reports

Most of these docs assume your references are papers: PMIDs, DOIs, PMC full
text. LRV doesn't need them to be. All it checks is whether an excerpt appears,
word for word, in the source you cite. That check works just as well when the
sources are meeting notes, GitHub issues, a Google Doc and a metrics dump.

This page walks through one such case: a project manager who uses an agent to
draft monthly status reports and wants a guardrail against hallucinated status
claims. The example project, `acme/disease-db`, is made up, but every LRV
output shown comes from running the current CLI on the files shown. Parts that
LRV doesn't provide yet, such as the helper script and the skill, are marked
**Proposed**.

For step-by-step instructions that use only local markdown files, see
[Checking a Markdown Report Against Local Sources](../how-to/check-markdown-reports.md).

## The problem

Each month the PM asks an agent to read the meeting notes, the shared Google
Docs and the project's GitHub repos, and draft a report. The agent writes:

> Issue 234 is blocked because Ann is waiting for Bob to merge the schema change.

This is plausible, and maybe true. But where does it come from? Did Ann say it
in a meeting, or did the agent put a `blocked` label together with an unrelated
comment? If it's wrong, it reaches stakeholders under the PM's name, about named
colleagues.

To catch that, each factual statement carries the source it came from and the
exact words it rests on. Then a deterministic tool, not another model, confirms
those words are really there before the report goes out.

## The workflow

```mermaid
flowchart LR
    A[Google Docs<br/>GitHub<br/>metrics<br/>web] -->|export tools| B[sources/*.md<br/>snapshots]
    B --> C[Agent drafts<br/>report.md<br/>with source markers]
    C --> D{lint + LRV}
    D -->|fail| C
    D -->|pass| E[PM reviews<br/>claim vs excerpt]
    E --> F[Strip markers]
    F --> G[Stakeholder<br/>report]
```

1. **Snapshot** every source into the PM's project repo as markdown, using
   export tools rather than the agent.
2. **Draft**: the agent writes the report in markdown and tags each fact with a
   `[source: ...]` marker.
3. **Check**: a lint step confirms every marker is well formed, then LRV
   confirms every excerpt is in its source.
4. **Review**: the PM reads each claim beside its excerpt, which takes far less
   time than rereading the sources.
5. **Publish**: a script strips the markers to produce the copy for
   stakeholders.

Google Docs is where many PMs would rather work, but LRV can't read a Google
Doc yet. So v1 works from **local markdown files**, and Google Docs come in as
exports (see [below](#google-docs)).

## 1. The claim convention

A claim is ordinary prose followed by a marker:

```text
<claim> [source: <REFERENCE> "<EXCERPT>"]
```

The issue 234 sentence makes two claims, so it gets two markers:

```markdown
- Issue 234 (loading MONDO synonyms) is blocked [source: file:sources/github/acme-disease-db/issue-234.md "labels: loader, blocked"] because Ann is waiting for Bob to merge the synonym-type schema change [source: file:sources/meetings/2026-11-18-weekly-sync.md "Ann can't start the MONDO loader until Bob merges the schema change for synonym types"].
```

### Rules

| Rule | Why |
| --- | --- |
| `REFERENCE` is an LRV reference ID: `file:` for a snapshot in the repo (the v1 default), `url:` for a public web page, or any other prefix LRV knows. | The marker is passed to LRV unchanged. A bare path gets `No source found for reference type`. |
| `EXCERPT` is copied word for word, in straight `"..."` or curly `“...”` quotes. It may use `...` and `[editorial notes]` (see [Editorial Conventions](../concepts/editorial-conventions.md)). | LRV ignores differences in case, punctuation and spacing. Any other change in wording fails. |
| An excerpt cannot contain a double quote. | It would end the excerpt early. Quote around it, or use `...`. |
| The whole marker stays on one line, and reports are not hard-wrapped. | `validate text-file` reads one line at a time. Set your editor or formatter to keep each paragraph on one line (Prettier: `proseWrap: never`). |
| One marker per fact. A *because* sentence usually needs two. | The excerpt can only vouch for the part of the sentence it covers. |
| The excerpt includes the words that identify the fact, not just the number: `"Diseases: 200"`, not `"200"`. | `"200"` could match any 200 in the file. |
| Numbers are quoted as the source writes them: `"Synonyms: 1,431"`, not `"1431"`. | A match must start and end on whole words, so `"Open issues: 1"` correctly fails against `Open issues: 12`, but this also means a reformatted number fails. |
| Opinions, forecasts and recommendations are tagged `[assessment]` instead of a source. **Proposed.** | The tag makes it explicit that the PM chose to leave the statement unsourced, and the lint step can enforce that every bullet has one or the other. |
| A fact with nothing to quote, such as "no reply yet", is tagged `[unsourced: <reason>]`. **Proposed.** | Status reports have many of these, and calling them assessments would be wrong. The reason appears in the review table, so the PM can decide whether it's good enough. |

The syntax is meant to read like a citation in plain markdown. It doesn't
collide with markdown links (`[text](url)`), because it must start with
`[source:`. And a single regular expression pulls it out.

### Why a regex, and what else is possible

LRV has two ways in. `validate data` reads YAML or JSON records against a
LinkML schema, which suits curated datasets but not a report people read.
`validate text-file` pulls quotes out of any text file with a regular
expression you supply. For a report in markdown, the regex is the only option
today.

It works, but it's awkward. You write and maintain the regex yourself. It reads
one line at a time, it's case-sensitive, it can't cope with a double quote
inside an excerpt, and anything it doesn't match is skipped without a warning
(see [the lint step](#5-the-regex-is-brittle-lint-for-it)). Other projects hit
the same limits:
[linkml/linkml-reference-validator#40](https://github.com/linkml/linkml-reference-validator/issues/40)
comes from markdown that cites papers as `@ref PMID:… "title" excerpt: "…"`,
where checking both the title and the excerpt takes two runs.

The alternative is an HTML span. Markdown allows inline HTML, so the claim
itself can be wrapped:

```html
<span data-source="file:sources/github/acme-disease-db/issue-234.md"
      data-excerpt="labels: loader, blocked">Issue 234 is blocked</span>
```

| | Bracket marker | HTML span |
| --- | --- | --- |
| For | Works with LRV today. Reads as plain text in any editor, including a Google Doc, so it survives a move to Docs. | Read with an HTML parser, not a regex: it can wrap across lines, an excerpt can hold `&quot;`, and broken markup can be reported instead of skipped. Marks exactly which words the claim covers. Hidden when the report is rendered, although the raw file still needs stripping. |
| Against | Needs a hand-written regex, with the limits above. Doesn't say where the claim starts: the review table guesses, from the end of the previous marker. | Noisy to write and to read in raw markdown. Google Docs has no inline HTML, so in a doc the tags are typed text that every reader sees. LRV can't read claims from spans in a document yet. |

The nearest existing proposal is
[linkml/linkml-reference-validator#91](https://github.com/linkml/linkml-reference-validator/issues/91)
(open). It puts spans to a different use: `<span role="…">` inside an excerpt,
marking which words support which part of a claim, with LRV removing the tags
before matching. It's aimed at excerpts in data files rather than whole
documents. But it targets the gap this page leaves to the PM's review, a real
excerpt behind a wrong claim (see [What a pass means](#4-what-a-pass-means)), by
making each link between claim and evidence explicit.

## 2. Snapshot sources into the project repo

Every source the agent may cite is saved as a markdown file in the PM's
project repo:

```text
project-repo/
├── sources/
│   ├── meetings/2026-11-18-weekly-sync.md
│   ├── gdrive/1AbCdEfGhIjK--roadmap.md
│   ├── github/acme-disease-db/issue-234.md
│   ├── metrics/2026-11-30-db-stats.md
│   └── metrics/2026-11-30-github.md
└── reports/
    └── 2026-11-monthly.md
```

Snapshots, rather than live lookups, because:

- **The check is reproducible.** The report is checked against what the agent
  read on report day. Live sources change: an issue is relabelled, the meeting
  notes are tidied, and a check next week fails, or passes, for reasons that
  have nothing to do with the report.
- **It works for every source today.** LRV has no Google Docs source and no
  GitHub-issue source, but it reads local markdown files.
- **It stays private.** LRV never writes `file:` content to its cache (see
  [Using Local Files](../how-to/use-local-files-and-urls.md#local-files-are-not-cached)),
  so meeting notes don't get copied into a committed `references_cache/`.

**The snapshot must come from an export tool, never from the agent.** If the
agent retypes or summarises a Google Doc into `sources/`, it is checking its
claims against its own writing, and the check proves nothing.

Each snapshot starts with a small header saying where it came from. LRV reads
the header as ordinary text, which does no harm, and the publish step can use
`source_url` to turn markers into links.

```markdown
---
source_url: https://github.com/acme/disease-db/issues/234
retrieved: 2026-11-30
---
```

### Google Docs

In Google Docs, use **File → Download → Markdown (.md)**. Name the file after
the document ID in the doc's URL (`docs.google.com/document/d/<docId>/edit`) so
it can be traced back, and add the header:

```markdown
---
source_url: https://docs.google.com/document/d/1AbCdEfGhIjK/edit
retrieved: 2026-11-30
---
```

To automate this, export through the Google Drive API, which can export a Doc
as Markdown. Whichever way you export, the export tool must write the file, not
the agent.

This is clunky: one export per doc, every month. It should be easy to teach LRV
a convention so a marker names the file directly, such as `gdrive:<fileId>` for
a Doc, plus a tab for a Sheet. See [What LRV could add](#what-lrv-could-add).

### GitHub issues

This script writes an issue and its comments to
`sources/github/<owner>-<repo>/issue-<n>.md`, with the state, labels and
assignees on their own lines so they can be quoted:

```bash
#!/usr/bin/env bash
# Usage: snapshot_issue.sh OWNER/REPO NUMBER
set -euo pipefail
repo=$1; num=$2
out=sources/github/${repo/\//-}/issue-$num.md
mkdir -p "$(dirname "$out")"
{
  gh api "repos/$repo/issues/$num" --jq '"---\nsource_url: \(.html_url)\nretrieved: \(now|strftime("%Y-%m-%d"))\n---\n\n# \(.title) (#\(.number))\n\nstate: \(.state)\nlabels: \([.labels[].name]|join(", "))\nassignees: \([.assignees[].login]|join(", "))\n\n\(.body // "")\n"'
  gh api "repos/$repo/issues/$num/comments?per_page=100" \
    --jq '.[] | "\n---\n\n**\(.user.login)** commented on \(.created_at[0:10]):\n\n\(.body)\n"'
} > "$out"
echo "$out"
```

The result looks like this:

```markdown
---
source_url: https://github.com/acme/disease-db/issues/234
retrieved: 2026-11-30
---

# Load MONDO synonyms (#234)

state: open
labels: loader, blocked
assignees: ann

Load exact and related synonyms from MONDO into the synonym table.

---

**ann** commented on 2026-11-19:

Blocked on the synonym-type schema change (#229).
```

### Counts and other GitHub metadata

**Never let the agent count.** "37 open issues" doesn't appear in any document,
so a script has to write it into one, and the agent then quotes it:

```bash
repo=acme/disease-db
count() { gh api -X GET search/issues -f q="repo:$repo $1" --jq .total_count; }
out=sources/metrics/$(date +%F)-github.md
{
  printf -- '---\ngenerated: %s\n---\n\n' "$(date -u +%FT%TZ)"
  printf '# GitHub metrics for %s, %s\n\n' "$repo" "$(date +%F)"
  printf 'Open issues: %s\n' "$(count 'is:issue is:open')"
  printf 'Open pull requests: %s\n' "$(count 'is:pr is:open')"
  printf 'Issues closed in November: %s\n' "$(count 'is:issue closed:2026-11-01..2026-11-30')"
} > "$out"
```

Database statistics work the same way. A `db_stats.py` script writes
`Diseases: 200`, and the report says
`The database holds 200 diseases [source: file:sources/metrics/2026-11-30-db-stats.md "Diseases: 200"]`.

### Web pages

A `url:` reference works directly in a marker:

```markdown
The vendor's plan includes 10 seats [source: url:https://example.com/pricing "Team plan includes 10 seats"].
```

LRV caches the page it fetches in `cache_dir`, and that cached copy is your
snapshot. For a page that changes often, save a copy under `sources/web/`
instead and cite it with `file:`.

### Alternative: GitHub issues fetched live

An issue can also be fetched live as a [JSON API source](../how-to/add-reference-source.md),
with no snapshot step. Put this in `.linkml-reference-validator-sources.yaml`:

```yaml
sources:
  GHISSUE:
    url_template: "https://api.github.com/repos/{id}"
    fields:
      title: "$.title"
      content:
        state: "$.state"
        first label: "$.labels[0].name"
        second label: "$.labels[1].name"
        body: "$.body"
```

Then cite, for example, `GHISSUE:acme/disease-db/issues/234`. This works
today, with limits:

- Only the fields you list are read, each as a `name: value` line (see
  [Quoting several fields](../how-to/add-reference-source.md#quoting-several-fields)).
  Each label needs its own line, because a path gives only its first match.
- Comments are left out. GitHub serves them from a separate address, and a
  source reads only one.
- A private repo needs `headers: {Authorization: "Bearer ${GITHUB_TOKEN}"}`.
- Unlike `file:` content, the issue body is written to `cache_dir`. Don't commit
  that cache for a private repo.
- Changing `fields` doesn't refresh issues already in the cache: they keep the
  text they were cached with. Re-fetch each one you cite with
  `linkml-reference-validator cache reference GHISSUE:acme/disease-db/issues/234 --force`.
- The check is not reproducible: next month the issue may say something else.

For v1, use snapshots.

## 3. Check the report

**The PM doesn't type any of this.** They ask the agent to "check the November
report", and the [skill](#a-skill-for-the-agent-proposed) runs the commands. Or
a [Claude Code hook](#run-it-automatically-with-a-claude-code-hook) runs the
check every time the agent writes or edits a report, whether anyone asked or
not. The commands are here so you can see what runs.

Here is the agent's draft. Two of its claims are wrong:

```markdown
# Disease DB: November 2026 report

## Highlights

- The database now holds 200 diseases [source: file:sources/metrics/2026-11-30-db-stats.md "Diseases: 200"].
- Issue 234 (loading MONDO synonyms) is blocked [source: file:sources/github/acme-disease-db/issue-234.md "labels: loader, blocked"] because Ann is waiting for Bob to merge the synonym-type schema change [source: file:sources/meetings/2026-11-18-weekly-sync.md "Ann can't start the MONDO loader until Bob merges the schema change for synonym types"].
- The December release moves to 12 Dec [source: file:sources/meetings/2026-11-18-weekly-sync.md "slip the December release to 12 Dec"].

## Risks

- Bob expects to merge the schema change by 20 Nov [source: file:sources/meetings/2026-11-18-weekly-sync.md "Bob expects to merge it by 20 Nov"].
- Carla has already approved the loader PR [source: file:sources/meetings/2026-11-18-weekly-sync.md "Carla approved the loader PR"].
- Loader work may slip into January [assessment].
```

The meeting notes it cites say:

```markdown
## Loader

- Ann can't start the MONDO loader until Bob merges the schema change for
  synonym types. Bob expects to merge it by 25 Nov.
- Carla will review the loader PR once it exists.
```

Run `validate text-file` with a regex for the marker. The reference is capture
group 1 and the excerpt is group 2:

```bash
linkml-reference-validator validate text-file reports/2026-11-monthly.md \
  --regex '\[source:[ \t]*(\S+)[ \t]+["“]([^"“”\n]+)["”]\]' \
  --ref-group 1 --text-group 2
```

Output (header trimmed):

```text
Found 6 match(es) to validate

Line 5: - The database now holds 200 diseases [source: file:sources/metrics/2026-11-30-d...
  ✓ VALID: Supporting text validated successfully in file:sources/metrics/2026-11-30-db-stats.md

Line 6: - Issue 234 (loading MONDO synonyms) is blocked [source: file:sources/github/acm...
  ✓ VALID: Supporting text validated successfully in file:sources/github/acme-disease-db/issue-234.md

Line 6: - Issue 234 (loading MONDO synonyms) is blocked [source: file:sources/github/acm...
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

The exit status is 1. One failure is a misremembered date. The other is an
approval that never happened: the notes say Carla *will* review the PR. If the
agent cites a meeting that never took place, the file doesn't exist and LRV
says so:

```text
  ✗ INVALID: Could not fetch reference: file:sources/meetings/2026-11-25-sync.md
```

The agent fixes each failure by going back to the source, never by editing the
excerpt until it passes. Then it reruns the check:

```text
Validation Summary:
  Total validations: 5
  Valid: 5
  Invalid: 0
  Errors: 0

✓ All validations passed!
```

## 4. What a pass means

| Problem | Caught by |
| --- | --- |
| Invented excerpt, or an excerpt from a different file | LRV: `not found as substring` |
| Wrong number, date or name inside the excerpt | LRV |
| Cited source doesn't exist | LRV: `Could not fetch reference` |
| Marker typo, an excerpt containing `"`, or a marker split across lines | Nothing: the regex skips it without a warning. See [the lint step](#5-the-regex-is-brittle-lint-for-it). |
| Bullet with no marker at all | The lint step. In running prose, only the PM's review. |
| Real excerpt, wrong claim | The PM's review |
| Claim tagged `[unsourced: <reason>]` that isn't true | The PM's review. LRV has nothing to check. |
| The source itself is wrong or out of date | Nobody. The snapshot's `retrieved` date makes it visible. |

The "real excerpt, wrong claim" row is the one to understand. This passes:

```markdown
- Bob will merge by 20 Nov [source: file:sources/meetings/2026-11-18-weekly-sync.md "Bob expects to merge it by 25 Nov"].
```

LRV checked the excerpt, not the sentence before it. That gap is why step 4 is
a human reading each claim beside its excerpt. An LLM check of whether the
excerpt supports the claim can flag cases like this, and the how-to offers it as
an [optional first pass](../how-to/check-markdown-reports.md#7-review-each-claim-beside-its-excerpt)
before the PM's review. But it's a second probabilistic check, not a guarantee,
so the PM still reads every row.

LRV catches the failure that worries PMs most: a confident, specific statement
with nothing behind it. What's left is a claim that misreads a real excerpt,
and the PM can spot that by reading the two side by side.

## 5. The regex is brittle: lint for it

`validate text-file` reports on the markers it extracts and says nothing about
the ones it doesn't. In a test file with 8 markers it found 5. These three were
skipped without a warning:

```markdown
- Case typo [Source: file:sources/meetings/2026-11-18-weekly-sync.md "Carla approved the loader PR"].
- Inner quote [source: file:sources/github/acme-disease-db/issue-234.md "the "synonym-type" schema change"].
- Hard wrapped [source: file:sources/meetings/2026-11-18-weekly-sync.md "Carla
  approved the loader PR"].
```

Two of those three excerpts are false. So the regex check needs a companion
that looks for anything resembling a marker and compares it with what the regex
found.

The companion is `report_claims.py`, a small script that lints markers, strips
them and builds a review table, using the same regex as the LRV command. Its
`lint` mode also fails on a bullet with no marker, `[assessment]` or
`[unsourced: ...]`, and on a report with no well-formed markers at all. The script, and
`check-report.sh`, which runs the lint and the LRV check together, are listed
in full in
[Checking a Markdown Report Against Local Sources](../how-to/check-markdown-reports.md#5-catch-markers-the-check-skips).
They're examples to copy into your project, not part of LRV itself. Ready-made
copies, with the hook script below and the how-to's example files, are in
[`examples/project-reports`](https://github.com/linkml/linkml-reference-validator/tree/main/examples/project-reports),
where LRV's tests run them.

On the 8-marker test file, where the three markers above are lines 6 to 8:

```bash
python3 scripts/report_claims.py lint reports/brittle.md
```

```text
reports/brittle.md: line 6: malformed [source: ...] marker (will not be checked)
reports/brittle.md: line 7: malformed [source: ...] marker (will not be checked)
reports/brittle.md: line 8: malformed [source: ...] marker (will not be checked)
```

### Run it automatically with a Claude Code hook

A Claude Code hook is a command that Claude Code itself runs at a fixed point,
such as after every file edit. The agent can't forget or skip it, as it might a
step in a skill. This hook checks a report each time the agent writes or edits
one, by running `scripts/check-report.sh` from the how-to. When the check
fails, the hook exits with status 2, and Claude Code passes the failures back
to the agent to fix. The hook script needs `jq`. In `.claude/settings.json`:

```json
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": "Write|Edit",
        "hooks": [
          { "type": "command", "command": "\"$CLAUDE_PROJECT_DIR\"/scripts/check-report-hook.sh" }
        ]
      }
    ]
  }
}
```

```bash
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
```

Tried on the example files: it exits 2 with the failures for the draft and for
the file with malformed markers. It exits 0 for the fixed report, and for files
outside the project's `reports/` folder, including a `reports/` folder nested
under `sources/`.

**This hook has a gap.** `Write|Edit` matches only Claude Code's file tools. If
the agent creates the report with a shell command, such as
`cat > reports/2026-11-monthly.md`, the hook doesn't run and the report isn't
checked. A Stop hook, which runs when the agent tries to finish, can close the
gap. It isn't given a file path, so its script has to find the reports to check
itself. The `check-report.sh … && … strip` command under
[Stakeholder copy](#stakeholder-copy) also checks the report again before
anything is sent.

## 6. Review and publish

### Review table

`review` mode gives the PM one row per claim to check by eye. A claim tagged
`[unsourced: ...]` gets a row too, with its reason in place of an excerpt:

| Line | Claim | Excerpt | Source |
| --- | --- | --- | --- |
| 5 | The database now holds 200 diseases | Diseases: 200 | `file:sources/metrics/2026-11-30-db-stats.md` |
| 6 | Issue 234 (loading MONDO synonyms) is blocked | labels: loader, blocked | `file:sources/github/acme-disease-db/issue-234.md` |
| 6 | because Ann is waiting for Bob to merge the synonym-type schema change | Ann can't start the MONDO loader until Bob merges the schema change for synonym types | `file:sources/meetings/2026-11-18-weekly-sync.md` |
| 7 | The December release moves to 12 Dec | slip the December release to 12 Dec | `file:sources/meetings/2026-11-18-weekly-sync.md` |
| 11 | Bob expects to merge the schema change by 25 Nov | Bob expects to merge it by 25 Nov | `file:sources/meetings/2026-11-18-weekly-sync.md` |

### Stakeholder copy

The copy that goes out is the checked report with the markers removed, and
nothing else changed. `strip` runs the lint but not LRV, so it's chained after
the full check, and a report that fails is never stripped:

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
```

**Use a script to strip, not the agent.** An agent asked to "tidy up the report
for stakeholders" will also rephrase it, and can put back exactly the kind of
claim you just checked. If the prose needs changing, change the checked report
and run the check again.

People edit the copy too, once it's in a Google Doc or an email. Before it goes
out, [compare the final text with a fresh copy](../how-to/check-markdown-reports.md#8-make-the-copy-to-send)
to catch edits nobody checked.

Other ways to publish, depending on the audience:

- **Strip** (above), for external stakeholders.
- **Footnotes**, for internal readers: replace each marker with `[^n]` and link
  the footnote to the snapshot's `source_url`. **Proposed.**
- **Keep the markers**, for the team, who may want to follow them.

### A skill for the agent (Proposed)

A skill puts the convention and the checks into one set of instructions the
agent follows every month. With it, the PM works in plain words ("draft the
November report", "check it", "make the stakeholder copy") and never types a
command. A draft:

```markdown
---
name: project-report-claims
description: Draft, check and publish project status reports whose factual statements carry [source: ...] markers checked by linkml-reference-validator. Use when writing a weekly or monthly report from meeting notes, GitHub issues, Google Docs exports or metrics snapshots, or when preparing the stakeholder copy of such a report.
---

# Project report claims

## Draft
- Cite only files under sources/. If a fact's source isn't there, ask the PM
  for a snapshot. Never cite a live document or your memory, and never write
  files in sources/ yourself.
- End every factual statement with [source: file:<path> "<excerpt>"]. Copy the
  excerpt from the file; never paraphrase inside the quotes.
- One marker per fact. A "because" sentence usually needs two.
- Tag opinions, forecasts and recommendations with [assessment].
- Tag a fact that no document records, such as "no reply yet", with
  [unsourced: <reason>]. Never use it for a claim that failed the check.
- Keep each paragraph or bullet on one line.

## Check
Run scripts/check-report.sh <report>. For each failure, reopen the source and
then fix the excerpt to the real wording, fix the claim to match the source,
or delete the claim. Never edit a snapshot to make a check pass. Rerun until
it passes.

## Hand over
Show the PM the output of `python3 scripts/report_claims.py review <report>`
and say how many claims were checked and how many statements are tagged
[assessment] or [unsourced: ...].

## Publish
Only after the PM has reviewed the table, run
`scripts/check-report.sh <report> && python3 scripts/report_claims.py strip <report> > <report-stem>.stakeholder.md`,
so a report that fails the check is never stripped.
Don't edit or rephrase the stripped copy. If the wording must change, change
the checked report and check again.
```

## What LRV could add

These would make the convention less fragile. None of them exist yet.

- **A built-in claim syntax** (for example `validate markdown`) so users don't
  have to write the regex. It could report malformed markers instead of
  skipping them, accept markers that wrap across lines, and count coverage. It
  could accept the bracket marker, the
  [span form](#why-a-regex-and-what-else-is-possible), or both.
- **A `gdrive:` reference prefix**: `gdrive:<fileId>` for a Doc, and something
  like `gdrive:<fileId>#<tab>` for one tab of a Sheet. It would look for an
  exported snapshot in a configured directory first, so v1
  `file:sources/gdrive/<fileId>--*.md` citations can switch over without other
  changes. Otherwise it would fetch the text itself, as Markdown for a Doc and
  as rows for a Sheet tab, which removes the manual export. It's a small source
  plugin of the kind LRV already has for DOIs and URLs. Tab names would need a
  form without spaces to fit in a marker.
- **A `gh:owner/repo#234` reference prefix** that reads the body, comments,
  labels and state as one text. A [`GHISSUE` source](#alternative-github-issues-fetched-live)
  can already read all of these except the comments.
- **Working in Google Docs directly:** markers in the doc, exported and checked,
  with failures posted back as comments on the doc.

## See also

- [Using Local Files and URLs](../how-to/use-local-files-and-urls.md)
- [Editorial Conventions](../concepts/editorial-conventions.md)
- [Adding a Custom Reference Source](../how-to/add-reference-source.md)
- [`validate text-file`](../reference/cli.md#validate-text-file)
