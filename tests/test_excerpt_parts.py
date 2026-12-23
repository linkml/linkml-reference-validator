"""How the parts of a quote joined with ``...`` relate to the reference.

Parts must occur in the order written, optionally within a maximum distance of
each other (issue #181), and every part must have words to compare (issue #182).
"""

import pytest
from pydantic import ValidationError

from linkml_reference_validator.cli.shared import load_validation_config
from linkml_reference_validator.models import (
    ReferenceContent,
    ReferenceValidationConfig,
    RepairActionType,
    SupportingTextMatch,
)
from linkml_reference_validator.validation.repairer import SupportingTextRepairer
from linkml_reference_validator.validation.supporting_text_validator import (
    SupportingTextValidator,
)

FAR_APART = (
    "Drug X reduced mortality in the treatment group. "
    + "Unrelated filler sentence about the study design. " * 40
    + "Placebo had no effect on any outcome."
)
DRUG_X = "Drug X reduced mortality in the treatment group."


def find(
    quote: str, content: str, content_type: str = "full_text", **settings
) -> SupportingTextMatch:
    """Match ``quote`` against ``content`` under the given config settings."""
    reference = ReferenceContent(
        reference_id="file:doc.txt", content=content, content_type=content_type
    )
    validator = SupportingTextValidator(ReferenceValidationConfig(**settings))
    return validator.find_text_in_reference(quote, reference)


# --- Order (#181) ---


@pytest.mark.parametrize(
    "quote", ["Placebo ... reduced mortality", "no effect ... Drug X"]
)
def test_parts_out_of_order_are_not_found(quote):
    """The two quotes from issue #181 fail, with a message that says why."""
    match = find(quote, FAR_APART)
    assert not match.found
    assert "order" in (match.error_message or "")
    assert match.suggested_fix is None


def test_order_can_be_turned_off():
    """A corpus that relies on any-order matching can keep it."""
    assert find("no effect ... Drug X", FAR_APART, ordered_excerpt_parts=False).found


@pytest.mark.parametrize(
    "quote,content",
    [
        ("A ... C", "A then B then C"),
        ("A ... B ... C", "A then B then C"),
        # The first part also occurs after the second.
        ("PTEN ... AKT", "PTEN inhibits AKT, so PTEN matters"),
        # The second part also occurs before the first.
        ("AKT ... PTEN", "PTEN inhibits AKT, so PTEN matters"),
        # Nothing omitted between the parts.
        ("PTEN inhibits ... AKT", "PTEN inhibits AKT"),
        # A repeated part needs two occurrences, and has them.
        ("PTEN ... PTEN", "PTEN and PTEN"),
        # Superscript citations welded onto the first part's last word.
        ("a tumor suppressor ... in mice", "PTEN is a tumor suppressor12 found in mice"),
    ],
)
def test_parts_in_order_are_found(quote, content):
    """Any choice of occurrences that puts the parts in order is enough."""
    assert find(quote, content).found


@pytest.mark.parametrize(
    "quote,content",
    [
        ("C ... A", "A then B then C"),
        ("A ... C ... B", "A then B then C"),
        ("PTEN ... PTEN", "PTEN once"),
        ("loss of PTEN ... PTEN activates", "loss of PTEN activates AKT"),
    ],
)
def test_parts_may_not_reverse_or_overlap(quote, content):
    """One stretch of the reference cannot serve as two parts."""
    assert not find(quote, content).found


def test_a_missing_part_is_still_reported_as_missing():
    """A part that occurs nowhere is not blamed on the order."""
    match = find("Placebo ... cured everyone", FAR_APART)
    assert "not found as substring: 'cured everyone'" in (match.error_message or "")


@pytest.mark.parametrize("content_type", ["local_svg", "local_drawio"])
def test_figure_labels_have_no_order(content_type):
    """The order of labels in a figure file says nothing about the figure."""
    labels = "activates AKT\n\nmTOR\n\nPTEN"
    assert find("PTEN ... activates AKT", labels, content_type, max_excerpt_gap=1).found


# --- Distance (#181) ---


def test_distance_is_unlimited_by_default():
    """Parts in order match however far apart they are."""
    assert find("Drug X ... no effect", FAR_APART).found


def test_parts_too_far_apart_are_not_found():
    """With a limit, the message names the setting."""
    match = find("Drug X ... no effect", FAR_APART, max_excerpt_gap=200)
    assert not match.found
    assert "max_excerpt_gap" in (match.error_message or "")
    assert find("Drug X ... mortality", FAR_APART, max_excerpt_gap=200).found


def test_gap_counts_non_whitespace_characters_between_parts():
    """The limit is inclusive, and measured like the other excerpt lengths."""
    content = "alpha bb cc omega"
    assert find("alpha ... omega", content, max_excerpt_gap=4).found
    assert not find("alpha ... omega", content, max_excerpt_gap=3).found


def test_a_later_occurrence_can_satisfy_the_gap():
    """Taking only the first occurrence of each part would miss the close pair."""
    content = "Drug X was studied. " + "Filler words. " * 50 + "Drug X reduced mortality."
    assert find("Drug X ... mortality", content, max_excerpt_gap=10).found


def test_gap_applies_between_neighbouring_parts():
    """Each gap is held to the limit, not the span of the whole quote."""
    content = "one aaaa two bbbb three"
    assert find("one ... two ... three", content, max_excerpt_gap=4).found


