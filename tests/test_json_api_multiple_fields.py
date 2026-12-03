"""A JSON API source can put several fields into the quotable text (issue #179, item 2).

``content`` used to take one JSONPath, and only its first match was kept, so
facts spread across a record (openFDA's ``device_class`` and
``regulation_number``) could not be quoted. ``content`` may now also be a
list of JSONPaths, or a mapping of labels to JSONPaths rendered as
``Label: value`` lines. ``source_extra_fields`` is honoured for a configured
source's prefix too, as it is for DOI, PMID and ClinicalTrials.

A record built from several fields is not an abstract, so it is cached as
``full_text`` unless the source sets ``content_type``, and a failed quote does
not carry the "only abstract available" note. A single-path ``content`` keeps
``abstract_only``, as before.

The fixture is the real openFDA device classification record for product
code EBF, fetched on 2026-11-30 from
``https://api.fda.gov/device/classification.json?search=product_code:EBF``,
with each list under ``openfda`` cut to its first three entries (the full
record lists 937 510(k) numbers).
"""

import json
import textwrap
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from linkml_reference_validator.etl.reference_fetcher import ReferenceFetcher
from linkml_reference_validator.etl.sources.base import ReferenceSourceRegistry
from linkml_reference_validator.etl.sources.json_api import (
    JSONAPISource,
    register_json_api_source,
)
from linkml_reference_validator.etl.sources.loader import (
    _load_sources_from_file,
    _parse_source_config,
)
from linkml_reference_validator.models import JSONAPISourceConfig, ReferenceValidationConfig
from linkml_reference_validator.validation.supporting_text_validator import (
    SupportingTextValidator,
)

EBF = json.loads(
    (Path(__file__).parent / "fixtures" / "json_api" / "openfda_classification_EBF.json").read_text()
)

