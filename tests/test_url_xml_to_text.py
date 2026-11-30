"""XML fetched by ``URLSource`` is cached as readable text (issue #179).

Before this, only HTML responses were flattened. An XML response, such as one
CFR section from the eCFR versioner API (``text/xml``), was cached with its
tags, so a quote crossing an inline tag (``<I>Identification.</I> Zinc``)
failed. Now JATS XML is read by :class:`XMLExtractor`, as for other article
sources, and any other XML is flattened by :func:`xml_to_text`: tags dropped,
text kept, a block element starting a new line and an inline one adding
nothing.

The eCFR fixture is the real response for 21 CFR 872.3275, fetched on
2026-11-30 from
``https://www.ecfr.gov/api/versioner/v1/full/2026-11-12/title-21.xml?part=872&section=872.3275``.
"""

from pathlib import Path
from unittest.mock import patch

import pytest

from linkml_reference_validator.etl.extract.xml import xml_to_text
from linkml_reference_validator.etl.sources.url import URLSource
from linkml_reference_validator.models import ReferenceValidationConfig
from linkml_reference_validator.validation.supporting_text_validator import (
    SupportingTextValidator,
)

ECFR = (Path(__file__).parent / "fixtures" / "xml" / "ecfr_21_cfr_872.3275.xml").read_bytes()
ECFR_URL = (
    "https://www.ecfr.gov/api/versioner/v1/full/2026-11-12/title-21.xml"
    "?part=872&section=872.3275"
)


@pytest.fixture
def config(tmp_path):
    return ReferenceValidationConfig(cache_dir=tmp_path / "cache", rate_limit_delay=0.0)


def _fetch(url, body, content_type, config):
    with patch("linkml_reference_validator.etl.sources.url.ContentAcquirer") as MockAcquirer:
        MockAcquirer.return_value.fetch_bytes.return_value = (body, content_type)
        return URLSource().fetch(url, config)


def _found(quote, reference, config):
    return SupportingTextValidator(config).find_text_in_reference(quote, reference).found


# --- The eCFR section from the issue ---------------------------------------


@pytest.mark.parametrize(
    "quote",
    [
        "Zinc oxide-eugenol is a device composed of zinc oxide-eugenol",
        # Crosses </I>: failed with a 95% "very close match" before #179.
        "Identification. Zinc oxide-eugenol is a device composed of zinc oxide-eugenol",
        "(2) Classification. Class II.",
    ],
    ids=["no-tag", "crosses-inline-tag", "classification"],
)
def test_ecfr_quotes_match(config, quote):
    reference = _fetch(ECFR_URL, ECFR, "text/xml", config)
    assert _found(quote, reference, config)


def test_ecfr_cache_holds_no_markup(config):
    reference = _fetch(ECFR_URL, ECFR, "text/xml", config)
    assert "<" not in reference.content
    assert "DIV8" not in reference.content


def test_ecfr_content_type_stays_url(config):
    reference = _fetch(ECFR_URL, ECFR, "text/xml", config)
    assert reference.content_type == "url"


def test_ecfr_blocks_are_lines_and_inline_tags_add_nothing():
    lines = xml_to_text(ECFR).splitlines()
    assert lines[0] == "§ 872.3275 Dental cement."
    assert lines[1].startswith(
        "(a) Zinc oxide-eugenol—(1) Identification. Zinc oxide-eugenol is a device"
    )
    assert "(2) Classification. Class II." in lines
    assert lines[-1] == "[52 FR 30097, Aug. 12, 1987, as amended at 65 FR 2314, Jan. 14, 2000]"


def test_attribute_values_are_not_text():
    """eCFR's hierarchy_metadata attribute holds JSON; it is not quotable text."""
    assert "hierarchy_metadata" not in xml_to_text(ECFR)
    assert "SUBSTITUTE_DATE" not in xml_to_text(ECFR)


# --- How XML is recognised --------------------------------------------------


@pytest.mark.parametrize(
    "content_type",
    ["text/xml", "application/xml", "application/rss+xml", "text/xml; charset=utf-8"],
)
def test_xml_content_types_are_flattened(config, content_type):
    body = b"<doc><p>One <i>two</i> three.</p></doc>"
    reference = _fetch("https://example.org/x", body, content_type, config)
    assert reference.content == "One two three."


