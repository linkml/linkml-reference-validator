"""A configured source can fetch an HTML or XML page from a URL template (issue #179, part 3).

``sources:`` entries were JSON-only. A page such as one CFR section from the
eCFR renderer API could be quoted through ``url:``, but only cited by its long
URL. A ``format: html`` or ``format: xml`` entry now builds the URL from
``{id}`` and reads the response the way ``url:`` does (HTML and XML
flattened to text, PDFs read), so the section is cited as ``CFR:872.3275``.
An optional ``title`` template names it, since the page has no ``<title>``.

eCFR's renderer accepts ``?section=872.3275`` without ``part`` and redirects
to the full address, so ``{id}`` alone is enough (checked 2026-12-03).

The fixture is the real renderer response for 21 CFR 872.3275, fetched on
2026-12-03 from
``https://www.ecfr.gov/api/renderer/v1/content/enhanced/current/title-21?part=872&section=872.3275``.
"""

import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest
import requests

from linkml_reference_validator.etl.reference_fetcher import (
    EXTRACTOR_CACHE_VERSION,
    URL_SOURCE_CACHE_VERSION,
    ReferenceFetcher,
)
from linkml_reference_validator.etl.sources.base import ReferenceSourceRegistry
from linkml_reference_validator.etl.sources.loader import (
    _load_sources_from_file,
    _parse_source_config,
    load_custom_sources,
    register_custom_sources,
)
from linkml_reference_validator.etl.sources.page import PageSource
from linkml_reference_validator.models import (
    JSONAPISourceConfig,
    PageSourceConfig,
    ReferenceValidationConfig,
)
from linkml_reference_validator.validation.supporting_text_validator import (
    SupportingTextValidator,
)

RENDERER = (
    Path(__file__).parent
    / "fixtures"
    / "page_sources"
    / "ecfr_renderer_21_cfr_872.3275.html"
).read_bytes()
TEMPLATE = "https://www.ecfr.gov/api/renderer/v1/content/enhanced/current/title-21?section={id}"
CFR_URL = TEMPLATE.format(id="872.3275")
QUOTE = "Identification. Zinc oxide-eugenol is a device composed of zinc oxide-eugenol"
ACQUIRER = "linkml_reference_validator.etl.sources.url.ContentAcquirer"

CFR_YAML = textwrap.dedent(
    f"""\
    sources:
      CFR:
        format: html
        url_template: "{TEMPLATE}"
        title: "21 CFR {{id}}"
    """
)


@pytest.fixture
def config(tmp_path):
    return ReferenceValidationConfig(cache_dir=tmp_path / "cache", rate_limit_delay=0.0)


@pytest.fixture
def restore_registry():
    """Put the global source registry back as it was after the test."""
    saved = list(ReferenceSourceRegistry._sources)
    try:
        yield
    finally:
        ReferenceSourceRegistry._sources = saved


@pytest.fixture
def cfr_config(tmp_path):
    path = tmp_path / "sources.yaml"
    path.write_text(CFR_YAML)
    (source_config,) = _load_sources_from_file(path)
    return source_config


def _serve(MockAcquirer, body, content_type="text/html; charset=utf-8"):
    MockAcquirer.return_value.fetch_bytes.return_value = (body, content_type)


# --- Loading the configuration ---------------------------------------------


def test_an_html_source_loads_from_yaml(cfr_config):
    assert isinstance(cfr_config, PageSourceConfig)
    assert cfr_config.prefix == "CFR"
    assert cfr_config.format == "html"
    assert cfr_config.url_template == TEMPLATE
    assert cfr_config.title == "21 CFR {id}"


@pytest.mark.parametrize("fmt", [None, "json"])
def test_a_json_source_is_unchanged(fmt):
    data = {"url_template": "https://x/{id}", "fields": {"title": "$.t"}}
    if fmt:
        data["format"] = fmt
    parsed = _parse_source_config("X", data)
    assert isinstance(parsed, JSONAPISourceConfig)


