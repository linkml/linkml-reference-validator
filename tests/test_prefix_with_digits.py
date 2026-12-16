"""Prefixes with digits, dots or hyphens split into prefix and identifier (#196)."""

from unittest.mock import MagicMock, patch

import pytest

from linkml_reference_validator.etl.identifiers import _split_reference_id
from linkml_reference_validator.etl.reference_fetcher import ReferenceFetcher
from linkml_reference_validator.etl.sources.base import ReferenceSourceRegistry
from linkml_reference_validator.etl.sources.json_api import register_json_api_source
from linkml_reference_validator.models import (
    JSONAPISourceConfig,
    ReferenceValidationConfig,
)


@pytest.fixture
def config(tmp_path):
    return ReferenceValidationConfig(cache_dir=tmp_path / "cache", rate_limit_delay=0.0)


@pytest.fixture
def restore_registry():
    saved = list(ReferenceSourceRegistry._sources)
    try:
        yield
    finally:
        ReferenceSourceRegistry._sources = saved


@pytest.mark.parametrize(
    "reference_id, expected",
    [
        ("FDA_510K:K223182", ("FDA_510K", "K223182")),
        ("ISO.20795:1_2013_2", ("ISO.20795", "1_2013_2")),
        ("my-source:abc", ("MY-SOURCE", "abc")),  # prefixes are upper-cased
        # Unchanged: letters-only prefixes, with ":" or whitespace
        ("FDA_PMN:K223182", ("FDA_PMN", "K223182")),
        ("PMID 12345678", ("PMID", "12345678")),
    ],
)
def test_parse_reference_id_splits_prefixes_with_digits_dots_or_hyphens(
    config, reference_id, expected
):
    assert (
        ReferenceFetcher(config)._parse_reference_id(
            reference_id, apply_prefix_map=False
        )
        == expected
    )


@pytest.mark.parametrize("text", ["Table2 shows the data", "ISO.20795 1_2013_2"])
def test_a_prefix_with_digits_or_dots_needs_a_colon(config, text):
    # Free text must not become a prefix just because digits are now allowed.
    assert ReferenceFetcher(config)._parse_reference_id(
        text, apply_prefix_map=False
    ) == ("UNKNOWN", text)


@pytest.mark.parametrize(
    "reference_id, expected",
    [
        ("FDA_510K:K223182", ("FDA_510K", "K223182")),
        ("ISO.20795:1_2013_2", ("ISO.20795", "1_2013_2")),
        ("PMID:123", ("PMID", "123")),
        ("10.1234/x:y", (None, None)),
    ],
)
def test_split_reference_id_accepts_the_same_prefixes(reference_id, expected):
    assert _split_reference_id(reference_id) == expected


@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_a_source_whose_prefix_has_a_digit_gets_only_the_identifier(
    mock_get, config, restore_registry
):
    register_json_api_source(
        JSONAPISourceConfig(
            prefix="FDA_510K",
            url_template="https://api.fda.gov/device/510k.json?search=k_number:{id}",
            fields={"title": "$.results[0].device_name"},
        )
    )
    response = MagicMock(status_code=200)
    response.json.return_value = {"results": [{"device_name": "Example Device"}]}
    mock_get.return_value = response

    reference = ReferenceFetcher(config).fetch("FDA_510K:K223182")

    assert reference is not None
    assert reference.title == "Example Device"
    assert (
        mock_get.call_args.args[0]
        == "https://api.fda.gov/device/510k.json?search=k_number:K223182"
    )
