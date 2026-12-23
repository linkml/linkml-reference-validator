"""Downloaded full text must be the cited paper, not some other document (#193).

OpenAlex once pointed a BMC article at a set of conference slides and a lung
fibrosis paper at a French ergonomics report. Both were cached as full text, so
a quote from the wrong document would have validated.
"""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest
from typer.testing import CliRunner

from linkml_reference_validator.cli import app
from linkml_reference_validator.etl.fulltext.base import (
    FullTextProvider,
    FullTextProviderRegistry,
)

from linkml_reference_validator.etl.sources.base import (
    ReferenceSource,
    ReferenceSourceRegistry,
)
from linkml_reference_validator.etl.identity import IDENTITY_MISMATCH, identity_problem
from linkml_reference_validator.etl.reference_fetcher import ReferenceFetcher
from linkml_reference_validator.models import (
    FullTextLocation,
    ReferenceContent,
    ReferenceValidationConfig,
)
from tests.test_extractors import _build_minimal_pdf

FIXTURES = Path(__file__).parent / "fixtures" / "fulltext_html"

RET_TITLE = (
    "Evolution of treatment strategies for solid tumors with RET rearrangement "
    "in China and real-world data of selpercatinib"
)
RET_DOI = "10.1186/s12890-024-03371-5"
SLIDES = (
    "Cope, J 2014, 'Training researchers with Sakai', Esup Day 17 & Apereo "
    "Europe 2014, Paris, France. Training researchers with Sakai. Why research "
    "training? Doctoral students need skills beyond their discipline. "
) * 20

CCL2_TITLE = (
    "Diverse Injury Pathways Induce Alveolar Epithelial Cell CCL2/12, Which "
    "Promotes Lung Fibrosis."
)
INRIA_REPORT = (
    "Rapport de recherche. Ergonomie des interfaces homme-machine : une "
    "méthode d'évaluation des logiciels interactifs fondée sur des critères "
    "ergonomiques. Les critères proposés ont été validés auprès de spécialistes. "
) * 20

PLOS_TITLE = "Sharing Detailed Research Data Is Associated with Increased Citation Rate"
PLOS_DOI = "10.1371/journal.pone.0000308"


# --- the check on its own ----------------------------------------------------


@pytest.mark.parametrize(
    "body,doi,title",
    [
        (SLIDES, RET_DOI, RET_TITLE),
        (INRIA_REPORT, None, CCL2_TITLE),
    ],
)
def test_the_two_dismech_documents_are_not_the_cited_paper(body, doi, title):
    assert identity_problem(body, doi=doi, title=title) is not None


def test_a_printed_doi_is_enough():
    body = f"BMC Pulmonary Medicine (2024) 24:512 https://doi.org/{RET_DOI.upper()} " + SLIDES
    assert identity_problem(body, doi=RET_DOI, title=RET_TITLE) is None


def test_a_doi_broken_across_lines_still_counts():
    body = "Research article. DOI: 10.1186/s12890-\n024-03371-5\n" + SLIDES
    assert identity_problem(body, doi=RET_DOI, title=RET_TITLE) is None


def test_the_title_near_the_start_is_enough():
    """PDF text hyphenates and wraps the title; it still counts."""
    body = (
        "RESEARCH Open Access\nEvolution of treatment strategies for solid tu-\n"
        "mors with RET rearrangement in China and real-world data of selpercatinib\n"
        + SLIDES
    )
    assert identity_problem(body, doi=RET_DOI, title=RET_TITLE) is None


def test_a_paper_that_only_cites_the_work_is_not_the_work():
    """Its reference list names the cited paper, far from the start."""
    assert len(SLIDES * 8) > 15_000
    citing = SLIDES * 8 + f"References\n1. Zhang L. {RET_TITLE}. BMC Pulm Med. doi:{RET_DOI}"
    assert identity_problem(citing, doi=RET_DOI, title=RET_TITLE) is not None


