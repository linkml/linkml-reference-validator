"""A PubMed book keeps its publisher, collection and publication types (#183).

A whole-book record such as a NICE guideline has no authors and no journal, so
without these fields nothing in its cache file shows it is a book.

Fixtures are real NCBI data: the PubMed record and esummary for PMID:31909928
(NICE NG144, a whole book) and PMID:20301710 (a GeneReviews chapter). Network
calls go to a local HTTP server, never mocks.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import pytest
from bs4 import BeautifulSoup
from Bio import Entrez
from Bio.Entrez import Parser
from typer.testing import CliRunner

from linkml_reference_validator.cache import CacheFrontmatter
from linkml_reference_validator.cli import app
from linkml_reference_validator.etl.reference_fetcher import (
    ReferenceFetcher,
    _load_frontmatter_mapping,
)
from linkml_reference_validator.etl.sources.pmid import PMIDSource
from linkml_reference_validator.models import ReferenceValidationConfig

FIXTURES = Path(__file__).parent / "fixtures" / "bookshelf"
NICE = "31909928"
GENEREVIEWS = "20301710"
NICE_COLLECTION = "National Institute for Health and Care Excellence: Guidelines"


def fixture_xml(kind: str, pmid: str) -> bytes:
    """The fixture PubMed ``kind`` ("pubmed" or "esummary") record for ``pmid``."""
    return (FIXTURES / f"{kind}_{pmid}.xml").read_bytes()


@pytest.fixture
def config(tmp_path):
    """Abstracts only: the full-text chain is not what these tests are about."""
    return ReferenceValidationConfig(
        cache_dir=tmp_path / "cache", rate_limit_delay=0.0, full_text_providers=[]
    )


@pytest.fixture
def ncbi(monkeypatch):
    """Answer Entrez esummary/efetch for the fixture PMIDs over real HTTP."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server's naming
            parts = urlsplit(self.path)
            endpoint = parts.path.rsplit("/", 1)[-1]
            pmid = NICE if NICE in parts.query else GENEREVIEWS
            kind = "esummary" if endpoint == "esummary.fcgi" else "pubmed"
            payload = fixture_xml(kind, pmid)
            self.send_response(200)
            self.send_header("Content-Type", "text/xml")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def local_urlopen(request):
        parts = urlsplit(request.full_url)
        query = parts.query or (request.data or b"").decode()
        return urlopen(
            Request(f"http://127.0.0.1:{server.server_port}{parts.path}?{query}"),
            timeout=5,
        )

    def forbid_dtd_network(*args, **kwargs):
        pytest.fail("Entrez parser attempted an external DTD request")

    monkeypatch.setattr(Parser, "urlopen", forbid_dtd_network)
    monkeypatch.setattr(Entrez, "urlopen", local_urlopen)
    yield
    server.shutdown()
    server.server_close()


def cached_frontmatter(config: ReferenceValidationConfig, pmid: str) -> dict:
    """The parsed header of the cache file written for ``pmid``."""
    text = (config.get_cache_dir() / f"PMID_{pmid}.md").read_text(encoding="utf-8")
    header = text.split("---\n")[1]
    mapping = _load_frontmatter_mapping(header)
    assert mapping is not None
    CacheFrontmatter.model_validate(mapping)
    return mapping


# --- parsing ---------------------------------------------------------------


def test_a_whole_book_names_its_publisher_and_collection():
    soup = BeautifulSoup(fixture_xml("pubmed", NICE), "xml")
    assert PMIDSource._parse_book_metadata(soup) == {
        "publisher": "National Institute for Health and Care Excellence (NICE)",
        "publisher_location": "London",
        "collection": NICE_COLLECTION,
    }


def test_a_chapter_names_its_book_publisher():
    soup = BeautifulSoup(fixture_xml("pubmed", GENEREVIEWS), "xml")
    assert PMIDSource._parse_book_metadata(soup) == {
        "publisher": "University of Washington, Seattle",
        "publisher_location": "Seattle (WA)",
    }


