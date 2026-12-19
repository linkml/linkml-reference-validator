"""Tests for the project-reports example in examples/project-reports.

The example is the project that the how-to guide
docs/how-to/check-markdown-reports.md walks through: three markdown sources, a
report whose claims carry [source: ...] markers, and the helper scripts
report_claims.py, check-report.sh and check-report-hook.sh.

These tests check two things:

- The files in the example are identical to the listings in the docs, so a
  reader who copies from either gets the same thing.
- Running the scripts and the real CLI on the example gives the output the
  docs show, so the docs can't drift from what the tools do.

Each test that runs a command works on a copy of the example in tmp_path.
"""

import importlib.util
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parent.parent
EXAMPLE = REPO / "examples" / "project-reports"
HOW_TO = REPO / "docs" / "how-to" / "check-markdown-reports.md"
USE_CASE = REPO / "docs" / "use-cases" / "project-reports.md"

# The --regex that check-report.sh and the how-to pass to `validate text-file`.
MARKER_REGEX = r'\[source:[ \t]*(\S+)[ \t]+["“]([^"“”\n]+)["”]\]'

FENCE = re.compile(r"^```(\w*)\n(.*?)^```$", re.MULTILINE | re.DOTALL)


def fenced_blocks(markdown: str) -> list[tuple[str, str]]:
    """Return (language, body) for each fenced code block, in order.

    >>> fenced_blocks("Intro\\n\\n```bash\\necho hi\\n```\\n")
    [('bash', 'echo hi\\n')]
    """
    return [(m.group(1), m.group(2)) for m in FENCE.finditer(markdown)]


def doc_block(
    doc: Path, lang: str, first_line: str, containing: str = "", excluding: str = ""
) -> str:
    """Return the one fenced block in doc with this language and first line.

    ``containing`` and ``excluding`` tell apart blocks that start the same way,
    such as the draft report and its stakeholder copy.
    """
    matches = [
        body
        for block_lang, body in fenced_blocks(doc.read_text(encoding="utf-8"))
        if block_lang == lang
        and body.startswith(first_line)
        and containing in body
        and not (excluding and excluding in body)
    ]
    assert len(matches) == 1, f"expected one {lang} block starting {first_line!r} in {doc.name}"
    return matches[0]


def stakeholder_copy() -> str:
    """The stakeholder copy shown in step 8 of the how-to."""
    return doc_block(HOW_TO, "markdown", "# Disease DB: November 2026 report", excluding="[source:")


def doc_table(doc: Path, header: str) -> str:
    """Return the markdown table in doc that starts with this header row."""
    lines = doc.read_text(encoding="utf-8").splitlines()
    start = lines.index(header)
    end = start
    while end < len(lines) and lines[end].startswith("|"):
        end += 1
    return "\n".join(lines[start:end]) + "\n"


# Example file -> (doc, language, first line, text it must contain).
LISTINGS = {
    "sources/meetings/2026-11-18-weekly-sync.md": (
        HOW_TO,
        "markdown",
        "# Weekly sync, 18 Nov 2026",
        "",
    ),
    "sources/issues/issue-234.md": (HOW_TO, "markdown", "# Load MONDO synonyms (#234)", ""),
    "sources/metrics/2026-11-30-db-stats.md": (
        HOW_TO,
        "markdown",
        "# Database statistics, 30 Nov 2026",
        "",
    ),
    "drafts/2026-11-monthly.md": (
        HOW_TO,
        "markdown",
        "# Disease DB: November 2026 report",
        "[source:",
    ),
    "drafts/skipped.md": (HOW_TO, "markdown", "- [Source:", ""),
    "scripts/report_claims.py": (HOW_TO, "python", '"""Lint, strip, or tabulate', ""),
    "scripts/check-report.sh": (HOW_TO, "bash", "#!/usr/bin/env bash\n# Usage:", ""),
    "scripts/check-report-hook.sh": (
        USE_CASE,
        "bash",
        "#!/usr/bin/env bash\n# scripts/check-report-hook.sh",
        "",
    ),
}


