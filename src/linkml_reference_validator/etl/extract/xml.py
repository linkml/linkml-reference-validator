"""JATS/PMC XML content extractor.

Changing what this yields for the same input may make already-cached text wrong
rather than merely older; see :mod:`linkml_reference_validator.etl.extract` for
when to bump cache versions. Changes confined to XML output use
``XML_EXTRACTION_CACHE_VERSION`` so PDF and HTML entries remain current.
"""

import codecs
import logging
import re
from html.entities import html5
from typing import Optional, Union

from bs4 import BeautifulSoup, CData, NavigableString, Tag  # type: ignore
from lxml import etree  # type: ignore[import-untyped]

from linkml_reference_validator.etl.extract.base import Extractor, ExtractorRegistry
from linkml_reference_validator.etl.extract.untrusted_xml import (
    encode_for_parser,
    untrusted_xml_parser,
)
from linkml_reference_validator.etl.rules import STUB_NOTICE_PHRASES

logger = logging.getLogger(__name__)

#: Longest a placeholder notice can plausibly be. Stub phrases
#: (:data:`~linkml_reference_validator.etl.rules.STUB_NOTICE_PHRASES`) are only
#: honoured below this length: a real article runs to tens of thousands of
#: characters and may legitimately use the same words - Morris 2019 restricts
#: an analysis "to up to 13,977,204 high quality HRC imputed variants", and a
#: bare substring scan discarded the entire 155 KB paper for saying so.
MAX_STUB_NOTICE_CHARS = 1000

#: Shortest text any source will accept as full text rather than a stub.
#: Kept here beside MAX_STUB_NOTICE_CHARS, and imported by every gate, so the
#: two can be reasoned about together in one place.
#:
#: They move together, but their safe directions are opposite. Raising the
#: notice length to catch a longer wording is safe. LOWERING it - the tempting
#: fix for a short erratum discarded for saying "restricted" - would drag this
#: floor down too and start admitting stubs in the band it just vacated. Only
#: the XML path runs is_stub_notice, so on the HTML paths this floor is the
#: sole defence. Lower the notice length only by pinning this to a literal
#: first.
MIN_FULLTEXT_CHARS = MAX_STUB_NOTICE_CHARS


def is_stub_notice(text: str) -> bool:
    """Report whether extracted text is a PMC placeholder rather than an article.

    Both conditions must hold: the text carries a placeholder phrase *and* it is
    short enough to be one. Length is what makes the phrases safe to match, so
    prose in a real article body can never be mistaken for a stub.

    Args:
        text: Text extracted from the article body

    Returns:
        True if the text is a placeholder notice rather than article content

    Examples:
        >>> is_stub_notice("The full text cannot be obtained from PMC.")
        True
        >>> is_stub_notice("Access to this article is restricted.")
        True
        >>> is_stub_notice("A brief note about the assay.")
        False

        The same words inside a real article body are not a stub, however
        many ways PMC might have phrased its notice:

        >>> article = "Analysis was restricted to imputed variants. " + "Body. " * 200
        >>> is_stub_notice(article)
        False
    """
    if len(text) > MAX_STUB_NOTICE_CHARS:
        return False

    lowered = text.lower()
    return any(phrase in lowered for phrase in STUB_NOTICE_PHRASES)


#: Bound cached table evidence; headers count and truncation is always explicit.
MAX_TABLE_ROWS = 200


#: Elements that end a run of text. Their content is padded with spaces so a
#: neighbour never welds onto it: adjacent list items once read "itembeta".
#: Inline markup (italic, sub, xref, ...) is deliberately absent, so H<sub>2</sub>O
#: stays H2O.
BLOCK_ELEMENTS = frozenset(
    {
        "p",
        "break",
        "br",
        "list-item",
        "title",
        "label",
        "caption",
        "def-item",
        "term",
        "def",
        "disp-quote",
        "disp-formula",
        "fig",
        "boxed-text",
        "verse-line",
        "preformat",
        "code",
        "attrib",
        # <array> is a table without table semantics, so it is rendered
        # inline; its cells must still be kept apart.
        "array",
        "tr",
        "td",
        "th",
    }
)


