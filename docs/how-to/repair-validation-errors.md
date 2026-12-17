# How to Repair Validation Errors

This guide explains how to use the `repair` command to automatically fix or flag supporting text validation errors.

## Overview

After validating your data files, you may find validation errors due to:

1. **Minor text differences** - Unicode/ASCII variations (CO2 vs CO₂)
2. **Missing ellipsis connectors** - Non-contiguous text without `...` separators
3. **Fabricated snippets** - Text that doesn't appear in the reference
4. **Missing abstracts** - References without available content

The `repair` command attempts to fix these issues automatically or flags them for manual review.

### Typographic ligatures already match

Validation folds Latin compatibility ligatures on both the reference content and
the quote, including each part separated by `...`. For example, PDF-extracted
`amyloid ﬁbrils` matches `amyloid fibrils` without a repair. The supported folds
are `ﬀ → ff`, `ﬁ → fi`, `ﬂ → fl`, `ﬃ → ffi`, `ﬄ → ffl`, `ﬅ/ﬆ → st`, and
`Ĳ/ĳ → IJ/ij`. IJ is included because Unicode gives it a compatibility
decomposition into I and J; ordinary case normalization still applies.

The distinct letters `Æ/æ` and `Œ/œ` remain distinct from `AE/ae` and `OE/oe`.
Equating these letters would accept spelling changes beyond typographic repair.
Validation uses an explicit ligature table instead of broad Unicode NFKC
normalization so this change does not equate scientific notation such as `H₂O`
with `H2O` or `10⁶` with `106`. The micro sign `µ` and Greek `μ` *are* treated
as the same letter, since sources use them interchangeably (`5 µM` matches
`5 μM`), as are the variant Greek forms `ϕ ϵ ϑ ϐ ϖ ϰ ϱ` and the ordinary
letters they stand for.

### Unmapped PDF glyphs do not match

Some PDFs draw a glyph without saying which character it is, so text extraction
gets no character at all. This is common for `fi`/`fl` ligatures, and sometimes
happens for digits or minus signs. PDF extraction writes U+FFFD (`�`) in its
place and logs a warning with the count, so cached text reads `in�ammation`.
Validation does not guess the missing character: a quote containing
`inflammation` will not match that text. Check the cached file for `�` and
quote around the damaged word or supply better full text.

Matching treats `�` like punctuation, so the damaged word splits in two: the
cached text above reads as `in ammation`. A quote that starts or ends inside
the damaged word still matches, so `ammation of the gut` matches
`in�ammation of the gut`.

## Quick Start

### Repair a Single Quote

```bash
linkml-reference-validator repair text "CO2 levels were measured" PMID:12345678
```

Output:
```
✓ Repaired successfully
  Original: CO2 levels were measured
  Repaired: CO₂ levels were measured
  Action: CHARACTER_NORMALIZATION
  Confidence: HIGH
```

### Repair a Data File (Dry Run)

```bash
linkml-reference-validator repair data disease.yaml \
  --schema schema.yaml \
  --dry-run
```

### Apply Repairs

```bash
linkml-reference-validator repair data disease.yaml \
  --schema schema.yaml \
  --no-dry-run
```

## Understanding Confidence Levels

The repair command uses confidence thresholds to determine how to handle each error:

| Confidence | Score Range | Action |
|------------|-------------|--------|
| **HIGH** | 0.95-1.00 | Auto-fix safely |
| **MEDIUM** | 0.80-0.95 | Suggest fix, needs review |
| **LOW** | 0.50-0.80 | Flag for manual review |
| **VERY_LOW** | 0.00-0.50 | Recommend removal |

The score ranges are the defaults. A fuzzy match is graded by the repair
config's `auto_fix_threshold`, `suggest_threshold` and `removal_threshold`, so
raising `auto_fix_threshold` (or passing `--auto-fix-threshold`) turns
borderline auto-fixes into suggestions, and lowering it does the reverse. The
three must be in order, `removal <= suggest <= auto_fix`. A lower threshold
you leave unset follows one you set below it (`auto_fix_threshold: 0.75` alone
also lowers `suggest_threshold` to 0.75), and `--auto-fix-threshold` lowers the
other two with it. Thresholds you set out of order are an error.
The flag overrides the config file only when it is given. Character
normalization and ellipsis repairs are not scored, so the thresholds do not
apply to them.

## Repair Strategies

### 1. Character Normalization (High Confidence)

