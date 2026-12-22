"""Check that downloaded full text is the cited work, not another document (#193).

An index such as OpenAlex sometimes points a work at the wrong file: conference
slides for a journal article, an unrelated report for a lung paper. Cached as
full text, such a file lets a quote from the wrong document validate. So before
a downloaded document is accepted, its own text must name the work: its DOI, or
most of its title, near the start.

Only the start is read. A paper that cites the work names it too, in a
reference list near its end.
"""

import html
import re
from collections import Counter
from typing import Optional

from linkml_reference_validator.etl.identifiers import normalize_doi

#: The ``full_text_declined`` value for a document that is not the cited work.
IDENTITY_MISMATCH = "identity_mismatch"

#: How much of the start of a document is searched for the DOI and title. A
#: title page, a running header and a publisher's cover sheet fit well inside.
HEAD_CHARS = 15_000

#: Share of a title's informative words that must appear near the start, close
#: together: within a stretch of the text twice the title's length plus
#: :data:`TITLE_WINDOW_SLACK` words. A paper on a similar topic uses most of the
#: same words somewhere; only the paper itself has them side by side.
TITLE_WORD_SHARE = 0.8
TITLE_WINDOW_SLACK = 10

#: A title with fewer informative words than this could match many papers, so
#: it is not used to decline a document.
MIN_TITLE_WORDS = 4

_STOPWORDS = frozenset(
    "a an and are as at be by for from in into is it its of on or than that the "
    "their this to via vs was were which with without".split()
)


def _words(text: str, join_hyphens: bool = True) -> list[str]:
    """Normalized words of ``text``, joining words a PDF hyphenated across lines.

    A hyphen at a line end may also belong to a compound (``CCL2-`` then
    ``dependent``), so callers try the text both ways.

    Examples:
        >>> _words("Solid tu-\\nmors with RET, p<0.05 & α-catenin.")
        ['solid', 'tumors', 'with', 'ret', 'p', 'lt', '0.05', 'alpha', 'catenin']
        >>> _words("CCL2-\\ndependent", join_hyphens=False)
        ['ccl2', 'dependent']
    """
    # Imported here: the validator module imports the fetcher, which imports this.
    from linkml_reference_validator.validation.supporting_text_validator import (
        SupportingTextValidator,
    )

    if join_hyphens:
        text = re.sub(r"(\w)-[ \t]*\n\s*(\w)", r"\1\2", text)
    return SupportingTextValidator.normalize_text(text).split()


def _informative(words: list[str]) -> list[str]:
    """The words of a title that tell it apart from other titles.

    Examples:
        >>> _informative(["cancer", "statistics", "of", "the", "uk", "2020"])
        ['cancer', 'statistics', '2020']
    """
    return [word for word in words if len(word) > 2 and word not in _STOPWORDS]


def _plain_title(title: str) -> str:
    """A title without the markup and entities Crossref and PubMed put in it.

    Examples:
        >>> _plain_title("Loss of <i>PTEN</i> &amp; AKT")
        'Loss of  PTEN  & AKT'
    """
    return html.unescape(re.sub(r"<[^>\n]+>", " ", title))


def _is_translated(title: str) -> bool:
    """Whether a title is PubMed's bracketed English translation of a foreign one.

    A title that merely starts and ends with brackets, such as ``[18F]FDG ...
    [corrected]``, counts too. That only skips the check, never declines a file.

    Examples:
        >>> _is_translated("[Treatment of hepatitis C in Germany].")
        True
        >>> _is_translated("[18F]FDG uptake in pancreatic cancer")
        False
    """
    stripped = title.strip()
    return stripped.startswith("[") and stripped.rstrip(".").endswith("]")


def _doi_in(bare_doi: str, text: str) -> bool:
    """Whether ``text`` prints the DOI, allowing line breaks inside it.

    The DOI must end there: it may not be the start of a longer DOI. A full
    stop ending a sentence is fine.

    Examples:
        >>> _doi_in("10.1/ab-1", "See doi:10.1/AB-\\n1. Received")
        True
        >>> _doi_in("10.1/ab-1", "See doi:10.1/ab-12")
        False
        >>> _doi_in("10.1/ab-1", "See doi:10.1/ab-1.x")
        False
    """
    pattern = r"\s*".join(map(re.escape, bare_doi)) + r"(?![\w/-]|\.\w)"
    return re.search(pattern, text, re.IGNORECASE) is not None


def _title_in(title_words: list[str], text_words: list[str], window: int) -> bool:
    """Whether most of ``title_words`` occur together within ``window`` words of the text.

    Examples:
        >>> title = ["sharing", "research", "data", "citation", "rate"]
        >>> _title_in(title, "we found sharing research data raised citation rate".split(), 20)
        True
        >>> scattered = ("sharing " + "x " * 40 + "research data " + "y " * 40
        ...              + "citation rate").split()
        >>> _title_in(title, scattered, 20)
        False
    """
    wanted = set(title_words)
    needed = TITLE_WORD_SHARE * len(wanted)
    seen: Counter[str] = Counter()
    for index, word in enumerate(text_words):
        if word in wanted:
            seen[word] += 1
        if index >= window:
            old = text_words[index - window]
            if old in wanted:
                seen[old] -= 1
                if not seen[old]:
                    del seen[old]
        if len(seen) >= needed:
            return True
    return False


def identity_problem(
    body: str,
    doi: Optional[str] = None,
    title: Optional[str] = None,
    evidence: str = "",
) -> Optional[str]:
    """Why ``body`` is not the work with this DOI and title, or None if it may be.

    The document passes if its start prints the DOI (whitespace removed, since
    PDF text breaks lines inside it), or holds most of the title's informative
    words close together. It is declined only when the title is long enough to tell papers
    apart and neither is found: many real PDFs print no DOI, so a missing DOI
    alone proves nothing. A title in square brackets is PubMed's translation of
    a non-English title, which the document would not contain, so it is not
    used either.

    Args:
        body: The downloaded document's text, without any abstract added to it
        doi: The cited work's DOI, if known
        title: The cited work's title, if known
        evidence: Further text the document gives about itself, such as a web
            page's ``citation_doi`` and ``citation_title`` tags

    Returns:
        A short explanation, or None if the document may be the cited work

    Examples:
        >>> title = "Diverse injury pathways induce alveolar epithelial cell CCL2/12"
        >>> identity_problem("Rapport de recherche. Ergonomie des interfaces.", title=title)
        'neither the DOI nor the title appears near the start of the document'
        >>> identity_problem("Diverse injury pathways induce alveolar epithelial "
        ...                  "cell CCL2/12, which promotes lung fibrosis", title=title) is None
        True
        >>> identity_problem("Slides. doi: 10.1186/S12890-\\n024-03371-5",
        ...                  doi="10.1186/s12890-024-03371-5", title=title) is None
        True
        >>> identity_problem("Anything at all", doi="10.1/x", title=None) is None
        True
    """
    head = f"{evidence}\n{body[:HEAD_CHARS]}"

    bare_doi = normalize_doi(doi)
    if bare_doi and _doi_in(bare_doi, head):
        return None

    if not title or _is_translated(title):
        return None
    all_title_words = _words(_plain_title(title))
    title_words = _informative(all_title_words)
    if len(set(title_words)) < MIN_TITLE_WORDS:
        return None
    window = 2 * len(all_title_words) + TITLE_WINDOW_SLACK
    if any(
        _title_in(title_words, _words(head, join_hyphens=join), window)
        for join in (True, False)
    ):
        return None
    return "neither the DOI nor the title appears near the start of the document"