@pytest.mark.parametrize(
    "data, problem",
    [
        ({"format": "pdf", "url_template": "https://x/{id}"}, "format"),
        ({"format": "html"}, "url_template"),
        (
            {"format": "html", "url_template": "https://x/{id}", "headers": {"A": "b"}},
            "headers",
        ),
        (
            {
                "format": "html",
                "url_template": "https://x/{id}",
                "fields": {"title": "$.t"},
            },
            "fields",
        ),
        (
            {"format": "html", "url_template": "https://x?part={part}&section={id}"},
            "part",
        ),
        (
            {
                "format": "xml",
                "url_template": "https://x/{id}",
                "title": "Sec. {section}",
            },
            "section",
        ),
        ({"format": "html", "url_template": "https://x/{id"}, "url_template"),
        ({"format": "html", "url_template": "https://x/fixed-page"}, "{id}"),
        ({"format": "html", "url_template": "{id}"}, "http"),
        ({"format": "html", "url_template": "https://{id}/page"}, "host"),
        ({"format": "html", "url_template": "https://x/page#{id}"}, "fragment"),
    ],
    ids=[
        "unknown-format",
        "no-template",
        "headers",
        "fields",
        "template-placeholder",
        "title-placeholder",
        "broken-template",
        "template-without-id",
        "id-is-the-whole-url",
        "id-in-the-host",
        "id-in-the-fragment",
    ],
)
def test_a_malformed_page_source_is_skipped(data, problem, caplog):
    assert _parse_source_config("X", data) is None
    assert "X" in caplog.text
    assert problem in caplog.text


@pytest.mark.parametrize("fmt", ["HTML", "Html", "XML"])
def test_the_format_is_read_without_regard_to_case(fmt):
    parsed = _parse_source_config(
        "X", {"format": fmt, "url_template": "https://x/{id}"}
    )
    assert isinstance(parsed, PageSourceConfig)
    assert parsed.format == fmt.lower()


def test_json_in_capitals_is_still_json():
    data = {
        "format": "JSON",
        "url_template": "https://x/{id}",
        "fields": {"title": "$.t"},
    }
    assert isinstance(_parse_source_config("X", data), JSONAPISourceConfig)


def test_a_page_config_built_in_code_takes_any_case_too():
    assert (
        PageSourceConfig(
            prefix="X", url_template="https://x/{id}", format="HTML"
        ).format
        == "html"
    )


def test_a_page_config_built_in_code_is_checked_too():
    with pytest.raises(ValueError):
        PageSourceConfig(prefix="X", url_template="https://x/{part}", format="html")
    with pytest.raises(ValueError):
        PageSourceConfig(prefix="X", url_template="https://x/{id}", format="json")


# --- Fetching ----------------------------------------------------------------


def test_the_section_is_cited_by_its_short_id(cfr_config, config):
    with patch(ACQUIRER) as MockAcquirer:
        _serve(MockAcquirer, RENDERER)
        reference = PageSource(cfr_config).fetch("872.3275", config)
        requested = MockAcquirer.return_value.fetch_bytes.call_args.args[0]

    assert requested == CFR_URL
    assert reference is not None
    assert reference.reference_id == "CFR:872.3275"
    assert reference.title == "21 CFR 872.3275"
    assert reference.content_type == "url"
    assert "<" not in reference.content
    assert "§ 872.3275 Dental cement." in reference.content
    assert reference.full_text_url == CFR_URL


@pytest.mark.parametrize(
    "identifier, expected",
    [
        ("872.3275", "https://x/s?section=872.3275"),
        ("872.3275&part=1", "https://x/s?section=872.3275%26part%3D1"),
        ("872.3275#x", "https://x/s?section=872.3275%23x"),
        ("a b", "https://x/s?section=a%20b"),
        ("a/b:c", "https://x/s?section=a/b:c"),
    ],
)
def test_the_id_cannot_change_the_rest_of_the_url(identifier, expected):
    """An id is URL-encoded, so it fills its own place and cannot add a query
    parameter or a fragment. ``/`` and ``:`` are kept for path-like ids."""
    source = PageSource(
        PageSourceConfig(
            prefix="X", url_template="https://x/s?section={id}", format="html"
        )
    )
    assert source.url_for(identifier) == expected


def test_a_quote_across_an_inline_tag_matches(cfr_config, config):
    with patch(ACQUIRER) as MockAcquirer:
        _serve(MockAcquirer, RENDERER)
        reference = PageSource(cfr_config).fetch("872.3275", config)
    assert (
        SupportingTextValidator(config).find_text_in_reference(QUOTE, reference).found
    )


def test_without_a_title_template_the_url_is_the_title(config):
    source = PageSource(
        PageSourceConfig(prefix="CFR", url_template=TEMPLATE, format="html")
    )
    with patch(ACQUIRER) as MockAcquirer:
        _serve(MockAcquirer, RENDERER)
        reference = source.fetch("872.3275", config)
    assert reference.title == CFR_URL


