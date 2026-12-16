"""Prefixes with digits, dots and hyphens split into prefix and identifier (issue #196).

A ``sources:`` entry such as ``FDA_510K`` was registered and matched, but the
reference was never split, so the whole of ``FDA_510K:K223182`` was put into
``{id}`` and every fetch failed. Such prefixes now work, with a colon; only
letters-and-underscore prefixes may be followed by a space, so free text like
``Table2 shows`` is not read as a reference. A prefix that could never be
split off is refused when the source is configured.
"""

import logging
from unittest.mock import MagicMock, patch

import pytest

from linkml_reference_validator.etl.identifiers import _split_reference_id
from linkml_reference_validator.etl.reference_fetcher import ReferenceFetcher
from linkml_reference_validator.etl.sources.base import ReferenceSourceRegistry
from linkml_reference_validator.etl.sources.json_api import register_json_api_source
from linkml_reference_validator.etl.sources.loader import load_custom_sources
from linkml_reference_validator.etl.sources.page import register_page_source
from linkml_reference_validator.models import (
    JSONAPISourceConfig,
    PageSourceConfig,
    ReferenceValidationConfig,
)

URL_TEMPLATE = "https://api.fda.gov/device/510k.json?search=k_number:{id}"
REQUESTS_GET = "linkml_reference_validator.etl.sources.utils.requests.get"
ACQUIRER = "linkml_reference_validator.etl.sources.url.ContentAcquirer"


@pytest.fixture
def fetcher(tmp_path):
    return ReferenceFetcher(
        ReferenceValidationConfig(cache_dir=tmp_path / "cache", rate_limit_delay=0.0)
    )


@pytest.fixture
def restore_registry():
    """Put the source registry back as it was."""
    saved = list(ReferenceSourceRegistry._sources)
    yield
    ReferenceSourceRegistry._sources = saved


def json_config(prefix):
    return JSONAPISourceConfig(
        prefix=prefix, url_template=URL_TEMPLATE, fields={"title": "$.results[0].device_name"}
    )


def page_config(prefix):
    return PageSourceConfig(prefix=prefix, url_template="https://x.org/{id}", format="html")


@pytest.mark.parametrize(
    "reference_id,expected",
    [
        ("FDA_510K:K223182", ("FDA_510K", "K223182")),
        ("fda_510k: K223182", ("FDA_510K", "K223182")),
        ("ISO.20795:1_2013_2", ("ISO.20795", "1_2013_2")),
        ("iso.3166:US", ("ISO.3166", "US")),
        ("my-source:a:b", ("MY-SOURCE", "a:b")),
        # As before
        ("PMID 12345678", ("PMID", "12345678")),
        ("PMID : 12345678", ("PMID", "12345678")),
        ("FDA_PMN:K223182", ("FDA_PMN", "K223182")),
        ("12345678", ("PMID", "12345678")),
        # Not references: no colon, or a prefix that doesn't start with a letter
        ("Table2 shows x", ("UNKNOWN", "Table2 shows x")),
        ("Table2 shows: x", ("UNKNOWN", "Table2 shows: x")),
        ("10.1234/x:y", ("UNKNOWN", "10.1234/x:y")),
        ("510K:K223182", ("UNKNOWN", "510K:K223182")),
        # ... or one that ends in punctuation, as an abbreviation does
        ("e.g.:thing", ("UNKNOWN", "e.g.:thing")),
        ("FOO-:x", ("UNKNOWN", "FOO-:x")),
        # Can't be told from a prefix such as iso.3166, so it does split
        ("Fig.1:x", ("FIG.1", "x")),
    ],
)
def test_parse_reference_id(fetcher, reference_id, expected):
    assert fetcher._parse_reference_id(reference_id) == expected


@pytest.mark.parametrize(
    "reference_id,expected",
    [
        ("FDA_510K:K223182", ("FDA_510K", "K223182")),
        ("ISO.20795:1_2013_2", ("ISO.20795", "1_2013_2")),
        ("PMID:123", ("PMID", "123")),
        ("Table2 shows: x", (None, None)),
        ("10.1234/x:y", (None, None)),
    ],
)
def test_split_reference_id(reference_id, expected):
    assert _split_reference_id(reference_id) == expected