@pytest.mark.parametrize("relpath", sorted(LISTINGS))
def test_example_file_matches_doc_listing(relpath: str) -> None:
    """Each example file is identical to the listing of it in the docs."""
    doc, lang, first_line, containing = LISTINGS[relpath]
    expected = doc_block(doc, lang, first_line, containing)
    assert (EXAMPLE / relpath).read_text(encoding="utf-8") == expected


def test_fixed_report_is_the_draft_with_the_step_4_fixes() -> None:
    """The finished report is the draft with the two corrections from step 4.

    Step 4 corrects Bob's date in the claim and the excerpt, and deletes the
    claim that Carla approved the loader PR. Nothing else changes.
    """
    draft = (EXAMPLE / "drafts" / "2026-11-monthly.md").read_text(encoding="utf-8")
    fixed = (EXAMPLE / "reports" / "2026-11-monthly.md").read_text(encoding="utf-8")
    expected = "".join(
        line.replace("by 20 Nov", "by 25 Nov")
        for line in draft.splitlines(keepends=True)
        if "Carla has already approved" not in line
    )
    assert fixed == expected


@pytest.mark.parametrize(
    "script", ["scripts/check-report.sh", "scripts/check-report-hook.sh"]
)
def test_shell_scripts_are_executable(script: str) -> None:
    """The how-to says to chmod +x the shell scripts, so the example ships them that way."""
    assert os.access(EXAMPLE / script, os.X_OK)