@pytest.mark.parametrize(
    "title",
    [
        None,
        "",
        "Cancer statistics, 2020",  # too few words to tell papers apart
        "[Treatment of hepatitis C in Germany].",  # a translated title
    ],
)
def test_without_a_usable_title_nothing_is_declined(title):
    """No DOI in the text is not evidence of a wrong document on its own."""
    assert identity_problem(SLIDES, doi=RET_DOI, title=title) is None


def test_comparison_signs_in_the_text_do_not_hide_the_title():
    """A ``p<0.05`` is not the start of a tag, so nothing after it is lost."""
    body = f"Results (p<0.05) were robust. {RET_TITLE}. In n>3 cohorts\n" + SLIDES
    assert identity_problem(body, doi=None, title=RET_TITLE) is None


def test_a_title_that_only_starts_with_brackets_is_still_used():
    """``[18F]FDG ...`` is a tracer name, not a translated title."""
    title = "[18F]FDG uptake predicts survival in resected pancreatic adenocarcinoma"
    assert identity_problem(SLIDES, doi=None, title=title) is not None


def test_title_markup_and_entities_are_ignored():
    title = "Loss of <i>PTEN</i> &amp; activation of AKT in human breast tumours"
    body = "Loss of PTEN & activation of AKT in human breast tumours\n" + SLIDES
    assert identity_problem(body, doi=None, title=title) is None


def test_page_metadata_counts_as_evidence():
    """A web page whose body drops its heading still names itself in its tags."""
    assert identity_problem(SLIDES, doi=RET_DOI, title=RET_TITLE, evidence=f"doi:{RET_DOI}") is None


def test_a_doi_that_only_starts_a_longer_doi_does_not_count():
    """A whole-issue PDF or a related-articles list names other DOIs near its start."""
    shorter = RET_DOI[:-2]  # 10.1186/s12890-024-03371
    assert identity_problem(f"doi: {RET_DOI}\n{SLIDES}", doi=shorter, title=RET_TITLE)


@pytest.mark.parametrize(
    "printed", [f"doi: {RET_DOI}.", f"https://doi.org/{RET_DOI})", f"DOI {RET_DOI}\nReceived"]
)
def test_a_doi_followed_by_punctuation_or_a_new_line_still_counts(printed):
    assert identity_problem(f"{printed}\n{SLIDES}", doi=RET_DOI, title=RET_TITLE) is None


def test_a_compound_broken_at_its_own_hyphen_still_counts():
    """``CCL2-`` at a line end is a compound, not a word split in two."""
    title = "CCL2-dependent recruitment of monocytes drives lung fibrosis"
    body = "CCL2-\ndependent recruitment of monocytes drives lung fibrosis. " + SLIDES
    assert identity_problem(body, title=title) is None


def test_a_running_header_inside_the_title_still_counts():
    """PDF text can put a header line between the lines of a two-column title."""
    body = (
        "Sharing Detailed Research Data Is\n"
        "PLoS ONE | www.plosone.org 1 March 2007 | Volume 2 | Issue 3 | e308\n"
        "Associated with Increased Citation Rate\n" + SLIDES
    )
    assert identity_problem(body, title=PLOS_TITLE) is None


# --- in the fetcher ----------------------------------------------------------


@pytest.fixture
def html_server(tmp_path):
    """Serve the fixture pages over real loopback HTTP."""
    for path in FIXTURES.glob("*.html"):
        (tmp_path / path.name).write_bytes(path.read_bytes())
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()
    thread.join()


def make_fetcher(tmp_path, **kwargs):
    kwargs.setdefault("full_text_providers", [])
    return ReferenceFetcher(
        ReferenceValidationConfig(cache_dir=tmp_path / "cache", rate_limit_delay=0, **kwargs)
    )