def test_prefix_map_accepts_prefixes_with_digits_and_dots(tmp_path):
    config = ReferenceValidationConfig(
        cache_dir=tmp_path, reference_prefix_map={"fda.510k": "FDA_510K"}
    )
    assert (
        ReferenceFetcher(config).normalize_reference_id("FDA.510K:K223182") == "FDA_510K:K223182"
    )


@pytest.mark.parametrize("prefix", ["FDA_510K", "fda.510k", "fda-510k"])
@patch(REQUESTS_GET)
def test_configured_source_is_sent_only_the_identifier(
    mock_get, fetcher, restore_registry, prefix
):
    mock_get.return_value = MagicMock(
        status_code=200, json=lambda: {"results": [{"device_name": "A device"}]}
    )
    register_json_api_source(json_config(prefix))

    reference = fetcher.fetch(f"{prefix}:K223182")

    assert mock_get.call_args.args[0] == URL_TEMPLATE.format(id="K223182")
    assert reference is not None
    assert reference.title == "A device"


@patch(ACQUIRER)
def test_page_source_is_sent_only_the_identifier(mock_acquirer, fetcher, restore_registry):
    mock_acquirer.return_value.fetch_bytes.return_value = (
        b"<html><body><p>A device</p></body></html>",
        "text/html",
    )
    register_page_source(page_config("FDA_510K"))

    reference = fetcher.fetch("FDA_510K:K223182")

    requested = mock_acquirer.return_value.fetch_bytes.call_args.args[0]
    assert requested == "https://x.org/K223182"
    assert reference is not None
    assert reference.reference_id == "FDA_510K:K223182"
    assert "A device" in reference.content


@patch(REQUESTS_GET)
def test_space_after_a_prefix_with_a_digit_is_not_sent_to_the_source(
    mock_get, fetcher, restore_registry
):
    """The source claims only what the parser can split, so no whole id reaches ``{id}``."""
    register_json_api_source(json_config("FDA_510K"))
    assert fetcher.fetch("FDA_510K K223182") is None
    mock_get.assert_not_called()


@pytest.mark.parametrize(
    "register,make_config",
    [(register_json_api_source, json_config), (register_page_source, page_config)],
)
def test_sources_match_the_separators_the_parser_splits(
    restore_registry, register, make_config
):
    digits = register(make_config("FDA_510K"))
    letters = register(make_config("FDA_PMN"))
    assert digits.can_handle("fda_510k:K1")
    assert not digits.can_handle("FDA_510K K1")
    assert letters.can_handle("FDA_PMN:K1")
    assert letters.can_handle("FDA_PMN K1")


@pytest.mark.parametrize("make_config", [json_config, page_config])
@pytest.mark.parametrize("prefix", ["510K", "my source", "a/b", "a:b", "", "FDA\n", "FOO.", "FOO-", 510])
def test_unusable_prefix_is_refused(make_config, prefix):
    with pytest.raises(ValueError, match="prefix must start with a letter"):
        make_config(prefix)


def test_loader_skips_an_unusable_prefix_and_names_it(tmp_path, caplog):
    sources = tmp_path / "sources.yaml"
    entry = f'    url_template: "{URL_TEMPLATE}"\n    fields: {{title: "$.t"}}\n'
    page = '    url_template: "https://x.org/{id}"\n    format: html\n'
    sources.write_text(
        f"sources:\n  510K:\n{entry}  510:\n{page}  FDA_510K:\n{entry}", encoding="utf-8"
    )
    with caplog.at_level(logging.WARNING):
        configs = load_custom_sources(
            sources_file=sources, project_dir=tmp_path, user_config_dir=tmp_path
        )
    assert [config.prefix for config in configs] == ["FDA_510K"]
    assert "'510K'" in caplog.text
    assert "source 510:" in caplog.text