# --- Running the example ----------------------------------------------------


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A copy of the example project to run commands in."""
    copy = tmp_path / "my-project"
    shutil.copytree(EXAMPLE, copy)
    return copy


def run(project: Path, *args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    """Run a command from the project root, with this venv's CLI on the PATH."""
    env = {k: v for k, v in os.environ.items() if k not in ("FORCE_COLOR", "CLAUDE_PROJECT_DIR")}
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    env["NO_COLOR"] = "1"
    return subprocess.run(
        list(args),
        cwd=project,
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def validate(project: Path, report: str) -> subprocess.CompletedProcess[str]:
    """Run the step 3 command on a report."""
    return run(
        project,
        "linkml-reference-validator",
        "validate",
        "text-file",
        report,
        "--regex",
        MARKER_REGEX,
        "--ref-group",
        "1",
        "--text-group",
        "2",
    )


def use_draft_as_report(project: Path, draft: str, report: str) -> None:
    """Put a draft where the how-to has it, so commands match the docs exactly."""
    shutil.copy(project / "drafts" / draft, project / "reports" / report)


def test_step_3_output_matches_the_docs(project: Path) -> None:
    """The check finds the two wrong claims in the draft, as the how-to shows."""
    use_draft_as_report(project, "2026-11-monthly.md", "2026-11-monthly.md")
    result = validate(project, "reports/2026-11-monthly.md")
    shown = doc_block(HOW_TO, "text", "Found 6 match(es) to validate")
    assert result.returncode == 1
    assert result.stdout.endswith(shown)


def test_step_4_rerun_passes(project: Path) -> None:
    """After the fixes, every marker in the report passes."""
    result = validate(project, "reports/2026-11-monthly.md")
    shown = doc_block(HOW_TO, "text", "Validation Summary:\n  Total validations: 5")
    assert result.returncode == 0
    assert result.stdout.endswith(shown)


def test_step_5_lint_output_matches_the_docs(project: Path) -> None:
    """lint reports the three markers the check would skip."""
    use_draft_as_report(project, "skipped.md", "skipped.md")
    result = run(project, "python3", "scripts/report_claims.py", "lint", "reports/skipped.md")
    assert result.returncode == 1
    assert result.stderr == doc_block(HOW_TO, "text", "reports/skipped.md: line 1:")
    assert result.stdout == ""


def test_step_7_review_table_matches_the_docs(project: Path) -> None:
    """review prints the table shown in step 7."""
    result = run(project, "python3", "scripts/report_claims.py", "review", "reports/2026-11-monthly.md")
    assert result.returncode == 0
    assert result.stdout == doc_table(HOW_TO, "| Line | Claim | Excerpt | Source |")


def test_step_8_stakeholder_copy_matches_the_docs(project: Path) -> None:
    """The step 8 command writes the stakeholder copy shown in the how-to."""
    command = doc_block(HOW_TO, "bash", "scripts/check-report.sh reports/2026-11-monthly.md &&")
    result = run(project, "bash", "-c", command)
    assert result.returncode == 0, result.stdout + result.stderr
    copy = project / "reports" / "2026-11-monthly.stakeholder.md"
    assert copy.read_text(encoding="utf-8") == stakeholder_copy()


def test_step_8_writes_no_copy_of_a_failing_report(project: Path) -> None:
    """A report that fails the check is never stripped."""
    use_draft_as_report(project, "2026-11-monthly.md", "2026-11-monthly.md")
    command = doc_block(HOW_TO, "bash", "scripts/check-report.sh reports/2026-11-monthly.md &&")
    result = run(project, "bash", "-c", command)
    assert result.returncode != 0
    assert not (project / "reports" / "2026-11-monthly.stakeholder.md").exists()


@pytest.mark.parametrize(
    ("edit", "same"),
    [
        (lambda text: text, True),
        (lambda text: text.replace("12 Dec", "15 Dec"), False),
    ],
)
def test_step_8_diff_catches_later_edits(
    project: Path, edit: Callable[[str], str], same: bool
) -> None:
    """The comparison in step 8 is silent for an unchanged copy and shows an edit."""
    downloaded = project / "downloaded.md"
    downloaded.write_text(edit(stakeholder_copy()), encoding="utf-8")
    command = doc_block(HOW_TO, "bash", "python3 scripts/report_claims.py strip")
    command = command.replace("~/Downloads/2026-11-monthly.md", str(downloaded))
    result = run(project, "bash", "-c", command)
    assert (result.returncode == 0) is same
    assert (result.stdout == "") is same


@pytest.mark.parametrize(
    ("draft", "fails_in"),
    [("2026-11-monthly.md", "Invalid: 2"), ("skipped.md", "malformed [source: ...] marker")],
)
def test_check_report_sh_fails_on_drafts(project: Path, draft: str, fails_in: str) -> None:
    """check-report.sh fails when either the lint or the LRV check fails."""
    result = run(project, "scripts/check-report.sh", f"drafts/{draft}")
    assert result.returncode == 1
    assert fails_in in result.stdout + result.stderr


def test_check_report_sh_works_from_another_directory(project: Path) -> None:
    """check-report.sh moves to the project root, so file: paths resolve from anywhere."""
    report = project / "reports" / "2026-11-monthly.md"
    result = run(project / "sources", "../scripts/check-report.sh", str(report))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "All validations passed" in result.stdout


# --- The Claude Code hook ----------------------------------------------------

needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="the hook script needs jq")


def run_hook(project: Path, file_path: str) -> subprocess.CompletedProcess[str]:
    """Call the hook the way Claude Code does after a Write or Edit."""
    payload = '{"tool_name": "Write", "tool_input": {"file_path": "%s"}}' % file_path
    return run(project, "scripts/check-report-hook.sh", stdin=payload)


@needs_jq
@pytest.mark.parametrize("relative", [True, False])
def test_hook_blocks_a_failing_report(project: Path, relative: bool) -> None:
    """The hook exits 2, with the failures on stderr, for a report that fails."""
    use_draft_as_report(project, "2026-11-monthly.md", "2026-11-monthly.md")
    path = "reports/2026-11-monthly.md" if relative else str(project / "reports" / "2026-11-monthly.md")
    result = run_hook(project, path)
    assert result.returncode == 2
    assert "Invalid: 2" in result.stderr


@needs_jq
def test_hook_passes_a_good_report(project: Path) -> None:
    """The hook exits 0 for a report that passes."""
    assert run_hook(project, str(project / "reports" / "2026-11-monthly.md")).returncode == 0