#: Dashes that can join the numbers of a citation range ("1-3", "1–3").
_DASHES = "-\u2010\u2011\u2012\u2013\u2014\u2015\u2212"


def _is_citation_marker(tag: Tag) -> bool:
    """Whether ``tag`` is a bibliographic citation marker.

    A JATS ``<xref ref-type="bibr">``, or a ``<sup>`` holding only such xrefs
    and the commas and dashes between them. Inline markup is otherwise kept
    contiguous (``H<sub>2</sub>O``), but a citation glued to the word before it
    (``FOXL2<sup>8</sup>``) reads as another word, and one after a full stop
    (``PGE2.<sup>41</sup>``) as a decimal number.

    Examples:
        >>> soup = BeautifulSoup('<p>A<sup><xref ref-type="bibr">8</xref></sup>'
        ...     '10<sup>6</sup></p>', "xml")
        >>> [_is_citation_marker(sup) for sup in soup.find_all("sup")]
        [True, False]
    """
    if tag.name == "xref":
        return tag.get("ref-type") == "bibr"
    if tag.name != "sup":
        return False
    xrefs = tag.find_all("xref")
    if not xrefs or any(xref.get("ref-type") != "bibr" for xref in xrefs):
        return False
    loose = "".join(
        str(child) for child in tag.children if type(child) in (NavigableString, CData)
    )
    return re.fullmatch(rf"[\s,;{re.escape(_DASHES)}]*", loose) is not None


def _welded_to_next_word(tag: Tag) -> bool:
    """Whether the text right after ``tag`` starts with a letter, with no space.

    That is what makes a bold lead-in a welded label (``R 2.6</bold>We``)
    rather than part of a word (``IL</bold>-6``) or already spaced.

    Examples:
        >>> soup = BeautifulSoup("<x><p><bold>R 2.6</bold>We</p><p><bold>IL</bold>-6</p></x>", "xml")
        >>> [_welded_to_next_word(b) for b in soup.find_all("bold")]
        [True, False]
    """
    following = tag.next_sibling
    return isinstance(following, NavigableString) and str(following)[:1].isalpha()


def _block_text(node: Tag) -> str:
    """Keep inline text contiguous, separating blocks and excluding nested tables.

    Examples:
        >>> soup = BeautifulSoup("<p>a<break/>b <list><list-item>c</list-item>"
        ...     "<list-item>d</list-item></list> H<sub>2</sub>O</p>", "xml")
        >>> _block_text(soup.p)
        'a b c d H2O'
    """

    def walk(tag: Tag) -> str:
        """Render descendants without mutating the parsed document."""
        parts = []
        for child in tag.children:
            if type(child) in (NavigableString, CData):
                parts.append(str(child))
            elif isinstance(child, Tag) and child.name not in {"table", "table-wrap"}:
                value = walk(child)
                lead_in = (
                    tag.name == "p"
                    and child.name == "bold"
                    and not "".join(parts).strip()
                    and _welded_to_next_word(child)
                )
                if child.name in BLOCK_ELEMENTS:
                    value = " " + value + " "
                elif _is_citation_marker(child):
                    # No space before a dash that follows: "[1</xref>-3]" is
                    # a range, and " -3" would read as a minus sign.
                    following = child.next_sibling
                    dash_next = (
                        isinstance(following, NavigableString)
                        and str(following)[:1] in _DASHES
                    )
                    value = " " + value + ("" if dash_next else " ")
                elif lead_in:
                    # A paragraph's bold lead-in label ("<bold>R 2.6</bold>We
                    # recommend") is not part of the sentence after it.
                    value = value + " "
                parts.append(value)
        return "".join(parts)

    return " ".join(walk(node).split())


