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

from linkml_reference_validator.etl.identity import IDENTITY_MISMATCH, identity_problem
from linkml_reference_validator.etl.reference_fetcher import ReferenceFetcher
from linkml_reference_validator.models import (
    FullTextLocation,
    ReferenceContent,
    ReferenceValidationConfig,
)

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


def test_a_forced_refetch_replaces_a_wrong_cached_body(tmp_path, html_server):
    """The remedy the docs give for an entry cached before this check."""
    import json

    (tmp_path / "wrong.json").write_text(json.dumps({"url": f"{html_server}/plos-0000308.html"}))
    providers = tmp_path / "providers.yaml"
    providers.write_text(
        "full_text_providers:\n"
        f"  wrong_index:\n    url_template: {html_server}/wrong.json\n    location_field: $.url\n"
    )
    fetcher = make_fetcher(
        tmp_path, full_text_providers=["wrong_index"], full_text_providers_file=providers
    )
    wrong = ret_reference()
    wrong.content = "RET fusions occur in 1-2% of NSCLC.\n\n" + SLIDES
    wrong.content_type = "full_text_pdf"
    wrong.full_text_provider = "openalex"
    fetcher._save_to_disk(wrong)
    cache_file = next((tmp_path / "cache").glob("*.md"))
    assert "Training researchers with Sakai" in cache_file.read_text()

    # Re-fetched from its source, then put through the provider chain again.
    fresh = fetcher._enrich_with_full_text(ret_reference())
    fetcher._preserve_cached_full_text(f"DOI:{RET_DOI}", fresh, force_refresh=True)
    fetcher._save_to_disk(fresh)

    text = cache_file.read_text()
    assert "Training researchers with Sakai" not in text
    assert "full_text_declined: identity_mismatch" in text
    assert "content_type: abstract_only" in text


def test_a_users_own_zotero_file_is_not_second_guessed(tmp_path, html_server):
    """Zotero without a data directory serves attachments over local HTTP."""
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
