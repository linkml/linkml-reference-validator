"""Build cross-walked identifiers for a reference.

Most identifier data is already present on the fetched ReferenceContent (the DOI is
returned by PubMed esummary and set by the DOI source). PMC ID resolution is done
lazily inside the PMC provider, so it is not performed here.
"""

import logging
import re
from typing import Optional
from urllib.parse import quote

from linkml_reference_validator.models import (
    REFERENCE_PREFIX_PATTERN,
    ReferenceContent,
    ReferenceIdentifiers,
)

logger = logging.getLogger(__name__)


def normalize_doi(value: Optional[str]) -> Optional[str]:
    """Return a lowercase bare DOI suitable for exact identity matching.

    Examples:
        >>> normalize_doi(" https://doi.org/10.1000/Example ")
        '10.1000/example'
        >>> normalize_doi("doi:10.1000/ABC")
        '10.1000/abc'
        >>> normalize_doi(None) is None
        True
    """
    if not value:
        return None
    normalized = value.strip().lower()
    normalized = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", normalized)
    normalized = re.sub(r"^doi\s*:\s*", "", normalized)
    return normalized or None


def doi_url_path(doi: str) -> str:
    """Percent-encode a DOI for use as a URL path segment.

    A DOI may contain ``#``, ``?`` and other characters that end a URL path:
    SICI-style Wiley DOIs use ``#`` as a check character, and interpolated raw,
    ``...CO;2-#`` would be requested as ``...CO;2-`` (#137). The ``/`` between
    prefix and suffix is kept, which Crossref, DataCite, OpenAlex and Unpaywall
    all accept, as they accept the percent-encoded rest. A ``%`` is encoded too,
    since a DOI may legitimately contain one, so a DOI given already
    percent-encoded is encoded twice: give DOIs as registered, not URL-escaped.

    Examples:
        >>> doi_url_path("10.1000/xyz123")
        '10.1000/xyz123'
        >>> doi_url_path("10.1002/(SICI)1097-4636(199706)35:4<461::AID-JBM6>3.0.CO;2-#")
        '10.1002/%28SICI%291097-4636%28199706%2935%3A4%3C461%3A%3AAID-JBM6%3E3.0.CO%3B2-%23'
        >>> doi_url_path("10.1234/a?b=c")
        '10.1234/a%3Fb%3Dc'
    """
    return quote(doi, safe="/")


def _split_reference_id(reference_id: str) -> tuple[Optional[str], Optional[str]]:
    """Split a reference id into (prefix, identifier).

    Examples:
        >>> _split_reference_id("PMID:123")
        ('PMID', '123')
        >>> _split_reference_id("url:https://x/y")
        ('url', 'https://x/y')
        >>> _split_reference_id("FDA_510K:K223182")
        ('FDA_510K', 'K223182')
        >>> _split_reference_id("nope")
        (None, None)
    """
    match = re.match(rf"^({REFERENCE_PREFIX_PATTERN}):(.+)$", reference_id.strip())
    if match:
        return match.group(1), match.group(2)
    return None, None


def build_identifiers(content: ReferenceContent) -> ReferenceIdentifiers:
    """Build ReferenceIdentifiers from a fetched ReferenceContent.

    Examples:
        >>> from linkml_reference_validator.models import ReferenceContent
        >>> ids = build_identifiers(ReferenceContent(reference_id="PMID:9", doi="10.1/z"))
        >>> ids.pmid, ids.doi
        ('9', '10.1/z')
        >>> build_identifiers(ReferenceContent(reference_id="PPR:PPR42")).pprid
        'PPR42'
        >>> build_identifiers(ReferenceContent(
        ...     reference_id="PMID:20301710",
        ...     metadata={"bookshelf_accession": "NBK1538", "bookshelf_part": "gene/men1"},
        ... )).bookshelf_part
        'gene/men1'
    """
    prefix, identifier = _split_reference_id(content.reference_id)

    metadata = content.metadata or {}
    ids = ReferenceIdentifiers(
        doi=content.doi or None,
        is_preprint=content.is_preprint,
        # Set by PMIDSource on a fresh fetch; not stored in the cache file.
        bookshelf_accession=metadata.get("bookshelf_accession"),
        bookshelf_part=metadata.get("bookshelf_part"),
    )

    if prefix and identifier:
        upper = prefix.upper()
        if upper == "PMID":
            ids.pmid = identifier
        elif upper == "PMCID":
            ids.pmcid = identifier
        elif upper == "PPR":
            ids.pprid = identifier
        elif upper == "DOI" and not ids.doi:
            ids.doi = identifier
        elif prefix.lower() == "url":
            ids.url = identifier

    return ids