def _rendered_by_enclosing_paragraph(p: Tag) -> bool:
    """Whether an outer ``<p>`` already renders this one.

    JATS nests paragraphs (a ``<list>`` or ``<fig>`` inside ``<p>``), and the
    outer paragraph's text includes them, so emitting both repeated the text.
    Tables are the exception: :func:`_block_text` leaves them to the table
    pass, so a paragraph inside one is not covered by an outer paragraph.
    """
    for parent in p.parents:
        if parent.name in {"table", "table-wrap"}:
            return False
        if parent.name == "p":
            return True
    return False


#: Named entities XML predefines; these already mean what they say.
_XML_PREDEFINED_ENTITIES = frozenset({"amp", "lt", "gt", "quot", "apos"})

#: HTML named entities as numeric character references. JATS and PMC define
#: these in an external DTD that is never loaded, so without this the parser
#: drops ``&nbsp;`` and ``&mdash;`` and welds the words either side together.
_HTML_ENTITY_REFS = {
    name[:-1]: "".join(f"&#{ord(char)};" for char in value)
    for name, value in html5.items()
    if name.endswith(";") and name[:-1] not in _XML_PREDEFINED_ENTITIES
}

#: CDATA sections and comments are matched first so they are left verbatim.
_ENTITY_REFERENCE = re.compile(
    r"<!\[CDATA\[.*?\]\]>|<!--.*?-->|&([A-Za-z][A-Za-z0-9]*);", re.DOTALL
)
#: The DOCTYPE's internal subset, after an optional BOM (decoded or as
#: latin-1 bytes), XML declaration, comments and processing instructions.
#: Only declarations here count, not a ``<!ENTITY`` quoted in the body.
#: Known limit: the match ends at the first ``]>``, so a declaration after an
#: entity value containing ``]>`` (``<!ENTITY x "a]>b">``) is missed and an
#: HTML name it redefines is rewritten anyway. Article XML does not do this.
_INTERNAL_SUBSET = re.compile(
    r"\A(?:\ufeff|\xef\xbb\xbf)?\s*(?:(?:<\?.*?\?>|<!--.*?-->)\s*)*"
    r"<!DOCTYPE[^\[>]*\[(.*?)\]\s*>",
    re.DOTALL,
)
_ENTITY_DECLARATION = re.compile(r"<!ENTITY\s+([A-Za-z_][\w.-]*)")


def _define_html_entities(data: Union[bytes, str]) -> Union[bytes, str]:
    """Rewrite undeclared HTML named entities as numeric character references.

    Bytes are rewritten in place without decoding, so a declared encoding
    stays true: references are ASCII and are only found in ASCII-compatible
    encodings. An entity the document declares itself keeps its declaration.

    UTF-16 and UTF-32 bytes are deliberately left alone: their references
    are not ASCII byte runs, so an undeclared ``&nbsp;`` there is still
    dropped by the parser, as it always was. PMC and the providers serve
    UTF-8.

    Examples:
        >>> _define_html_entities(b"A&nbsp;B &amp; C&mdash;D")
        b'A&#160;B &amp; C&#8212;D'
        >>> _define_html_entities('<!DOCTYPE a [<!ENTITY nbsp "x">]><a>&nbsp;</a>')
        '<!DOCTYPE a [<!ENTITY nbsp "x">]><a>&nbsp;</a>'
        >>> _define_html_entities("<a><![CDATA[&nbsp;]]>&unknownname;</a>")
        '<a><![CDATA[&nbsp;]]>&unknownname;</a>'
        >>> _define_html_entities("<a><![CDATA[<!ENTITY nbsp>]]>&nbsp;</a>")
        '<a><![CDATA[<!ENTITY nbsp>]]>&#160;</a>'
    """
    # latin-1 maps every byte to one code point and back, so bytes round-trip
    # exactly whatever encoding they are really in.
    text = data.decode("latin-1") if isinstance(data, bytes) else data
    subset = _INTERNAL_SUBSET.match(text)
    declared = set(_ENTITY_DECLARATION.findall(subset.group(1))) if subset else set()

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name is None or name in declared:
            return match.group(0)
        return _HTML_ENTITY_REFS.get(name, match.group(0))

    text = _ENTITY_REFERENCE.sub(replace, text)
    return text.encode("latin-1") if isinstance(data, bytes) else text