def test_xml_is_sniffed_when_the_content_type_is_wrong(config):
    body = b'<?xml version="1.0"?><doc><p>One <i>two</i> three.</p></doc>'
    reference = _fetch("https://example.org/x", body, "text/plain", config)
    assert reference.content == "One two three."


def test_xhtml_stays_on_the_html_path(config):
    body = (
        b'<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml">'
        b"<head><title>T</title><script>k=1</script></head>"
        b"<body><p>A <b>page</b>.</p></body></html>"
    )
    for content_type in ("application/xhtml+xml", "text/xml"):
        reference = _fetch("https://example.org/x", body, content_type, config)
        assert "k=1" not in reference.content
        assert "A page." in reference.content
        assert reference.title == "T"


def test_svg_is_left_as_it_was(config):
    """SVG has its own extractor for file:; a url: SVG is not part of #179."""
    body = b'<svg xmlns="http://www.w3.org/2000/svg"><text>Label</text></svg>'
    reference = _fetch("https://example.org/fig.svg", body, "image/svg+xml", config)
    assert reference.content == body.decode()


def test_text_labelled_xml_that_is_not_xml_is_stored_as_fetched(config):
    body = b"just some plain words, no markup"
    reference = _fetch("https://example.org/x", body, "text/xml", config)
    assert reference.content == body.decode()


def test_plain_text_is_untouched(config):
    body = b"Notes on the <i> element"
    reference = _fetch("https://example.org/x.txt", body, "text/plain", config)
    assert reference.content == body.decode()


# --- JATS goes through XMLExtractor first ----------------------------------

JATS = b"""<?xml version="1.0"?>
<article><front><article-meta><title-group><article-title>A study</article-title>
</title-group></article-meta></front>
<body><sec><title>Results</title><p>Patients showed <italic>lactic</italic> acidosis.</p></sec>
</body></article>
"""


def test_jats_is_read_by_the_article_extractor(config):
    reference = _fetch("https://example.org/a.xml", JATS, "application/xml", config)
    assert reference.content == "Patients showed lactic acidosis."
    assert reference.content_type == "url"


def test_other_xml_with_body_and_p_is_not_narrowed(config):
    """A DITA topic has <body> and <p> but is not JATS; none of its text is dropped."""
    body = b"<topic><title>Heading</title><body><p>Para.</p><ul><li>Item</li></ul></body></topic>"
    reference = _fetch("https://example.org/t.xml", body, "application/xml", config)
    assert reference.content.splitlines() == ["Heading", "Para.", "Item"]


def test_an_office_document_is_not_read_as_xml(config):
    body = b"PK\x03\x04 zipped document bytes"
    content_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    reference = _fetch("https://example.org/d.docx", body, content_type, config)
    assert reference.content == body.decode()


# --- The generic flattener ---------------------------------------------------


def test_compact_record_fields_do_not_run_together():
    """Elements with no text between them are blocks, not one welded word."""
    text = xml_to_text(b"<rec><name>Resin</name><class>2</class><reg>872.3690</reg></rec>")
    assert text.splitlines() == ["Resin", "2", "872.3690"]


def test_inline_tags_inside_a_word_add_no_space():
    assert xml_to_text(b"<P>Zinc<I>oxide</I>-eugenol and H<SU>2</SU>O.</P>") == (
        "Zincoxide-eugenol and H2O."
    )


@pytest.mark.parametrize("name", ["DIV1", "DIV5", "DIV9", "div", "P", "p", "H2", "LI", "BR"])
def test_known_block_names_break_even_inside_mixed_text(name):
    body = f"<doc>before<{name}>inside</{name}>after</doc>".encode()
    assert xml_to_text(body).splitlines() == ["before", "inside", "after"]


@pytest.mark.parametrize(
    "body, expected",
    [
        # <B> sits in <I>, which has no text of its own but is itself inline.
        (b"<P>a <I><B>bold italic</B></I> d</P>", "a bold italic d"),
        (b"<P>a <I><B><SU>deep</SU></B></I> d</P>", "a deep d"),
        (b"<P>see <I><B>x</B></I></P>", "see x"),
    ],
    ids=["nested", "deeply-nested", "single-child-chain"],
)
def test_nested_inline_elements_stay_on_one_line(body, expected):
    assert xml_to_text(body) == expected