def test_gap_settings_are_checked():
    """A distance limit needs an order, so it cannot be set with order off."""
    with pytest.raises(ValidationError):
        ReferenceValidationConfig(max_excerpt_gap=-1)
    with pytest.raises(ValidationError, match="ordered_excerpt_parts"):
        ReferenceValidationConfig(max_excerpt_gap=10, ordered_excerpt_parts=False)


@pytest.mark.parametrize(
    "setting,quote,expected",
    [
        ("ordered_excerpt_parts: false", "no effect ... Drug X", True),
        ("max_excerpt_gap: 200", "Drug X ... no effect", False),
    ],
)
def test_settings_are_read_from_a_config_file(tmp_path, setting, quote, expected):
    """The settings work where the documentation says to put them."""
    config_file = tmp_path / "config.yaml"
    config_file.write_text(f"validation:\n  {setting}\n")
    validator = SupportingTextValidator(load_validation_config(config_file))
    reference = ReferenceContent(reference_id="file:doc.txt", content=FAR_APART)
    assert validator.find_text_in_reference(quote, reference).found is expected


# --- Repair agrees with validation (#181) ---


def test_repair_does_not_confirm_parts_out_of_order():
    """A character fix must not be offered for a quote validation still rejects."""
    reference = ReferenceContent(
        reference_id="PMID:1", content="Cells fix CO₂ in light. Oxygen rises at noon."
    )
    result = SupportingTextRepairer(ReferenceValidationConfig()).attempt_repair(
        "Oxygen rises ... fix CO2", "PMID:1", reference
    )
    assert not result.is_repaired


def test_repair_does_not_call_misplaced_parts_fabricated():
    """Every part is in the reference, so removal is the wrong advice."""
    reference = ReferenceContent(reference_id="PMID:1", content=FAR_APART)
    result = SupportingTextRepairer(ReferenceValidationConfig()).attempt_repair(
        "no effect ... Drug X", "PMID:1", reference
    )
    assert not result.is_repaired
    assert [action.action_type for action in result.actions] == [RepairActionType.UNVERIFIABLE]
    assert "order" in result.message


# --- Parts without words (#182) ---


@pytest.mark.parametrize("quote", ["-", "!?", "…", "(+)", "- ... (+)"])
def test_punctuation_alone_is_not_a_quote(quote):
    """Nothing is left to compare, so it cannot match every document."""
    match = find(quote, DRUG_X)
    assert not match.found
    assert "only punctuation" in (match.error_message or "")


@pytest.mark.parametrize(
    "quote,part",
    [
        ("Drug X reduced mortality ... (+)", "(+)"),
        ("- ... Drug X reduced mortality", "-"),
        # A full stop left over after a closing ellipsis is still a part.
        ("Drug X reduced mortality ... .", "."),
    ],
)
def test_a_punctuation_part_is_named(quote, part):
    """A part that would go unchecked fails the quote, and the message names it."""
    match = find(quote, DRUG_X)
    assert not match.found
    assert f"'{part}'" in (match.error_message or "")


@pytest.mark.parametrize("quote", ["±", "<", "≥", "5", "β", "_"])
def test_symbols_with_meaning_are_compared(quote):
    """Symbols that normalize to words are looked up, not rejected outright."""
    assert find(quote, f"before {quote} after").found
    assert "not found" in (find(quote, DRUG_X).error_message or "")


def test_matching_primitive_rejects_a_wordless_part():
    """The primitive is safe even if a caller skips the excerpt check."""
    validator = SupportingTextValidator(ReferenceValidationConfig())
    match = validator._substring_match(["Drug X", "(+)"], DRUG_X)
    assert not match.found
    assert "only punctuation" in (match.error_message or "")
    assert not SupportingTextValidator.contains_words("", "anything")


def test_wordless_part_is_rejected_without_fetching(mocker):
    """It is a defect in the data, so no reference is needed to report it."""
    validator = SupportingTextValidator(ReferenceValidationConfig())
    spy = mocker.patch.object(validator.fetcher, "fetch")
    assert not validator.validate("Drug X ... (+)", "PMID:1").is_valid
    spy.assert_not_called()


def test_repair_reports_a_wordless_part_as_insufficient():
    """Repair asks for a real quote rather than guessing one."""
    result = SupportingTextRepairer(ReferenceValidationConfig()).repair_single("-", "PMID:1")
    assert result.actions[0].action_type == RepairActionType.INSUFFICIENT_EXCERPT


# --- Parenthesized ellipsis ---


@pytest.mark.parametrize(
    "quote,expected",
    [
        ("Drug X reduced mortality (...)", True),
        ("(...) reduced mortality", True),
        ("Drug X (...) treatment group", True),
        ("Drug X ( .... ) treatment group", True),
        # It marks omitted text, so the order still counts.
        ("treatment group (...) Drug X", False),
        # Nothing but an omission is still not a quote.
        ("(...)", False),
        # Other parentheses around text are left alone.
        ("Drug X (reduced ... treatment) group", True),
    ],
)
def test_parenthesized_ellipsis_marks_omitted_text(quote, expected):
    """``(...)`` works like ``...``, leaving no stray parenthesis to check."""
    assert find(quote, DRUG_X).found is expected