#: Byte-order marks that announce an encoding without a declaration.
_UNICODE_BOMS = (
    codecs.BOM_UTF32_LE,
    codecs.BOM_UTF32_BE,
    codecs.BOM_UTF16_LE,
    codecs.BOM_UTF16_BE,
)
_ENCODING_DECLARATION = re.compile(rb"\s*<\?xml[^>]*\bencoding\s*=")


def _decode_undeclared(data: bytes) -> Union[bytes, str]:
    r"""Decode bytes that declare no encoding and are not valid UTF-8.

    With no BOM or declaration XML is UTF-8, and lxml reads it so. Invalid
    UTF-8 is then most likely a legacy single-byte file, which lxml would
    fill with replacement characters; it is read as windows-1252, the last
    resort BeautifulSoup used. BeautifulSoup's own sniffing is not used: it
    read undeclared UTF-8 as MacRoman. Bytes that are mostly valid UTF-8 (a
    download cut mid-character, one stray byte) stay UTF-8, so one bad byte
    does not turn every "é" into "Ã©".

    Examples:
        >>> _decode_undeclared(b"<a>caf\xe9</a>")
        '<a>café</a>'
        >>> _decode_undeclared("<a>café</a>".encode())
        b'<a>caf\xc3\xa9</a>'
        >>> _decode_undeclared(b"<a>caf\xc3\xa9</a><b>\xc3")[-4:]
        b'<b>\xc3'
        >>> _decode_undeclared(b'<?xml version="1.0" encoding="ISO-8859-1"?><a>\xe9</a>')[-6:]
        b'>\xe9</a>'
    """
    if data.startswith(_UNICODE_BOMS) or _ENCODING_DECLARATION.match(
        data.removeprefix(codecs.BOM_UTF8)
    ):
        return data
    # final=False leaves out a character cut off at the very end, so a
    # truncated download is not counted against UTF-8.
    decoded = codecs.getincrementaldecoder("utf-8")(errors="replace").decode(
        data, final=False
    )
    # A U+FFFD the document really contains is not an invalid sequence.
    invalid = decoded.count("\ufffd") - data.count("\ufffd".encode())
    non_ascii = len(decoded) - len(decoded.encode("ascii", errors="ignore"))
    # Mostly valid UTF-8 is UTF-8 with a cut-off tail or a stray byte; lxml
    # replaces just those. In legacy single-byte text almost every non-ASCII
    # byte is an invalid sequence.
    if invalid and invalid >= non_ascii - invalid:
        return data.decode("windows-1252", errors="replace")
    return data


def _parse(data: Union[bytes, str]) -> Optional[BeautifulSoup]:
    """Parse untrusted article XML, returning None when it holds no document.

    lxml parses first (see :func:`_parse_root`). Handing raw bytes straight to
    BeautifulSoup lost the whole body when the document declared an entity.
    The expanded tree is then re-read by BeautifulSoup, which the rendering
    below is written against.
    """
    root = _parse_root(data)
    if root is None:
        return None
    return BeautifulSoup(etree.tostring(root), "xml")