def test_a_page_title_is_used_when_there_is_no_template(config):
    source = PageSource(
        PageSourceConfig(prefix="P", url_template="https://x/{id}", format="html")
    )
    with patch(ACQUIRER) as MockAcquirer:
        _serve(
            MockAcquirer,
            b"<html><head><title>Real</title></head><body><p>Hi</p></body></html>",
        )
        reference = source.fetch("1", config)
    assert reference.title == "Real"


@pytest.mark.parametrize(
    "fmt, body, expected",
    [
        (
            "xml",
            b"<DIV8><P>(a) <I>Identification.</I> Zinc</P></DIV8>",
            "(a) Identification. Zinc",
        ),
        (
            "html",
            b"<div><p>(a) <i>Identification.</i> Zinc</p></div>",
            "(a) Identification. Zinc",
        ),
    ],
)
def test_the_declared_format_decides_an_unlabelled_response(
    config, fmt, body, expected
):
    """A body served as text/plain, with no declaration or doctype to sniff,
    is read as the source's declared format; url: would store it as fetched."""
    source = PageSource(
        PageSourceConfig(prefix="P", url_template="https://x/{id}", format=fmt)
    )
    with patch(ACQUIRER) as MockAcquirer:
        _serve(MockAcquirer, body, "text/plain")
        reference = source.fetch("1", config)
    assert reference.content == expected


def test_what_the_response_says_beats_the_declared_format(config):
    """Declared xml, served an HTML page: it is read as HTML, so its script goes."""
    source = PageSource(
        PageSourceConfig(prefix="P", url_template="https://x/{id}", format="xml")
    )
    body = b"<!DOCTYPE html><html><body><p>Text</p><script>k=1</script></body></html>"
    with patch(ACQUIRER) as MockAcquirer:
        _serve(MockAcquirer, body, "text/html")
        reference = source.fetch("1", config)
    assert reference.content == "Text"


def test_a_bot_challenge_page_is_a_failed_fetch(cfr_config, config):
    body = b"<html><head><title>Just a moment...</title></head><body>Checking</body></html>"
    with patch(ACQUIRER) as MockAcquirer:
        _serve(MockAcquirer, body)
        assert PageSource(cfr_config).fetch("872.3275", config) is None


@pytest.mark.parametrize("identifier", ["../../other", "872/../x", "..", "./x"])
def test_an_id_with_a_dot_segment_is_not_fetched(
    cfr_config, config, identifier, caplog
):
    """``/`` is kept in ids, so ``..`` could otherwise climb to another path
    on the same host."""
    with patch(ACQUIRER) as MockAcquirer:
        assert PageSource(cfr_config).fetch(identifier, config) is None
        assert not MockAcquirer.return_value.fetch_bytes.called
    assert identifier in caplog.text


def test_a_refused_or_failed_download_is_a_failed_fetch(cfr_config, config):
    with patch(ACQUIRER) as MockAcquirer:
        _serve(MockAcquirer, None)
        assert PageSource(cfr_config).fetch("872.3275", config) is None
        MockAcquirer.return_value.fetch_bytes.side_effect = requests.ConnectionError(
            "offline"
        )
        assert PageSource(cfr_config).fetch("872.3275", config) is None


# --- Registration and precedence ---------------------------------------------


def test_a_registered_page_source_handles_its_prefix_and_patterns(restore_registry):
    config = PageSourceConfig(
        prefix="CFR", url_template=TEMPLATE, format="html", id_patterns=[r"^\d+\.\d+$"]
    )
    from linkml_reference_validator.etl.sources.page import register_page_source

    register_page_source(config)
    assert ReferenceSourceRegistry.get_source("CFR:872.3275").prefix() == "CFR"
    assert ReferenceSourceRegistry.get_source("872.3275").prefix() == "CFR"