SOURCES_YAML = textwrap.dedent(
    """\
    sources:
      FDA_PRODUCT_CODE:
        url_template: "https://api.fda.gov/device/classification.json?search=product_code:{id}"
        fields:
          title: "$.results[0].device_name"
          content:
            Device name: "$.results[0].device_name"
            Device class: "$.results[0].device_class"
            Regulation number: "$.results[0].regulation_number"
            Definition: "$.results[0].definition"
            Medical specialty: "$.results[0].medical_specialty_description"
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
def fda_config(tmp_path):
    path = tmp_path / "sources.yaml"
    path.write_text(SOURCES_YAML)
    (source_config,) = _load_sources_from_file(path)
    return source_config


def _respond(mock_get, body):
    response = MagicMock()
    response.status_code = 200
    response.json.return_value = body
    mock_get.return_value = response


def _source(content, **kwargs):
    return JSONAPISource(
        JSONAPISourceConfig(
            prefix="FDA_PRODUCT_CODE",
            url_template="https://api.example.org/{id}",
            fields={"title": "$.results[0].device_name", "content": content},
            **kwargs,
        )
    )


# --- Loading the configuration ---------------------------------------------


def test_a_labelled_content_mapping_loads_from_yaml(fda_config):
    assert fda_config.fields["content"] == {
        "Device name": "$.results[0].device_name",
        "Device class": "$.results[0].device_class",
        "Regulation number": "$.results[0].regulation_number",
        "Definition": "$.results[0].definition",
        "Medical specialty": "$.results[0].medical_specialty_description",
    }
    assert fda_config.fields["title"] == "$.results[0].device_name"


def test_a_content_list_loads():
    parsed = _parse_source_config(
        "X", {"url_template": "https://x/{id}", "fields": {"content": ["$.a", "$.b"]}}
    )
    assert parsed is not None
    assert parsed.fields["content"] == ["$.a", "$.b"]


@pytest.mark.parametrize(
    "fields",
    [
        {"content": ["$.a", 3]},
        {"content": {"Label": ["$.a"]}},
        {"content": []},
        {"content": {}},
        {"title": ["$.a", "$.b"]},  # only content takes several paths
        {"content": 7},
    ],
    ids=["list-with-non-string", "mapping-to-list", "empty-list", "empty-mapping", "list-title", "number"],
)
def test_a_malformed_fields_entry_drops_the_source(fields, caplog):
    assert _parse_source_config("X", {"url_template": "https://x/{id}", "fields": fields}) is None
    assert "X" in caplog.text


@pytest.mark.parametrize(
    "fields",
    [
        {"content": {"Device class": "$.results[[0"}},
        {"content": ["$.a", "$.b[[["]},
        {"title": "$.[[["},
    ],
    ids=["bad-path-in-mapping", "bad-path-in-list", "bad-single-path"],
)
def test_an_invalid_jsonpath_drops_the_source_at_load(fields, caplog):
    assert _parse_source_config("X", {"url_template": "https://x/{id}", "fields": fields}) is None
    assert "JSONPath" in caplog.text


@pytest.mark.parametrize(
    "kwargs",
    [
        {"fields": {"title": ["$.a"]}},
        {"fields": {"content": {"Label": ["$.a"]}}},
        {"fields": {"content": "$.a"}, "content_type": "fulltext"},
        # Stricter than before #179: a bad single path no longer loads with
        # just that field coming back None.
        {"fields": {"title": "$.[[bad", "content": "$.a"}},
    ],
    ids=["list-title", "mapping-to-list", "unknown-content-type", "bad-single-path"],
)
def test_a_config_built_in_code_is_checked_too(kwargs):
    with pytest.raises(ValueError):
        JSONAPISourceConfig(prefix="X", url_template="https://x/{id}", **kwargs)


@pytest.mark.parametrize("value", ["abstract_only", "full_text"])
def test_content_type_can_be_set(value):
    parsed = _parse_source_config(
        "X",
        {"url_template": "https://x/{id}", "fields": {"content": "$.a"}, "content_type": value},
    )
    assert parsed is not None
    assert parsed.content_type == value


def test_an_unknown_content_type_drops_the_source(caplog):
    data = {"url_template": "https://x/{id}", "fields": {"content": "$.a"}, "content_type": "pdf"}
    assert _parse_source_config("X", data) is None
    assert "content_type" in caplog.text


# --- What the source caches -------------------------------------------------


@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_labelled_fields_become_label_value_lines(mock_get, fda_config, config):
    _respond(mock_get, EBF)
    reference = JSONAPISource(fda_config).fetch("EBF", config)
    assert reference is not None
    assert reference.title == "Material, Tooth Shade, Resin"
    assert reference.content == (
        "Device name: Material, Tooth Shade, Resin\n"
        "Device class: 2\n"
        "Regulation number: 872.3690\n"
        "Medical specialty: Dental"
    )


@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_an_empty_field_leaves_no_dangling_label(mock_get, fda_config, config):
    """EBF's ``definition`` is the empty string."""
    _respond(mock_get, EBF)
    reference = JSONAPISource(fda_config).fetch("EBF", config)
    assert "Definition" not in reference.content


@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_a_content_list_gives_one_line_per_value(mock_get, config):
    _respond(mock_get, EBF)
    source = _source(["$.results[0].device_name", "$.results[0].regulation_number"])
    reference = source.fetch("EBF", config)
    assert reference.content == "Material, Tooth Shade, Resin\n872.3690"


@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_a_path_selecting_a_list_joins_its_items(mock_get, config):
    _respond(mock_get, EBF)
    source = _source({"510(k) numbers": "$.results[0].openfda.k_number"})
    reference = source.fetch("EBF", config)
    assert reference.content == "510(k) numbers: K970246 K171772 K100083"


@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_a_wildcard_path_gives_its_first_match_only(mock_get, config):
    """As source_extra_fields reads a path. To quote every item, list each path."""
    _respond(mock_get, {"results": [{"name": "first"}, {"name": "second"}]})
    source = _source({"Name": "$.results[*].name"})
    assert source.fetch("X", config).content == "Name: first"


@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_several_fields_are_full_text(mock_get, fda_config, config):
    _respond(mock_get, EBF)
    assert JSONAPISource(fda_config).fetch("EBF", config).content_type == "full_text"


@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_a_single_path_is_still_abstract_only(mock_get, config):
    _respond(mock_get, EBF)
    reference = _source("$.results[0].device_name").fetch("EBF", config)
    assert reference.content == "Material, Tooth Shade, Resin"
    assert reference.content_type == "abstract_only"


@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_a_configured_content_type_wins(mock_get, config):
    _respond(mock_get, EBF)
    single = _source("$.results[0].device_name", content_type="full_text").fetch("EBF", config)
    assert single.content_type == "full_text"
    several = _source(
        {"Device class": "$.results[0].device_class"}, content_type="abstract_only"
    ).fetch("EBF", config)
    assert several.content_type == "abstract_only"


@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_no_value_at_all_is_unavailable(mock_get, config):
    _respond(mock_get, EBF)
    reference = _source({"Definition": "$.results[0].definition"}).fetch("EBF", config)
    assert reference.content is None
    assert reference.content_type == "unavailable"


# --- source_extra_fields ------------------------------------------------------


@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_source_extra_fields_are_appended_for_the_prefix(mock_get, tmp_path):
    _respond(mock_get, EBF)
    config = ReferenceValidationConfig(
        cache_dir=tmp_path,
        rate_limit_delay=0.0,
        source_extra_fields={"FDA_PRODUCT_CODE": {"regulation": "$.results[0].regulation_number"}},
    )
    reference = _source("$.results[0].device_name").fetch("EBF", config)
    assert reference.content == "Material, Tooth Shade, Resin\n\n### regulation\n\n872.3690"
    assert reference.metadata["extra_fields_captured"] == ["regulation"]


@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_source_extra_fields_alone_make_content(mock_get, tmp_path):
    _respond(mock_get, EBF)
    config = ReferenceValidationConfig(
        cache_dir=tmp_path,
        rate_limit_delay=0.0,
        source_extra_fields={"FDA_PRODUCT_CODE": {"class": "$.results[0].device_class"}},
    )
    reference = _source("$.results[0].definition").fetch("EBF", config)
    assert reference.content == "### class\n\n2"


@pytest.mark.parametrize(
    "content, expected_type",
    [("$.results[0].definition", "abstract_only"), ({"Definition": "$.results[0].definition"}, "full_text")],
    ids=["single-path", "mapping"],
)
@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_extra_fields_alone_take_the_sources_default_type(mock_get, content, expected_type, tmp_path):
    """No content of its own, only extra fields: the type is the one the
    source would give its content, as DOI and PMID label extra fields alone."""
    _respond(mock_get, EBF)
    config = ReferenceValidationConfig(
        cache_dir=tmp_path,
        rate_limit_delay=0.0,
        source_extra_fields={"FDA_PRODUCT_CODE": {"class": "$.results[0].device_class"}},
    )
    reference = _source(content).fetch("EBF", config)
    assert reference.content == "### class\n\n2"
    assert reference.content_type == expected_type


@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_another_prefixs_extra_fields_are_ignored(mock_get, tmp_path):
    _respond(mock_get, EBF)
    config = ReferenceValidationConfig(
        cache_dir=tmp_path,
        rate_limit_delay=0.0,
        source_extra_fields={"DOI": {"class": "$.results[0].device_class"}},
    )
    reference = _source("$.results[0].device_name").fetch("EBF", config)
    assert reference.content == "Material, Tooth Shade, Resin"


# --- Through the fetcher, the cache and the validator ------------------------


@pytest.mark.parametrize(
    "quote",
    ["Device class: 2", "Regulation number: 872.3690", "Material, Tooth Shade, Resin"],
)
@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_a_quote_of_any_field_validates_from_the_cache(
    mock_get, quote, fda_config, config, restore_registry
):
    register_json_api_source(fda_config)
    _respond(mock_get, EBF)
    ReferenceFetcher(config).fetch("FDA_PRODUCT_CODE:EBF")
    mock_get.side_effect = AssertionError("served from the cache, not the network")

    reloaded = ReferenceFetcher(config).fetch("FDA_PRODUCT_CODE:EBF")
    assert mock_get.call_count == 1
    assert reloaded is not None
    assert reloaded.content_type == "full_text"
    assert SupportingTextValidator(config).find_text_in_reference(quote, reloaded).found


@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_an_extra_field_quote_validates_from_the_cache(mock_get, tmp_path, restore_registry):
    config = ReferenceValidationConfig(
        cache_dir=tmp_path,
        rate_limit_delay=0.0,
        source_extra_fields={"FDA_PRODUCT_CODE": {"regulation": "$.results[0].regulation_number"}},
    )
    register_json_api_source(_source("$.results[0].device_name")._config)
    _respond(mock_get, EBF)
    ReferenceFetcher(config).fetch("FDA_PRODUCT_CODE:EBF")

    reloaded = ReferenceFetcher(config).fetch("FDA_PRODUCT_CODE:EBF")
    assert mock_get.call_count == 1
    assert reloaded.metadata["extra_fields_captured"] == ["regulation"]
    assert SupportingTextValidator(config).find_text_in_reference("872.3690", reloaded).found


def test_a_multi_field_source_in_the_main_config_file_loads(tmp_path, restore_registry):
    """sources: in the main config file goes through the same loader."""
    from linkml_reference_validator.cli.shared import load_validation_config

    path = tmp_path / "config.yaml"
    path.write_text(SOURCES_YAML)
    load_validation_config(path)
    source = ReferenceSourceRegistry.get_source("FDA_PRODUCT_CODE:EBF")
    assert source is not None
    assert source._source_config.fields["content"]["Device class"] == "$.results[0].device_class"


@patch("linkml_reference_validator.etl.sources.utils.requests.get")
def test_a_failed_quote_has_no_abstract_note(mock_get, fda_config, config, restore_registry):
    register_json_api_source(fda_config)
    _respond(mock_get, EBF)
    result = SupportingTextValidator(config).validate("Device class: 3", "FDA_PRODUCT_CODE:EBF")
    assert not result.is_valid
    assert "only abstract available" not in (result.message or "")