def _parse_root(
    data: Union[bytes, str], *, recover: bool = True
) -> Optional[etree._Element]:
    """Parse untrusted XML with lxml, returning its root, or None when it holds no document.

    Uses the settings every XML extractor shares (see
    :mod:`~linkml_reference_validator.etl.extract.untrusted_xml`): internal
    entities are expanded, external ones (XXE) and the network are never
    read, and libxml2's amplification limit stops billion laughs.

    Args:
        data: The document.
        recover: Keep what parses from malformed input. Recovery can drop
            text silently (a second root element, say), so a caller that
            would rather keep the raw document passes False and gets None.

    Examples:
        >>> _parse_root(b"<a><b>x</b></a>").tag
        'a'
        >>> _parse_root(b"no markup") is None
        True
        >>> _parse_root(b"<a>one</a><b>two</b>").tag
        'a'
        >>> _parse_root(b"<a>one</a><b>two</b>", recover=False) is None
        True
    """
    if isinstance(data, bytes):
        data = _decode_undeclared(data)
    data, encoding = encode_for_parser(_define_html_entities(data))
    parser = untrusted_xml_parser(encoding=encoding, recover=recover)
    try:  # untrusted external input: even recover mode rejects an empty document
        root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError as e:
        logger.info("Could not parse XML: %s", e)
        return None
    if root is None:
        logger.info("XML held no root element")
        return None
    if parser.error_log:
        # A truncated download parses to a partial tree; say so, or a cut-off
        # body is cached as if it were the whole article.
        logger.info(
            "XML was malformed; recovered from %d error(s), first: %s",
            len(parser.error_log),
            parser.error_log[0].message,
        )
    return root


def _table_heading(wrap: Tag) -> str:
    """Read only the label/caption owned by this wrapper, not nested wrappers."""
    parts = []
    for name in ("label", "caption"):
        node = next(
            (n for n in wrap.find_all(name) if n.find_parent("table-wrap") is wrap),
            None,
        )
        if node is not None:
            parts.append(_block_text(node))
    return " ".join(part for part in parts if part)


def _tables_as_text(soup: BeautifulSoup) -> list[str]:
    """Render each table once in document order, using source cells, not a grid.

    Row/column spans are explicit annotations; values are never replicated or
    assigned to inferred columns. Header rows count toward the 200-row limit.
    """
    sections = []
    for table in soup.find_all(["table-wrap", "table", "table-wrap-foot"]):
        if table.find_parent(["sub-article", "response"]):
            continue
        if table.name == "table-wrap":
            heading = _table_heading(table)
            if heading:
                sections.append("## " + heading)
            continue
        wrap = table.find_parent("table-wrap")
        if wrap is None:
            # This pass targets JATS tables, not arbitrary XML layout tables.
            continue
        if table.name == "table-wrap-foot":
            note = _block_text(table)
            if note:
                sections.append(note)
            continue
        # Named wrapper headings were emitted at their own document position.
        heading = "" if _table_heading(wrap) else "Table"
        if table.find_parent(["table", "table-wrap"]) is not wrap:
            heading = "Nested table"
        rows = [
            row for row in table.find_all("tr") if row.find_parent("table") is table
        ]
        rendered = []
        for row in rows[:MAX_TABLE_ROWS]:
            cells = []
            for cell in row.find_all(["th", "td"]):
                if (
                    cell.find_parent("tr") is not row
                    or cell.find_parent("table") is not table
                ):
                    continue
                value = _block_text(cell).replace("\\", "\\\\").replace("|", "\\|")
                for span in ("rowspan", "colspan"):
                    if cell.has_attr(span) and str(cell[span]) != "1":
                        value += f" [{span}={cell[span]}]"
                cells.append(value)
            if cells:
                rendered.append("| " + " | ".join(cells) + " |")
        if len(rows) > MAX_TABLE_ROWS:
            rendered.append(f"[Table truncated after {MAX_TABLE_ROWS} rows.]")
        if rendered:
            sections.append(
                ("## " + heading + "\n\n" if heading else "") + "\n".join(rendered)
            )
    return sections