def ret_reference(abstract: str = "RET fusions occur in 1-2% of NSCLC.") -> ReferenceContent:
    return ReferenceContent(
        reference_id=f"DOI:{RET_DOI}",
        title=RET_TITLE,
        doi=RET_DOI,
        content=abstract,
        content_type="abstract_only",
    )


def test_a_wrong_download_is_not_cached_as_full_text(tmp_path, html_server):
    ref = ret_reference()
    applied = make_fetcher(tmp_path).apply_full_text_location(
        ref, FullTextLocation(url=f"{html_server}/plos-0000308.html"), "openalex"
    )
    assert not applied
    assert ref.content_type == "abstract_only"
    assert ref.full_text_provider is None


def test_the_right_download_is_accepted(tmp_path, html_server):
    ref = ReferenceContent(
        reference_id=f"DOI:{PLOS_DOI}", title=PLOS_TITLE, doi=PLOS_DOI,
        content="Abstract.", content_type="abstract_only",
    )
    assert make_fetcher(tmp_path).apply_full_text_location(
        ref, FullTextLocation(url=f"{html_server}/plos-0000308.html"), "openalex"
    )
    assert ref.content_type == "full_text_html"


def test_the_chain_records_the_mismatch_and_keeps_the_abstract(tmp_path, html_server):
    """The issue's second case: the abstract repeats every title word, the body is wrong.

    Only the downloaded text is checked, so the abstract cannot vouch for it.
    """
    import json

    (tmp_path / "wrong.json").write_text(json.dumps({"url": f"{html_server}/plos-0000308.html"}))
    providers = tmp_path / "providers.yaml"
    providers.write_text(
        "full_text_providers:\n"
        f"  wrong_index:\n    url_template: {html_server}/wrong.json\n    location_field: $.url\n"
    )
    abstract = f"{RET_TITLE}. RET fusions occur in 1-2% of NSCLC."
    fetcher = make_fetcher(
        tmp_path, full_text_providers=["wrong_index"], full_text_providers_file=providers
    )
    result = fetcher._enrich_with_full_text(ret_reference(abstract))

    assert result.content == abstract
    assert result.content_type == "abstract_only"
    assert result.full_text_declined == IDENTITY_MISMATCH
    assert not result.full_text_attempted


def test_the_chain_moves_on_to_the_right_file(tmp_path, html_server):
    """A wrong file from one provider does not stop the next from succeeding."""
    import json

    page = (FIXTURES / "plos-0000308.html").read_text()
    other = page.replace(PLOS_TITLE, "Glacial retreat in the Patagonian icefields") \
        .replace(PLOS_DOI, "10.9999/glacier.2007.1")
    assert PLOS_DOI not in other and PLOS_TITLE not in other
    (tmp_path / "other.html").write_text(other)
    for name, target in [("wrong", "other.html"), ("right", "plos-0000308.html")]:
        (tmp_path / f"{name}.json").write_text(json.dumps({"url": f"{html_server}/{target}"}))
    providers = tmp_path / "providers.yaml"
    providers.write_text(
        "full_text_providers:\n"
        + "".join(
            f"  {name}_index:\n    url_template: {html_server}/{name}.json\n"
            "    location_field: $.url\n"
            for name in ["wrong", "right"]
        )
    )
    fetcher = make_fetcher(
        tmp_path,
        full_text_providers=["wrong_index", "right_index"],
        full_text_providers_file=providers,
    )
    ref = ReferenceContent(
        reference_id=f"DOI:{PLOS_DOI}", title=PLOS_TITLE, doi=PLOS_DOI,
        content="Abstract.", content_type="abstract_only",
    )
    result = fetcher._enrich_with_full_text(ref)

    assert result.full_text_provider == "right_index"
    assert result.full_text_declined is None
    assert result.full_text_attempted


@ReferenceSourceRegistry.register
class _RetSource(ReferenceSource):
    """An offline metadata source: every ``IDTEST:`` reference is the RET paper."""

    @classmethod
    def prefix(cls) -> str:
        """Return the reference prefix this test source answers."""
        return "IDTEST"

    def fetch(self, identifier, config):
        """Return the RET paper's abstract, as PubMed would."""
        ref = ret_reference()
        ref.reference_id = f"IDTEST:{identifier}"
        return ref


