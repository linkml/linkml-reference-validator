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