@ExtractorRegistry.register
class XMLExtractor(Extractor):
    """Extract body text from JATS/PMC article XML.

    Returns main-article body paragraphs followed by labeled tables and notes,
    including floats-group content. Sub-article and response content is excluded.
    Table cells retain inline text and explicitly annotate spans; the first 200
    source rows per table are retained, with a notice when rows are omitted.
    Returns None when neither body paragraphs nor table content exists, and when
    the body holds one of
    PMC's placeholder notices instead of the article itself.

    Examples:
        >>> xml = b"<article><body><p>Hello body.</p></body></article>"
        >>> XMLExtractor().extract(xml)
        'Hello body.'
        >>> table = "<article><table-wrap><table><tr><td>Yes</td></tr></table></table-wrap></article>"
        >>> XMLExtractor().extract(table)
        '## Table\\n\\n| Yes |'
        >>> stub = b"<article><body><p>Text cannot be obtained from PMC.</p></body></article>"
        >>> XMLExtractor().extract(stub) is None
        True
    """

    @classmethod
    def formats(cls) -> list[str]:
        return ["xml"]

    def extract(
        self, data: Union[bytes, str], *, content_type: Optional[str] = None
    ) -> Optional[str]:
        soup = _parse(data)
        if soup is None:
            return None
        body = next(
            (
                node
                for node in soup.find_all("body")
                if not node.find_parent(["sub-article", "response"])
            ),
            None,
        )
        paragraphs = (
            [
                p
                for p in body.find_all("p")
                if not p.find_parent(["sub-article", "response"])
                and not _rendered_by_enclosing_paragraph(p)
            ]
            if body
            else []
        )
        text = "\n\n".join(
            rendered
            for p in paragraphs
            if not p.find_parent("table-wrap") and (rendered := _block_text(p))
        )

        # Judged on the extracted body, not the raw markup: a citation title or
        # a methods sentence elsewhere in the document says nothing about
        # whether PMC served us the article.
        if is_stub_notice(text):
            # Logged at info, not debug: silently discarding an article is what
            # made the original over-matching bug so hard to spot.
            logger.info(
                "Discarding a %d-character PMC placeholder notice; no full text "
                "was served for this article",
                len(text),
            )
            return None

        # Keep existing attribution/alternative prose that the renderer does not
        # emit. Table content must not inflate the stub check above.
        text = "\n\n".join(
            rendered
            for p in paragraphs
            if (rendered := _block_text(p))
            and not (
                p.find_parent("table-wrap")
                and p.find_parent(["label", "caption", "table", "table-wrap-foot"])
            )
        )
        return (
            "\n\n".join(part for part in [text, *_tables_as_text(soup)] if part) or None
        )


#: Element names that always start a new line, even inside running text,
#: compared on the lowercased local name. Only true breaks are listed: a
#: ``<BR/>`` or a nested ``<P>``. ``div`` also covers eCFR's numbered
#: ``DIV1`` to ``DIV9``. A name such as ``title`` is left out, since TEI puts
#: it inside a sentence (``See <title>Hamlet</title> act 1``).
XML_BREAK_ELEMENTS = frozenset({"p", "para", "li", "tr", "row", "br", "section", "sec"})
#: Element names whose content is running text, so a lone child element is
#: inline even with no text beside it (``<P><I>Identification.</I></P>``).
XML_TEXT_BLOCK_ELEMENTS = frozenset({"p", "para", "head", "title", "li"})
_NUMBERED_BREAK = re.compile(r"div\d*|h\d")


def _local_name(element: etree._Element) -> str:
    """An element's local name, lowercased.

    Examples:
        >>> _local_name(etree.fromstring(b'<x:P xmlns:x="urn:x"/>'))
        'p'
    """
    return str(etree.QName(element).localname).lower()


def _is_break(name: str) -> bool:
    """Report whether an element of this local name always starts a new line.

    Examples:
        >>> _is_break("div8"), _is_break("p"), _is_break("h2")
        (True, True, True)
        >>> _is_break("i"), _is_break("title")
        (False, False)
    """
    return name in XML_BREAK_ELEMENTS or _NUMBERED_BREAK.fullmatch(name) is not None


def _has_direct_text(element: etree._Element) -> bool:
    """Report whether an element holds text of its own, beside any children.

    Examples:
        >>> _has_direct_text(etree.fromstring(b"<P>(a) <I>x</I></P>"))
        True
        >>> _has_direct_text(etree.fromstring(b"<rec>\\n  <a>x</a>\\n  <b>y</b>\\n</rec>"))
        False
    """
    if element.text and element.text.strip():
        return True
    return any(child.tail and child.tail.strip() for child in element)