@pytest.mark.parametrize(
    "body, expected",
    [
        # Sibling elements with no text between them are fields, not prose,
        # even inside a text block. A break costs a quote nothing (matching
        # normalizes whitespace); welding "A" and "B" into "AB" would.
        (b"<li><name>A</name><id>B</id></li>", ["A", "B"]),
        (
            b"<p><simpletable><strow><stentry>a</stentry><stentry>b</stentry>"
            b"</strow></simpletable></p>",
            ["a", "b"],
        ),
        (b"<P><I>(a)</I><B>Identification.</B></P>", ["(a)", "Identification."]),
    ],
    ids=["record-in-li", "dita-table-in-p", "element-only-p"],
)
def test_sibling_elements_without_text_between_are_not_welded(body, expected):
    assert xml_to_text(body).splitlines() == expected


def test_adjacent_inline_siblings_with_no_text_between_are_split_on_purpose():
    """The mirror case, accepted: the source cannot tell a superscript run
    together with its word from two fields. A break is the safe side, so
    this reads "Zinc 1", and a quote typed as "Zinc1" will not match."""
    assert xml_to_text(b"<P>see <I><B>Zinc</B><SU>1</SU></I> d</P>").splitlines() == [
        "see",
        "Zinc",
        "1",
        "d",
    ]


def test_a_quote_across_split_siblings_still_matches(config):
    body = b"<doc><P><I>(a)</I> <B>Identification.</B> Zinc oxide.</P><P><I>(b)</I><B>Use.</B></P></doc>"
    reference = _fetch("https://example.org/x", body, "text/xml", config)
    assert _found("(b) Use.", reference, config)


@pytest.mark.parametrize("name", ["title", "head", "item"])
def test_a_title_inside_running_text_is_inline(name):
    """TEI puts <title> in running text; only true breaks always break."""
    body = f"<p>See <{name}>Hamlet</{name}> act 1</p>".encode()
    assert xml_to_text(body) == "See Hamlet act 1"


def test_a_record_inside_a_paragraph_free_container_still_splits():
    body = b"<results><rec><name>Resin</name><class>2</class></rec></results>"
    assert xml_to_text(body).splitlines() == ["Resin", "2"]


def test_a_prefixed_jats_root_is_read_as_jats(config):
    body = (
        b'<?xml version="1.0"?><j:article xmlns:j="urn:jats"><j:front><j:article-title>'
        b"A study</j:article-title></j:front><j:body><j:p>Body text.</j:p></j:body></j:article>"
    )
    reference = _fetch("https://example.org/a.xml", body, "application/xml", config)
    assert reference.content == "Body text."


def test_entities_and_cdata_are_decoded():
    body = b"<doc><p>A &amp; B &#8212; C</p><p><![CDATA[x < y]]></p></doc>"
    assert xml_to_text(body).splitlines() == ["A & B — C", "x < y"]


def test_namespaced_tags_are_matched_by_local_name():
    body = b'<x:doc xmlns:x="urn:x"><x:P>One <x:I>two</x:I></x:P><x:P>three</x:P></x:doc>'
    assert xml_to_text(body).splitlines() == ["One two", "three"]


def test_comments_and_processing_instructions_are_not_text_but_their_tails_are():
    body = b"<doc><p>One <!-- hidden --> two <?pi data?> three</p></doc>"
    assert xml_to_text(body) == "One two three"


def test_whitespace_runs_collapse():
    assert xml_to_text(b"<doc><p>  one\n\n   two  </p></doc>") == "one two"


def test_external_entities_are_never_read(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET")
    body = (
        f'<!DOCTYPE d [<!ENTITY x SYSTEM "file://{secret}">]><d><p>a &x; b</p></d>'
    ).encode()
    assert "TOP-SECRET" not in (xml_to_text(body) or "")


@pytest.mark.parametrize(
    "body",
    [
        b"<doc><p>Kept text.</p><p>Cut off",
        b"<a>one</a><b>two</b>",  # recovery would keep only "one"
        b"<doc><p>one</p><q>bad</p><p>three</p></doc>",
    ],
)
def test_malformed_xml_is_not_flattened(body):
    """Recovery can drop text without a trace, so none is attempted."""
    assert xml_to_text(body) is None


def test_malformed_xml_is_stored_as_fetched(config):
    body = b"<a>one</a><b>two</b>"
    reference = _fetch("https://example.org/x", body, "text/xml", config)
    assert reference.content == body.decode()


@pytest.mark.parametrize("body", [b"", b"no markup at all", b"<<<>>>"])
def test_unparseable_input_returns_none(body):
    assert xml_to_text(body) is None