Fixes common Unicode/ASCII differences automatically:

**Before:**
```yaml
supporting_text: "CO2 levels were measured"
```

**After:**
```yaml
supporting_text: "CO₂ levels were measured"
```

Common mappings:
- `CO2` → `CO₂`
- `H2O2` → `H₂O₂`
- `H2O` → `H₂O`
- `O2` → `O₂`
- `+/-` → `±`
- `+-` → `±`

Where a mapping starts or ends with a letter or digit, it applies only if no
letter or digit sits directly next to it on that side. So `O2` is left alone in
`CDKN2A` and `N2` in `HEK293N2`. The same rule also skips formulas joined to a
coefficient or prefix, such as `6CO2`, `2H2O2` and `pCO2`. Fix those by hand.
A mapping that starts and ends with punctuation, such as `+/-`, applies
anywhere, so `5+/-2` becomes `5±2`. All mappings are applied in one pass,
longest first.

Validation reads `+-` (except before a letter), `+/-` and `±` all as the same
word, ignores other punctuation, spells out Greek letters and folds ligatures,
so it cannot confirm a mapping that changes only those, such as `+-` → `±` or a
custom `alpha` → `α`. Such a mapping is kept only when the reference contains
the repaired text exactly as written, apart from case and whitespace.
That is what keeps `Ca2+-dependent` from becoming `Ca2±dependent`.

Quotes with `...` or `[editorial brackets]` are checked part by part, the same
way validation checks them.

### 2. Ellipsis Insertion (Medium Confidence)

When text parts exist in the reference but aren't contiguous:

**Before:**
```yaml
supporting_text: "Disease X affects children. Treatment involves medication Y."
```

**After:**
```yaml
supporting_text: "Disease X affects children. ... Treatment involves medication Y."
```

This requires manual review because the context between parts may be important.

### 3. Fuzzy Match Correction (Variable Confidence)

Suggests the closest matching text from the reference:

```
Suggested fix (85%): "Haemophilus influenzae type b" → "H. influenzae type b"
```

Use with caution - verify the suggestion preserves the intended meaning.

A correction that would change what the quote claims is reported, but never
offered or applied as the fix:

- **It drops a word of the quote,** such as "no" or "in mice".
- **It swaps a word for one that differs only in a prefix,** such as
  "unaffected" for "affected", "hyperphosphorylated" for
  "hypophosphorylated", or "intracellular" for "extracellular". This holds
  even when the quote also has a typo ("unaffectd").
- **It adds a negation** the quote doesn't have, such as "not", "never",
  "without" or "failed to".

Words of three letters or fewer must match exactly, so "in" is never
corrected to "on". These checks err towards caution, so some real typos go
unfixed and need fixing by hand: a typo in a word's first few letters can look
like a changed prefix ("ctivation" reads as "activation" without its "a").

### 4. Removal Recommendation (Very Low Confidence)

Flags text that appears fabricated or hallucinated:

```
RECOMMENDED REMOVALS:
  PMID:34567890 at evidence[2].supporting_text:
    Similarity: 8%
    Snippet: 'This completely made up text...'
```

**Never auto-removed** - always requires manual review.

## Configuration File

Create `.linkml-reference-validator.yaml` for project-specific settings. You can
include both validation and repair settings:

```yaml
validation:
  reference_prefix_map:
    geo: GEO
    NCBIGeo: GEO

repair:
  # Confidence thresholds
  auto_fix_threshold: 0.95
  suggest_threshold: 0.80
  removal_threshold: 0.50

  # Character mappings
  character_mappings:
    "+/-": "±"
    "CO2": "CO₂"
    "H2O": "H₂O"
    "O2": "O₂"
    "N2": "N₂"

  # References to skip (known issues)
  skip_references:
    - "PMID:12345678"

  # References trusted despite low similarity
  trusted_low_similarity:
    - "PMID:98765432"
```

Use with:
```bash
linkml-reference-validator repair data file.yaml \
  --schema schema.yaml \
  --config .linkml-reference-validator.yaml
```

## Command Reference

### `repair text`

Repair a single supporting text quote.

```bash
linkml-reference-validator repair text <TEXT> <REFERENCE_ID> [OPTIONS]
```

**Options:**
- `--cache-dir PATH` - Directory for caching references
- `--verbose` - Show detailed output
- `--auto-fix-threshold FLOAT` - Minimum similarity for auto-fixes