def xml_to_text(data: Union[bytes, str]) -> Optional[str]:
    r"""Flatten any XML document to readable text, for caching ``url:`` responses.

    The fallback for XML that :class:`XMLExtractor` does not read as an
    article, such as a CFR section from the eCFR versioner API. Tags and
    attributes are dropped and every text node is kept, in document order.
    Entities and CDATA are decoded by the parser; comments and processing
    instructions are not text, though the text after them is.

    An element starts and ends a line when it is a block, and adds nothing
    when it is inline, so ``<I>Identification.</I> Zinc`` reads as
    ``Identification. Zinc`` and a quote can run across the tag. An element is
    inline when its parent is running text: the parent holds text of its own
    (mixed content, as with ``<I>`` inside ``<P>``), or it is inline itself
    (``<B>`` inside that ``<I>``) or named in :data:`XML_TEXT_BLOCK_ELEMENTS`
    and holds at most one element. A name in :data:`XML_BREAK_ELEMENTS` is a
    block wherever it appears. Any other element is a block, so the fields
    of a record such as ``<name>X</name><id>Y</id>`` do not run together,
    even inside a ``<li>``. Erring toward a break is deliberate: matching
    normalizes whitespace, so a break never stops a quote matching, while
    two words welded together would. Whitespace runs collapse to one space, and lines are
    stripped and never blank.

    Returns None when the input is not well-formed XML, or holds no text.
    Malformed XML is not recovered, because recovery can drop text without
    a trace (everything after a second root element, for one); the caller
    keeps the document as it was instead.

    Examples:
        >>> xml_to_text(b"<DIV8><HEAD>Sec. 1</HEAD><P>(a) <I>Identification.</I> Zinc</P></DIV8>")
        'Sec. 1\n(a) Identification. Zinc'
        >>> xml_to_text(b"<rec><name>Resin</name><class>2</class></rec>")
        'Resin\n2'
        >>> xml_to_text(b"<p>A &amp; B<br/>C</p>")
        'A & B\nC'
        >>> xml_to_text(b"<P>a <I><B>bold italic</B></I> d</P>")
        'a bold italic d'
        >>> xml_to_text(b"not xml") is None
        True
    """
    root = _parse_root(data, recover=False)
    if root is None:
        return None
    # Comments, processing instructions and unresolved entity references are
    # not text, but the text after them is. Unwrapping them first merges that
    # tail into its neighbour; iterwalk would not visit them at all.
    etree.strip_tags(root, etree.Comment, etree.PI, etree.Entity)
    lines: list[str] = []
    line: list[str] = []

    def end_line() -> None:
        text = " ".join("".join(line).split())
        if text:
            lines.append(text)
        line.clear()

    # One flag per open element: are its children running text? iterwalk
    # keeps this iterative, so a deeply nested document is flattened like any
    # other.
    running_text: list[bool] = []
    blocks: list[bool] = []
    for event, element in etree.iterwalk(root, events=("start", "end")):
        if event == "start":
            name = _local_name(element)
            inline = bool(running_text and running_text[-1]) and not _is_break(name)
            block = not inline
            blocks.append(block)
            # Running text passes down through formatting (<I><B>), but not
            # through an element holding only several elements with no text
            # between them: those are fields or cells, and a break between
            # them costs a quote nothing, where welding them would.
            running_text.append(
                _has_direct_text(element)
                or ((inline or name in XML_TEXT_BLOCK_ELEMENTS) and len(element) <= 1)
            )
            if block:
                end_line()
            if element.text:
                line.append(element.text)
        else:
            running_text.pop()
            if blocks.pop():
                end_line()
            if element.tail and element is not root:
                line.append(element.tail)
    end_line()
    return "\n".join(lines) or None