@pytest.mark.parametrize("winner", ["page", "json"])
def test_the_more_specific_file_wins_whatever_its_format(tmp_path, monkeypatch, winner):
    """A dedicated sources file beats the main config, a page or JSON entry alike."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    page = f'    CFR:\n      format: html\n      url_template: "{TEMPLATE}"\n'
    json_source = '    CFR:\n      url_template: "https://x/{id}"\n      fields:\n        title: "$.t"\n'
    main_body, file_body = (
        (json_source, page) if winner == "page" else (page, json_source)
    )
    main = tmp_path / "config.yaml"
    main.write_text("sources:\n" + main_body.replace("    ", "  ", 1))
    dedicated = tmp_path / "sources.yaml"
    dedicated.write_text("sources:\n" + file_body.replace("    ", "  ", 1))

    # Each file alone loads its own kind, so the override below is real; this
    # also covers a page source under sources: in the main config file.
    (main_only,) = load_custom_sources(config_file=main)
    (file_only,) = load_custom_sources(sources_file=dedicated)
    loser = JSONAPISourceConfig if winner == "page" else PageSourceConfig
    expected = PageSourceConfig if winner == "page" else JSONAPISourceConfig
    assert isinstance(main_only, loser)
    assert isinstance(file_only, expected)

    (loaded,) = load_custom_sources(config_file=main, sources_file=dedicated)
    assert isinstance(loaded, expected)


# --- Through the fetcher, the cache and the validator ------------------------


def test_a_cached_section_validates_without_the_network(
    tmp_path, config, restore_registry, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sources.yaml").write_text(CFR_YAML)
    assert register_custom_sources(sources_file=tmp_path / "sources.yaml") == 1

    with patch(ACQUIRER) as MockAcquirer:
        _serve(MockAcquirer, RENDERER)
        ReferenceFetcher(config).fetch("CFR:872.3275")
        reloaded = ReferenceFetcher(config).fetch("CFR:872.3275")
        assert MockAcquirer.return_value.fetch_bytes.call_count == 1

    assert reloaded is not None
    assert reloaded.title == "21 CFR 872.3275"
    assert SupportingTextValidator(config).find_text_in_reference(QUOTE, reloaded).found
    written = next((config.cache_dir).glob("*.md")).read_text()
    assert f"url_source_version: {URL_SOURCE_CACHE_VERSION}" in written


def test_a_space_after_the_prefix_is_cached_under_the_colon_form(
    tmp_path, config, restore_registry, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sources.yaml").write_text(CFR_YAML)
    register_custom_sources(sources_file=tmp_path / "sources.yaml")

    with patch(ACQUIRER) as MockAcquirer:
        _serve(MockAcquirer, RENDERER)
        reference = ReferenceFetcher(config).fetch("CFR 872.3275")
        requested = MockAcquirer.return_value.fetch_bytes.call_args.args[0]

    assert requested == CFR_URL
    assert reference is not None
    assert reference.reference_id == "CFR:872.3275"
    assert reference.title == "21 CFR 872.3275"


def test_a_pdf_answer_is_cached_as_a_pdf_without_the_url_stamp(
    tmp_path, config, restore_registry, monkeypatch
):
    """If the page URL answers with a PDF, the entry is a PDF (as for url:),
    named by the title template, and carries no url_source_version stamp."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sources.yaml").write_text(CFR_YAML)
    register_custom_sources(sources_file=tmp_path / "sources.yaml")

    with (
        patch(ACQUIRER) as MockAcquirer,
        patch(
            "linkml_reference_validator.etl.sources.url.PDFExtractor.read_text",
            return_value="Dental cement. Classification. Class II.",
        ),
    ):
        _serve(MockAcquirer, b"%PDF-1.4 stand-in", "application/pdf")
        reference = ReferenceFetcher(config).fetch("CFR:872.3275")

    assert reference is not None
    assert reference.content_type == "full_text_pdf"
    assert reference.title == "21 CFR 872.3275"
    assert reference.full_text_url == CFR_URL
    written = next(config.cache_dir.glob("*.md")).read_text()
    assert "url_source_version" not in written


def test_an_unstamped_page_entry_is_stale():
    """A page source's entries carry the url: stamp, so a later change to how
    pages are flattened refreshes them as it refreshes url: entries."""
    entry = textwrap.dedent(
        f"""\
        ---
        reference_id: CFR:872.3275
        extractor_version: {EXTRACTOR_CACHE_VERSION}
        content_type: url
        ---

        ## Content

        text
        """
    )
    assert ReferenceFetcher._is_stale_cache_entry(entry)
    stamped = entry.replace(
        "content_type: url",
        f"url_source_version: {URL_SOURCE_CACHE_VERSION}\ncontent_type: url",
    )
    assert not ReferenceFetcher._is_stale_cache_entry(stamped)