def wrong_index_fetcher(tmp_path, html_server, **kwargs) -> ReferenceFetcher:
    """A fetcher whose only provider points every work at the PLOS page."""
    import json

    (tmp_path / "wrong.json").write_text(json.dumps({"url": f"{html_server}/plos-0000308.html"}))
    providers = tmp_path / "providers.yaml"
    providers.write_text(
        "full_text_providers:\n"
        f"  wrong_index:\n    url_template: {html_server}/wrong.json\n    location_field: $.url\n"
    )
    return make_fetcher(
        tmp_path, full_text_providers=["wrong_index"], full_text_providers_file=providers,
        **kwargs,
    )


def cache_wrong_body(fetcher: ReferenceFetcher) -> Path:
    """Cache the slides as the RET paper's full text, as before this check."""
    wrong = ret_reference()
    wrong.reference_id = "IDTEST:ret"
    wrong.content = "RET fusions occur in 1-2% of NSCLC.\n\n" + SLIDES
    wrong.content_type = "full_text_pdf"
    wrong.full_text_provider = "openalex"
    fetcher._save_to_disk(wrong)
    return next((fetcher.config.cache_dir).glob("*.md"))


def test_a_forced_refetch_replaces_a_wrong_cached_body(tmp_path, html_server):
    """The remedy the docs give for an entry cached before this check."""
    fetcher = wrong_index_fetcher(tmp_path, html_server)
    cache_file = cache_wrong_body(fetcher)

    # An ordinary fetch serves the cached body; only --force replaces it.
    assert "Training researchers with Sakai" in fetcher.fetch("IDTEST:ret").content
    fresh = ReferenceFetcher(fetcher.config).fetch("IDTEST:ret", force_refresh=True)

    assert fresh.content_type == "abstract_only"
    assert fresh.full_text_declined == IDENTITY_MISMATCH
    text = cache_file.read_text()
    assert "Training researchers with Sakai" not in text
    assert "full_text_declined: identity_mismatch" in text


def test_turning_the_check_off_and_forcing_accepts_a_declined_file(tmp_path, html_server):
    """The way out the docs give when the check declines a real paper."""
    declined = wrong_index_fetcher(tmp_path, html_server).fetch("IDTEST:ret")
    assert declined.full_text_declined == IDENTITY_MISMATCH

    fetcher = wrong_index_fetcher(tmp_path, html_server, check_full_text_identity=False)
    assert fetcher.fetch("IDTEST:ret").full_text_declined == IDENTITY_MISMATCH  # not retried
    forced = fetcher.fetch("IDTEST:ret", force_refresh=True)

    assert forced.content_type == "full_text_html"
    assert forced.full_text_provider == "wrong_index"


def test_a_wrong_pdf_is_declined_and_the_right_one_accepted(tmp_path, html_server):
    """PDF text goes through the same check as a web page."""
    (tmp_path / "slides.pdf").write_bytes(_build_minimal_pdf(SLIDES))
    (tmp_path / "paper.pdf").write_bytes(
        _build_minimal_pdf(f"{RET_TITLE}. Background. " + "Patients with RET fusions. " * 30)
    )
    fetcher = make_fetcher(tmp_path)
    wrong = ret_reference()
    assert not fetcher.apply_full_text_location(
        wrong, FullTextLocation(url=f"{html_server}/slides.pdf"), "openalex"
    )
    assert wrong.content_type == "abstract_only"
    right = ret_reference()
    assert fetcher.apply_full_text_location(
        right, FullTextLocation(url=f"{html_server}/paper.pdf"), "openalex"
    )
    assert right.content_type == "full_text_pdf"