def test_a_journal_article_has_no_book_metadata():
    soup = BeautifulSoup(
        b"<PubmedArticleSet><PubmedArticle/></PubmedArticleSet>", "xml"
    )
    assert PMIDSource._parse_book_metadata(soup) == {}


@pytest.mark.parametrize(
    "pmid,expected",
    [(NICE, ["Review", "Practice Guideline"]), (GENEREVIEWS, ["Review"])],
)
def test_a_book_keeps_its_publication_types(pmid, expected):
    """A book's types sit straight under BookDocument, with no list around them."""
    soup = BeautifulSoup(fixture_xml("pubmed", pmid), "xml")
    assert PMIDSource()._parse_publication_types(soup) == expected


def test_a_journal_article_keeps_only_its_listed_types():
    """Types come from the list alone, not from anywhere else in the record."""
    soup = BeautifulSoup(
        b"<PubmedArticleSet><PubmedArticle><MedlineCitation><Article>"
        b"<PublicationTypeList>"
        b'<PublicationType UI="D016428">Journal Article</PublicationType>'
        b'<PublicationType UI="D016454">Review</PublicationType>'
        b"</PublicationTypeList></Article>"
        b"<CommentsCorrectionsList><CommentsCorrections>"
        b"<PublicationType>Comment</PublicationType>"
        b"</CommentsCorrections></CommentsCorrectionsList>"
        b"</MedlineCitation></PubmedArticle></PubmedArticleSet>",
        "xml",
    )
    assert PMIDSource()._parse_publication_types(soup) == ["Journal Article", "Review"]


# --- the cache file --------------------------------------------------------


def test_a_nice_guideline_is_recognisable_as_a_book_in_its_cache(ncbi, config):
    """The issue's case: no authors, no journal, but the file still says what it is."""
    ReferenceFetcher(config).fetch(f"PMID:{NICE}")
    header = cached_frontmatter(config, NICE)

    assert (
        header["publisher"]
        == "National Institute for Health and Care Excellence (NICE)"
    )
    assert header["publisher_location"] == "London"
    assert header["collection"] == NICE_COLLECTION
    assert header["publication_types"] == ["Review", "Practice Guideline"]
    assert header["title"] == "Cannabis-based medicinal products"
    assert "authors" not in header and "journal" not in header


def test_a_chapter_cache_names_the_publisher(ncbi, config):
    ReferenceFetcher(config).fetch(f"PMID:{GENEREVIEWS}")
    header = cached_frontmatter(config, GENEREVIEWS)

    assert header["publisher"] == "University of Washington, Seattle"
    assert "collection" not in header


def test_book_metadata_survives_reload_and_rewrite(ncbi, config):
    """Read back by a new fetcher and saved again, nothing is lost."""
    ReferenceFetcher(config).fetch(f"PMID:{NICE}")
    reloaded = ReferenceFetcher(config).fetch(f"PMID:{NICE}")

    assert (
        reloaded.publisher == "National Institute for Health and Care Excellence (NICE)"
    )
    assert reloaded.publisher_location == "London"
    assert reloaded.collection == NICE_COLLECTION

    ReferenceFetcher(config)._save_to_disk(reloaded)
    assert cached_frontmatter(config, NICE)["collection"] == NICE_COLLECTION


def test_lookup_shows_the_book_metadata(ncbi, config, tmp_path):
    # No full-text chain, as in the config fixture: PMC would ask for links.
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        "validation:\n  full_text_providers: []\n  rate_limit_delay: 0\n"
    )
    result = CliRunner().invoke(
        app,
        [
            "lookup",
            f"PMID:{NICE}",
            "--cache-dir",
            str(config.cache_dir),
            "--config",
            str(config_file),
            "--format",
            "text",
        ],
    )
    assert result.exit_code == 0, result.output
    assert (
        "Publisher: National Institute for Health and Care Excellence (NICE), London"
        in result.output
    )
    assert f"Collection: {NICE_COLLECTION}" in result.output