@needs_jq
@pytest.mark.parametrize(
    "path",
    [
        "reports/2026-11-monthly.stakeholder.md",
        "sources/meetings/2026-11-18-weekly-sync.md",
        "sources/reports/notes.md",
        "drafts/2026-11-monthly.md",
    ],
)
def test_hook_ignores_other_files(project: Path, path: str) -> None:
    """The hook checks only reports in the project's reports/ folder."""
    assert run_hook(project, str(project / path)).returncode == 0


# --- report_claims.py edge cases --------------------------------------------


@pytest.fixture(scope="module")
def report_claims() -> ModuleType:
    """Import scripts/report_claims.py from the example."""
    spec = importlib.util.spec_from_file_location(
        "report_claims", EXAMPLE / "scripts" / "report_claims.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GOOD = '- A claim [source: file:sources/a.md "some words"].\n'


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        ('- Typo [Source: file:a.md "x"].', "malformed [source: ...] marker"),
        ('- No colon [source file:a.md "x"].', "malformed [source: ...] marker"),
        ('- Inner quote [source: file:a.md "the "x" y"].', "malformed [source: ...] marker"),
        ("- Empty reason [unsourced: ].", "malformed [unsourced: <reason>] tag"),
        ("- No colon [unsourced no reply].", "malformed [unsourced: <reason>] tag"),
        ("- Bracket [unsourced: see [1] below].", "malformed [unsourced: <reason>] tag"),
        ("- A bullet with nothing.", "bullet has no [source: ...]"),
    ],
)
def test_lint_flags(report_claims: ModuleType, line: str, problem: str) -> None:
    """lint reports each kind of problem, on the right line."""
    problems = report_claims.lint(GOOD + line + "\n")
    assert any(p.startswith("line 2: " + problem) for p in problems), problems


@pytest.mark.parametrize(
    "line",
    [
        "- See the [Source code](https://example.com) [assessment].",
        "- Waiting on a reply [unsourced: asked by email, no reply yet].",
        "Prose that isn't a bullet needs no tag.",
    ],
)
def test_lint_accepts(report_claims: ModuleType, line: str) -> None:
    """lint accepts links, tagged bullets and prose."""
    assert report_claims.lint(GOOD + line + "\n") == []


def test_lint_fails_a_report_with_no_markers(report_claims: ModuleType) -> None:
    """A report the check would pass with 'No matches found' fails the lint."""
    problems = report_claims.lint("- An opinion [assessment].\n")
    assert problems == ["no well-formed [source: ...] markers, so nothing would be checked"]


def test_review_gives_one_row_per_marker_in_order(report_claims: ModuleType) -> None:
    """Each marker or unsourced tag on a line gets its own row, with pipes escaped."""
    text = '- A | B [source: file:a.md "x | y"] and C [unsourced: no record].\n'
    rows = report_claims.review(text).splitlines()[2:]
    assert rows == [
        "| 1 | A \\| B | x \\| y | `file:a.md` |",
        "| 1 | and C | None: no record | **Unsourced** |",
    ]


def test_strip_removes_markers_and_tags_only(report_claims: ModuleType) -> None:
    """strip leaves the prose exactly as written."""
    text = (
        '- A claim [source: file:a.md "x"].\n'
        "- An opinion [assessment].\n"
        "- A fact [unsourced: no record].\n"
    )
    assert report_claims.strip(text) == "- A claim.\n- An opinion.\n- A fact.\n"


@pytest.mark.parametrize("args", [[], ["check", "reports/2026-11-monthly.md"], ["lint"]])
def test_report_claims_usage(project: Path, args: list[str]) -> None:
    """A missing or mistyped mode stops with the usage message."""
    result = run(project, "python3", "scripts/report_claims.py", *args)
    assert result.returncode == 1
    assert "usage: report_claims.py {lint|strip|review} REPORT.md" in result.stderr


@pytest.mark.parametrize("mode", ["strip", "review"])
def test_strip_and_review_refuse_a_report_that_fails_lint(project: Path, mode: str) -> None:
    """strip and review print nothing for a report that fails the lint."""
    result = run(project, "python3", "scripts/report_claims.py", mode, "drafts/skipped.md")
    assert result.returncode == 1
    assert result.stdout == ""