def test_the_check_can_be_turned_off_for_a_wrong_decline(tmp_path, html_server):
    """The way out when the check declines a real paper (poor OCR, a mangled title)."""
    ref = ret_reference()
    fetcher = make_fetcher(tmp_path, check_full_text_identity=False)
    assert fetcher.apply_full_text_location(
        ref, FullTextLocation(url=f"{html_server}/plos-0000308.html"), "openalex"
    )
    assert ref.content_type == "full_text_html"


def test_the_documented_cli_way_out_works(tmp_path, html_server):
    """`cache reference <id> --force --config <file with the check off>`, as the docs say."""
    fetcher = wrong_index_fetcher(tmp_path, html_server)
    assert fetcher.fetch("IDTEST:ret").full_text_declined == IDENTITY_MISMATCH
    config = tmp_path / "config.yaml"
    config.write_text(
        f"cache_dir: {fetcher.config.cache_dir}\n"
        "rate_limit_delay: 0\n"
        "full_text_providers: [wrong_index]\n"
        f"full_text_providers_file: {fetcher.config.full_text_providers_file}\n"
        "check_full_text_identity: false\n"
    )

    result = CliRunner().invoke(
        app, ["cache", "reference", "IDTEST:ret", "--force", "--config", str(config)]
    )

    assert result.exit_code == 0, result.output
    cached = next(fetcher.config.cache_dir.glob("*.md")).read_text()
    assert "content_type: full_text_html" in cached
    assert "identity_mismatch" not in cached


class _WrongFileProvider(FullTextProvider):
    """Points every work at whatever page ``url`` names, like a confused index."""

    url = ""

    @classmethod
    def name(cls) -> str:
        """Return the provider name used by the CLI test."""
        return "wrong_file_index"

    def locate(self, ids, config):
        """Return the configured page for any work."""
        return FullTextLocation(url=self.url, provider=self.name(), source_item_id="W1")


def test_cache_enrich_names_the_mismatch(tmp_path, html_server):
    """`cache enrich` says why a file was not used, not just that it was unusable."""
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    (cache_dir / "DOI_10.1186_s12890-024-03371-5.md").write_text(
        f"---\nreference_id: DOI:{RET_DOI}\ndoi: {RET_DOI}\ntitle: {RET_TITLE}\n"
        "content_type: abstract_only\nfull_text_attempted: true\n---\n\nabstract text\n",
        encoding="utf-8",
    )
    _WrongFileProvider.url = f"{html_server}/plos-0000308.html"
    FullTextProviderRegistry.register(_WrongFileProvider)

    result = CliRunner().invoke(
        app,
        [
            "cache", "enrich", "--provider", "wrong_file_index",
            "--cache-dir", str(cache_dir),
            "--private-cache-dir", str(tmp_path / "private"),
            "--apply",
        ],
    )

    assert result.exit_code == 0, result.output
    assert f"DOI:{RET_DOI}\tdeclined\tidentity_mismatch" in result.output
    assert "Found: 1" in result.output  # found by the provider, refused on download
    assert "Applied: 0" in result.output


def test_a_users_own_zotero_file_is_not_second_guessed(tmp_path, html_server):
    """Zotero without a data directory serves attachments over local HTTP.

    The page is not the RET paper, so this passes only because the check is
    skipped. Keep the reference and the page mismatched.
    """
    ref = ret_reference()
    location = FullTextLocation(
        url=f"{html_server}/plos-0000308.html", provider="zotero", access_type="user_library"
    )
    assert make_fetcher(tmp_path).apply_full_text_location(ref, location, "zotero", private=True)


def test_text_from_an_archive_is_not_second_guessed(tmp_path):
    """PMC, Europe PMC and Bookshelf look a paper up by its ID; their text is trusted."""
    ref = ret_reference()
    assert make_fetcher(tmp_path).apply_full_text_location(
        ref, FullTextLocation(text=SLIDES, format_hint="text", provider="pmc"), "pmc"
    )