**Examples:**
```bash
# Basic repair
linkml-reference-validator repair text "CO2 levels" PMID:12345678

# With verbose output
linkml-reference-validator repair text "protein functions" PMID:12345678 --verbose

# Custom threshold
linkml-reference-validator repair text "text" PMID:123 --auto-fix-threshold 0.98
```

### `repair data`

Repair supporting text in a data file.

```bash
linkml-reference-validator repair data <DATA_FILE> --schema <SCHEMA> [OPTIONS]
```

**Options:**
- `--schema PATH` - Path to LinkML schema (required)
- `--target-class CLASS` - Target class to validate
- `--dry-run / --no-dry-run` - Show changes without applying (default: dry-run)
- `--auto-fix-threshold FLOAT` - Minimum similarity for auto-fixes (default: the config file's `auto_fix_threshold`, else 0.95)
- `--output PATH` - Output file path (default: overwrite the input, keeping a `.bak` backup). When given with `--no-dry-run`, it is always written, as an unchanged copy of the input when there is nothing to fix, and the input itself is not touched, so no backup is made
- `--config PATH` - Path to repair configuration file
- `--cache-dir PATH` - Directory for caching references
- `--verbose` - Show detailed output

**Examples:**

```bash
# Dry run (default)
linkml-reference-validator repair data disease.yaml \
  --schema schema.yaml

# Apply fixes
linkml-reference-validator repair data disease.yaml \
  --schema schema.yaml \
  --no-dry-run

# Output to new file
linkml-reference-validator repair data disease.yaml \
  --schema schema.yaml \
  --no-dry-run \
  --output repaired.yaml

# With custom config
linkml-reference-validator repair data disease.yaml \
  --schema schema.yaml \
  --config .linkml-reference-validator.yaml
```

## Best Practices

### 1. Always Start with Dry Run

```bash
# First, see what would be changed
linkml-reference-validator repair data file.yaml --schema schema.yaml --dry-run

# Review the report carefully, then apply
linkml-reference-validator repair data file.yaml --schema schema.yaml --no-dry-run
```

### 2. Review Suggested Fixes

High-confidence fixes (character normalization) are safe to auto-apply. But always review:
- Ellipsis insertions (may lose important context)
- Fuzzy corrections (may change meaning)

### 3. Handle Removals Manually

Items flagged for removal are **never automatically deleted**. Review each one:
- Verify the text isn't actually in the reference
- Check if you have the wrong PMID
- Consider finding an alternative reference

### 4. Use Skip Lists for Known Issues

If a reference is known to have issues (no abstract, behind paywall), add it to skip list:

```yaml
repair:
  skip_references:
    - "PMID:12345678"  # No abstract available
```

### 5. Trust List for Verified References

If you've manually verified a low-similarity match is correct:

```yaml
repair:
  trusted_low_similarity:
    - "PMID:98765432"  # Verified manually
```

## Troubleshooting

### "No evidence items found to repair"

Your data file doesn't match the expected evidence structure. Ensure your schema has:
- A field named `supporting_text` or `snippet`
- A field named `reference` or `reference_id`

### "Flagged for removal - text not found"

The supporting text wasn't found in the reference. Possible causes:
- Text is paraphrased, not quoted
- Text is in figures/tables (not extracted)
- Wrong PMID
- AI-generated/hallucinated quote

### "Supporting text is empty"

The excerpt is empty or whitespace-only, so there is nothing to match against
the reference. This is usually a bug in whatever generated the data (for
example, a string slice with a backwards range yielding `""`).

Empty excerpts cannot be repaired automatically — there is no text to correct,
and fuzzy-matching nothing against the reference would invent a quote. They
appear under **INSUFFICIENT EXCERPTS (nothing to verify)** in the report, so
you can supply the real quote or drop the evidence item.

They are deliberately *not* counted as removals. A removal recommendation means
"this quote does not match the reference", a verdict reached by comparing the
two; here no comparison happened. So `removal_count` excludes them and the
action type is `INSUFFICIENT_EXCERPT`, not `REMOVAL` — worth knowing if you
script against the report. They do still make `repair data` exit non-zero.

### "Supporting text is too short"

The excerpt is below the `min_excerpt_length` you configured (off by default,
and set under `validation:`; see
[How It Works](../concepts/how-it-works.md)). A very short excerpt matches
almost any paper by chance, so it is weak evidence even when the match succeeds.

Like empty excerpts, these report under **INSUFFICIENT EXCERPTS** rather than
being repaired: there is no way to guess which longer passage the curator meant.

### "Supporting text has a part that is only punctuation"

The excerpt, or one of its parts between `...`, has no words, such as `-` or
`(+)`. Punctuation is ignored when matching, so that part cannot be checked.
Remove it, or quote the words around it. These also report under
**INSUFFICIENT EXCERPTS**.

### "Text parts all occur in the reference, but not one after another"

Every part of a `...` quote is in the reference, but not in the order you wrote
them, or two parts overlap. Put the parts in the reference's order, or cite them
as separate excerpts. A similar message reports parts further apart than
`max_excerpt_gap`.

Repair does not reorder the parts for you, since that can change what the quote
says. It reports these under **UNVERIFIABLE**, not as removals, because the words
are not fabricated. See
[Editorial Conventions](../concepts/editorial-conventions.md#order-matters).

### "Reference content not available"

The reference exists but has no retrievable content:
- Abstract-only paper with no PMC access
- Very old paper
- Retracted article

Add to skip list to ignore during repair:
```yaml
repair:
  skip_references:
    - "PMID:NOABSTRACT001"
```

### Validation Failed with "only abstract available"

When you see an error like:

```
Text part not found as substring: 'excerpt from methods section'
(note: only abstract available for PMID:16888623, full text may contain this excerpt)
```

This means the excerpt may exist in the paper's full text, but only the abstract was accessible. Here's what to do:

#### Option 1: Find the PMC Version

Search [PubMed Central](https://www.ncbi.nlm.nih.gov/pmc/) for the article. If it has a PMC ID:

```yaml
# Instead of
reference: PMID:16888623

# Use
reference: PMC:3458566
```

The validator will fetch full text from PMC automatically.

#### Option 2: Use a Local File

If you have access to the full text (PDF, HTML, or text):

1. Save the text content as markdown:
   ```bash
   # Extract text from PDF (if you have one)
   # Or copy/paste relevant sections
   echo "# Article Title

   Full text content here..." > papers/pmid_16888623.md
   ```

2. Reference the local file:
   ```yaml
   reference: file:./papers/pmid_16888623.md
   ```

See [Using Local Files and URLs](use-local-files-and-urls.md) for details.

#### Option 3: Use a URL

If the full text is freely available online:

```yaml
reference: url:https://example.com/full-text-article
```

#### Option 4: Remove or Revise the Excerpt

If the excerpt can't be verified:

- **Remove it** if it's not essential
- **Shorten it** to text that appears in the abstract
- **Replace it** with a verifiable quote from the abstract

#### Option 5: Accept the Limitation

Document that certain excerpts couldn't be verified:

```yaml
repair:
  skip_references:
    - "PMID:16888623"  # Full text not available, abstract verified manually
```

### Understanding Content Types

The `content_type` field in cached references tells you what content was retrieved:

| Value | What You Have | Validation Reliability |
|-------|---------------|----------------------|
| `full_text_xml` | Full PMC article | High - all sections available |
| `full_text_html` | Full PMC article (HTML) | High - all sections available |
| `abstract_only` | Abstract only | Limited - only abstract searchable |
| `summary` | Database summary | Limited - brief description only |
| `unavailable` | Nothing | None - validation will fail |

Check content type with:
```bash
linkml-reference-validator cache lookup PMID:16888623 --content
```

See [Content Types](../concepts/content-types.md) for full documentation.

## Python API

For programmatic access:

```python
from linkml_reference_validator.models import (
    ReferenceValidationConfig,
    RepairConfig,
)
from linkml_reference_validator.validation.repairer import SupportingTextRepairer

# Configure
val_config = ReferenceValidationConfig(cache_dir="cache")
repair_config = RepairConfig(
    auto_fix_threshold=0.95,
    character_mappings={"CO2": "CO₂"},
)

# Create repairer
repairer = SupportingTextRepairer(val_config, repair_config)

# Repair single item
result = repairer.repair_single(
    supporting_text="CO2 levels were measured",
    reference_id="PMID:12345678",
)

print(f"Repaired: {result.is_repaired}")
print(f"New text: {result.repaired_text}")

# Batch repair
items = [
    ("text1", "PMID:1", "path1"),
    ("text2", "PMID:2", "path2"),
]
report = repairer.repair_batch(items)
print(repairer.format_report(report))
```
