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
from typing import Optional

from linkml_reference_validator.etl.identifiers import normalize_doi

#: The ``full_text_declined`` value for a document that is not the cited work.
IDENTITY_MISMATCH = "identity_mismatch"

#: How much of the start of a document is searched for the DOI and title. A
#: title page, a running header and a publisher's cover sheet fit well inside.
HEAD_CHARS = 15_000

#: Share of a title's informative words that must appear near the start.
TITLE_WORD_SHARE = 0.8

#: A title with fewer informative words than this could match many papers, so
#: it is not used to decline a document.
MIN_TITLE_WORDS = 4

_STOPWORDS = frozenset(
    "a an and are as at be by for from in into is it its of on or than that the "
    "their this to via vs was were which with without".split()
)


def _words(text: str) -> list[str]:
    """Normalized words of ``text``, joining words a PDF hyphenated across lines.

    Examples:
        >>> _words("Solid tu-\\nmors with <i>RET</i> &amp; α-catenin.")
        ['solid', 'tumors', 'with', 'ret', 'alpha', 'catenin']
    """
    # Imported here: the validator module imports the fetcher, which imports this.
    from linkml_reference_validator.validation.supporting_text_validator import (
        SupportingTextValidator,
    )

    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"(\w)-[ \t]*\n\s*(\w)", r"\1\2", text)
    return SupportingTextValidator.normalize_text(text).split()


def _informative(words: list[str]) -> list[str]:
    """The words of a title that tell it apart from other titles.

    Examples:
        >>> _informative(["cancer", "statistics", "of", "the", "uk", "2020"])
        ['cancer', 'statistics', '2020']
    """
    return [word for word in words if len(word) > 2 and word not in _STOPWORDS]


def identity_problem(
    body: str,
    doi: Optional[str] = None,
    title: Optional[str] = None,
    evidence: str = "",
) -> Optional[str]:
    """Why ``body`` is not the work with this DOI and title, or None if it may be.

    The document passes if its start prints the DOI (whitespace removed, since
    PDF text breaks lines inside it), or holds most of the title's informative
    words. It is declined only when the title is long enough to tell papers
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
    if bare_doi and bare_doi in re.sub(r"\s+", "", head.lower()):
        return None

    if not title or title.strip().startswith("["):
        return None
    title_words = _informative(_words(title))
    if len(title_words) < MIN_TITLE_WORDS:
        return None
    head_words = set(_words(head))
    found = sum(word in head_words for word in title_words)
    if found >= TITLE_WORD_SHARE * len(title_words):
        return None
    return "neither the DOI nor the title appears near the start of the document"
