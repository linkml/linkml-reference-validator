"""Configured page sources: an HTML or XML page cited by a short identifier.

A ``sources:`` entry with ``format: html`` or ``format: xml`` builds a URL
from ``{id}`` and reads the response as a ``url:`` page is read (#179), so a
CFR section can be cited as ``CFR:872.3275`` rather than by its eCFR URL.

Examples:
    >>> from linkml_reference_validator.models import PageSourceConfig
    >>> source = PageSource(PageSourceConfig(
    ...     prefix="CFR",
    ...     url_template="https://www.ecfr.gov/api/renderer/v1/content/enhanced/current/title-21?section={id}",
    ...     format="html",
    ...     title="21 CFR {id}",
    ... ))
    >>> source.can_handle("CFR:872.3275")
    True
    >>> source.url_for("872.3275")
    'https://www.ecfr.gov/api/renderer/v1/content/enhanced/current/title-21?section=872.3275'
"""

import logging
import re
from typing import Optional
from urllib.parse import quote

from linkml_reference_validator.etl.sources.base import (
    ReferenceSource,
    ReferenceSourceRegistry,
)
from linkml_reference_validator.etl.sources.url import URLSource
from linkml_reference_validator.models import (
    PageSourceConfig,
    ReferenceContent,
    ReferenceValidationConfig,
)

logger = logging.getLogger(__name__)


class PageSource:
    """Fetch one page from a URL template and read it as ``url:`` reads a page.

    The cached entry has the reference's own id, the configured ``title``
    template (or the page's title, or its URL, as for ``url:``), and the page
    URL as ``full_text_url``. Its content type is ``url``, so it shares the
    ``url_source_version`` stamp and is refreshed when ``url:`` pages are.

    Examples:
        >>> from linkml_reference_validator.models import PageSourceConfig
        >>> source = PageSource(PageSourceConfig(
        ...     prefix="CFR", url_template="https://x/{id}", format="html",
        ...     id_patterns=[r"^\\d+\\.\\d+$"]))
        >>> source.can_handle("cfr:872.3275"), source.can_handle("872.3275")
        (True, True)
        >>> source.can_handle("PMID:1")
        False
    """

    def __init__(self, source_config: PageSourceConfig):
        """Initialize with a page source configuration."""
        self._config = source_config
        self._compiled_patterns = [re.compile(p) for p in source_config.id_patterns]

    def can_handle(self, reference_id: str) -> bool:
        """Match the configured prefix, or a bare id matching an ``id_patterns`` entry."""
        if re.match(
            rf"^{re.escape(self._config.prefix)}[:\s]", reference_id, re.IGNORECASE
        ):
            return True
        return any(compiled.match(reference_id) for compiled in self._compiled_patterns)

    def url_for(self, identifier: str) -> str:
        """The page URL for an identifier, from ``url_template``.

        The id is URL-encoded, keeping ``/`` and ``:`` for path-like ids, so it
        can't add a query parameter or a fragment of its own.

        Examples:
            >>> from linkml_reference_validator.models import PageSourceConfig
            >>> PageSource(PageSourceConfig(prefix="X", url_template="https://x/s?section={id}",
            ...     format="html")).url_for("872.3275&part=1")
            'https://x/s?section=872.3275%26part%3D1'
        """
        return self._config.url_template.format(id=quote(identifier, safe="/:"))

    def fetch(
        self, identifier: str, config: ReferenceValidationConfig
    ) -> Optional[ReferenceContent]:
        """Fetch and read the page for ``identifier`` (the id without its prefix).

        Returns:
            ReferenceContent if successful; None for a failed download, a
            non-200 answer, or a bot-challenge page, so a cached copy is used;
            None, unfetched, for an id with a ``.`` or ``..`` path segment.
        """
        identifier = identifier.strip()
        if any(segment in (".", "..") for segment in identifier.split("/")):
            # "/" is kept in the URL, so a dot segment would climb to another
            # path on the configured host.
            logger.warning(
                f"{self._config.prefix}:{identifier}: an id may not contain a '.' or '..' "
                "path segment; not fetched"
            )
            return None
        url = self.url_for(identifier)
        reference = URLSource().read_url(
            url,
            f"{self._config.prefix}:{identifier}",
            config,
            declared_format=self._config.format,
        )
        if reference is None:
            return None
        if self._config.title is not None:
            reference.title = self._config.title.format(id=identifier)
        reference.full_text_url = reference.full_text_url or url
        return reference


def register_page_source(source_config: PageSourceConfig) -> type[ReferenceSource]:
    """Register a page source from configuration, ahead of any built-in of its prefix.

    Examples:
        >>> from linkml_reference_validator.models import PageSourceConfig
        >>> saved = list(ReferenceSourceRegistry._sources)
        >>> cls = register_page_source(
        ...     PageSourceConfig(prefix="EXAMPLEPAGE", url_template="https://x/{id}", format="html"))
        >>> cls.prefix(), cls.can_handle("EXAMPLEPAGE:1")
        ('EXAMPLEPAGE', True)
        >>> ReferenceSourceRegistry._sources = saved
    """

    class DynamicPageSource(ReferenceSource):
        _source_config = source_config

        @classmethod
        def prefix(cls) -> str:
            return cls._source_config.prefix

        @classmethod
        def can_handle(cls, reference_id: str) -> bool:
            return PageSource(cls._source_config).can_handle(reference_id)

        def fetch(
            self, identifier: str, config: ReferenceValidationConfig
        ) -> Optional[ReferenceContent]:
            return PageSource(self._source_config).fetch(identifier, config)

    class_name = f"PageSource_{source_config.prefix}"
    DynamicPageSource.__name__ = class_name
    DynamicPageSource.__qualname__ = class_name
    # As for JSON API sources: a project's own definition of a prefix goes
    # ahead of a built-in of the same prefix.
    ReferenceSourceRegistry.register_override(DynamicPageSource)
    return DynamicPageSource
