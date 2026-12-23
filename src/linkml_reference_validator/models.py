"""Data models and configuration for linkml-reference-validator."""

import re
import string
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional, Union

from jsonpath_ng import parse as jsonpath_parse
from jsonpath_ng.exceptions import JsonPathParserError
from pydantic import BaseModel, Field, field_validator, model_validator


#: A reference prefix: a letter or underscore, then letters, digits, ``_``,
#: ``.`` or ``-``, not ending in ``.`` or ``-`` (``PMID``, ``FDA_510K``,
#: ``iso.3166``, but not ``e.g.``). Everything that splits
#: a reference id, matches one to a source, or names a source uses this, so a
#: source can't be configured under a prefix its references never split on.
REFERENCE_PREFIX_PATTERN = r"[A-Za-z_](?:[A-Za-z0-9_.-]*[A-Za-z0-9_])?"

#: A prefix that may also be followed by whitespace (``PMID 123``). One with a
#: digit, dot or hyphen needs a colon, so ``Table2 shows`` stays free text.
SPACE_SEPARATED_PREFIX_PATTERN = r"[A-Za-z_]+"


def reference_prefix_problem(prefix: object) -> Optional[str]:
    """Say why ``prefix`` can't name a reference source, or None when it can.

    Examples:
        >>> reference_prefix_problem("FDA_510K") is None
        True
        >>> reference_prefix_problem("iso.3166") is None
        True
        >>> reference_prefix_problem("510K")
        "prefix must start with a letter or underscore, contain only letters, digits, '_', '.' and '-', and not end in '.' or '-'"
    """
    if isinstance(prefix, str) and re.fullmatch(REFERENCE_PREFIX_PATTERN, prefix):
        return None
    return (
        "prefix must start with a letter or underscore, contain only "
        "letters, digits, '_', '.' and '-', and not end in '.' or '-'"
    )


class ValidationSeverity(str, Enum):
    """Severity levels for validation results."""

    ERROR = "ERROR"
    WARNING = "WARNING"
    INFO = "INFO"


class RepairActionType(str, Enum):
    """Types of repair actions.

    Examples:
        >>> RepairActionType.CHARACTER_NORMALIZATION.value
        'CHARACTER_NORMALIZATION'
        >>> RepairActionType.ELLIPSIS_INSERTION.value
        'ELLIPSIS_INSERTION'
    """

    CHARACTER_NORMALIZATION = "CHARACTER_NORMALIZATION"  # Unicode/symbol fixes
    ELLIPSIS_INSERTION = "ELLIPSIS_INSERTION"  # Insert ... between non-contiguous parts
    FUZZY_CORRECTION = "FUZZY_CORRECTION"  # Replace with closest matching text
    REMOVAL = "REMOVAL"  # Flag for removal (fabricated/not found)
    UNVERIFIABLE = "UNVERIFIABLE"  # No abstract, or parts present but misplaced
    # Quotes nothing, or too little to verify; no comparison was possible
    INSUFFICIENT_EXCERPT = "INSUFFICIENT_EXCERPT"


class RepairConfidence(str, Enum):
    """Confidence levels for repair actions.

    Examples:
        >>> RepairConfidence.HIGH.value
        'HIGH'
        >>> RepairConfidence.from_score(0.98) == RepairConfidence.HIGH
        True
        >>> RepairConfidence.from_score(0.88) == RepairConfidence.MEDIUM
        True
        >>> RepairConfidence.from_score(0.65) == RepairConfidence.LOW
        True
        >>> RepairConfidence.from_score(0.30) == RepairConfidence.VERY_LOW
        True
    """

    # The ranges are RepairConfig's default thresholds, which are configurable.
    HIGH = "HIGH"  # 0.95-1.00 - Auto-fix safe
    MEDIUM = "MEDIUM"  # 0.80-0.95 - Suggest fix
    LOW = "LOW"  # 0.50-0.80 - Flag for review
    VERY_LOW = "VERY_LOW"  # 0.00-0.50 - Recommend removal

    @classmethod
    def from_score(
        cls,
        score: float,
        auto_fix: float = 0.95,
        suggest: float = 0.80,
        low: float = 0.50,
    ) -> "RepairConfidence":
        """Determine confidence level from similarity score.

        The cutoffs default to :class:`RepairConfig`'s defaults; the repairer
        passes the configured thresholds (#127).

        Args:
            score: Similarity score between 0.0 and 1.0
            auto_fix: Lowest score that is HIGH, and so auto-fixed
            suggest: Lowest score that is MEDIUM, and so suggested
            low: Lowest score that is LOW rather than VERY_LOW

        Returns:
            Appropriate confidence level

        Examples:
            >>> RepairConfidence.from_score(1.0) == RepairConfidence.HIGH
            True
            >>> RepairConfidence.from_score(0.95) == RepairConfidence.HIGH
            True
            >>> RepairConfidence.from_score(0.90) == RepairConfidence.MEDIUM
            True
            >>> RepairConfidence.from_score(0.70) == RepairConfidence.LOW
            True
            >>> RepairConfidence.from_score(0.40) == RepairConfidence.VERY_LOW
            True
            >>> RepairConfidence.from_score(0.97, auto_fix=1.0).value
            'MEDIUM'
            >>> RepairConfidence.from_score(0.70, auto_fix=0.65, suggest=0.6).value
            'HIGH'
        """
        if score >= auto_fix:
            return cls.HIGH
        elif score >= suggest:
            return cls.MEDIUM
        elif score >= low:
            return cls.LOW
        else:
            return cls.VERY_LOW


@dataclass
class RepairAction:
    """A single repair action to apply.

    Examples:
        >>> action = RepairAction(
        ...     action_type=RepairActionType.CHARACTER_NORMALIZATION,
        ...     original_text="CO2 levels",
        ...     repaired_text="CO₂ levels",
        ...     confidence=RepairConfidence.HIGH,
        ...     similarity_score=0.98,
        ...     description="Replaced ASCII subscript"
        ... )
        >>> action.action_type.value
        'CHARACTER_NORMALIZATION'
        >>> action.can_auto_fix
        True
    """

    action_type: RepairActionType
    original_text: str
    repaired_text: Optional[str] = None
    confidence: RepairConfidence = RepairConfidence.LOW
    similarity_score: float = 0.0
    description: str = ""
    reference_id: Optional[str] = None
    path: Optional[str] = None  # Location in data structure

    @property
    def can_auto_fix(self) -> bool:
        """Whether this action can be automatically applied.

        Examples:
            >>> action = RepairAction(
            ...     action_type=RepairActionType.CHARACTER_NORMALIZATION,
            ...     original_text="test",
            ...     repaired_text="TEST",
            ...     confidence=RepairConfidence.HIGH
            ... )
            >>> action.can_auto_fix
            True
            >>> action2 = RepairAction(
            ...     action_type=RepairActionType.REMOVAL,
            ...     original_text="test",
            ...     confidence=RepairConfidence.VERY_LOW
            ... )
            >>> action2.can_auto_fix
            False
        """
        # Never auto-remove, always require review
        if self.action_type == RepairActionType.REMOVAL:
            return False
        if self.action_type == RepairActionType.UNVERIFIABLE:
            return False
        # An insufficient excerpt has no correct replacement to apply
        if self.action_type == RepairActionType.INSUFFICIENT_EXCERPT:
            return False
        return self.confidence == RepairConfidence.HIGH and self.repaired_text is not None


@dataclass
class RepairResult:
    """Result of attempting to repair a single validation error.

    Examples:
        >>> result = RepairResult(
        ...     reference_id="PMID:12345678",
        ...     original_text="CO2 levels",
        ...     was_valid=False,
        ...     is_repaired=True,
        ...     repaired_text="CO₂ levels",
        ...     actions=[RepairAction(
        ...         action_type=RepairActionType.CHARACTER_NORMALIZATION,
        ...         original_text="CO2",
        ...         repaired_text="CO₂",
        ...         confidence=RepairConfidence.HIGH
        ...     )]
        ... )
        >>> result.is_repaired
        True
    """

    reference_id: str
    original_text: str
    was_valid: bool = False
    is_repaired: bool = False
    repaired_text: Optional[str] = None
    actions: list[RepairAction] = field(default_factory=list)
    message: str = ""
    path: Optional[str] = None


@dataclass
class RepairReport:
    """Summary report of all repair results.

    Examples:
        >>> report = RepairReport()
        >>> report.add_result(RepairResult(
        ...     reference_id="PMID:1",
        ...     original_text="test",
        ...     was_valid=False,
        ...     is_repaired=True,
        ...     repaired_text="TEST"
        ... ))
        >>> report.total_items
        1
        >>> report.repaired_count
        1
    """

    results: list[RepairResult] = field(default_factory=list)

    def add_result(self, result: RepairResult) -> None:
        """Add a repair result to the report."""
        self.results.append(result)

    @property
    def total_items(self) -> int:
        """Total number of items processed."""
        return len(self.results)

    @property
    def already_valid_count(self) -> int:
        """Number of items that were already valid."""
        return sum(1 for r in self.results if r.was_valid)

    @property
    def repaired_count(self) -> int:
        """Number of items that were repaired."""
        return sum(1 for r in self.results if r.is_repaired)

    @property
    def auto_fixed_count(self) -> int:
        """Number of items with high-confidence auto-fixes."""
        count = 0
        for r in self.results:
            if r.is_repaired and any(a.can_auto_fix for a in r.actions):
                count += 1
        return count

    @property
    def suggested_count(self) -> int:
        """Number of items with medium-confidence suggestions."""
        count = 0
        for r in self.results:
            if not r.was_valid:
                has_medium = any(
                    a.confidence == RepairConfidence.MEDIUM for a in r.actions
                )
                if has_medium:
                    count += 1
        return count

    def _count_results_with(self, action_type: RepairActionType) -> int:
        """Count results carrying at least one action of the given type.

        Args:
            action_type: The action type to look for

        Returns:
            Number of results with such an action

        Examples:
            >>> report = RepairReport()
            >>> report._count_results_with(RepairActionType.REMOVAL)
            0
        """
        return sum(
            1
            for r in self.results
            if any(a.action_type == action_type for a in r.actions)
        )

    @property
    def removal_count(self) -> int:
        """Number of items flagged for removal."""
        return self._count_results_with(RepairActionType.REMOVAL)

    @property
    def unverifiable_count(self) -> int:
        """Number of items that cannot be verified (no abstract, or misplaced parts)."""
        return self._count_results_with(RepairActionType.UNVERIFIABLE)

    @property
    def insufficient_excerpt_count(self) -> int:
        """Number of items whose excerpt quotes nothing, or too little to verify.

        Counted separately from removals: no comparison against the reference
        was made, so these are not a verdict about how well a quote matched.
        """
        return self._count_results_with(RepairActionType.INSUFFICIENT_EXCERPT)


class RepairConfig(BaseModel):
    """Configuration for repair operations.

    Examples:
        >>> config = RepairConfig()
        >>> config.auto_fix_threshold
        0.95
        >>> config.suggest_threshold
        0.8
        >>> config = RepairConfig(auto_fix_threshold=0.98)
        >>> config.auto_fix_threshold
        0.98
    """

    auto_fix_threshold: float = Field(
        default=0.95,
        ge=0.0,
        le=1.0,
        description="Minimum similarity score for an automatic fuzzy fix",
    )
    suggest_threshold: float = Field(
        default=0.80,
        ge=0.0,
        le=1.0,
        description="Minimum similarity score for a suggested fuzzy fix",
    )
    removal_threshold: float = Field(
        default=0.50,
        ge=0.0,
        le=1.0,
        description="Below this similarity score, recommend removal",
    )
    dry_run: bool = Field(
        default=True,
        description="If True, only show what would be changed without modifying files",
    )
    create_backup: bool = Field(
        default=True,
        description="Create backup of original file before modifying",
    )
    character_mappings: dict[str, str] = Field(
        default_factory=lambda: {
            "+/-": "±",
            "+-": "±",
            "CO2": "CO₂",
            "H2O2": "H₂O₂",
            "H2O": "H₂O",
            "O2": "O₂",
            "N2": "N₂",
        },
        description="Character substitution mappings for normalization",
    )

    @model_validator(mode="after")
    def _thresholds_in_order(self) -> "RepairConfig":
        """Require removal <= suggest <= auto-fix, or the tiers overlap.

        First, a threshold left unset is lowered to one set below its
        default. A config that sets only ``auto_fix_threshold: 0.75`` means
        "auto-fix from 0.75", not an error against the 0.80 suggest default;
        it loaded before the thresholds were checked for order, and still
        does. This runs after field validation, on values already coerced to
        floats. Only unset thresholds move: ones set out of order are rejected.

        Examples:
            >>> RepairConfig(auto_fix_threshold=0.9, suggest_threshold=0.7).suggest_threshold
            0.7
            >>> config = RepairConfig(auto_fix_threshold=0.75)
            >>> (config.suggest_threshold, config.removal_threshold)
            (0.75, 0.5)
            >>> RepairConfig(auto_fix_threshold=0.8, suggest_threshold=0.9)
            Traceback (most recent call last):
            ...
            pydantic_core._pydantic_core.ValidationError: 1 validation error for RepairConfig
              Value error, suggest_threshold (0.9) must not exceed auto_fix_threshold (0.8) ...
        """
        unset = {"suggest_threshold", "removal_threshold"} - self.model_fields_set
        if "suggest_threshold" in unset:
            self.suggest_threshold = min(self.suggest_threshold, self.auto_fix_threshold)
        if "removal_threshold" in unset:
            self.removal_threshold = min(self.removal_threshold, self.suggest_threshold)
        if self.suggest_threshold > self.auto_fix_threshold:
            raise ValueError(
                f"suggest_threshold ({self.suggest_threshold}) must not exceed "
                f"auto_fix_threshold ({self.auto_fix_threshold})"
            )
        if self.removal_threshold > self.suggest_threshold:
            raise ValueError(
                f"removal_threshold ({self.removal_threshold}) must not exceed "
                f"suggest_threshold ({self.suggest_threshold})"
            )
        return self

    @field_validator("character_mappings")
    @classmethod
    def _no_empty_mapping_keys(cls, mappings: dict[str, str]) -> dict[str, str]:
        """Reject an empty key, which would match between every character.

        Examples:
            >>> RepairConfig(character_mappings={"CO2": "CO₂"}).character_mappings
            {'CO2': 'CO₂'}
            >>> RepairConfig(character_mappings={"": "x"})
            Traceback (most recent call last):
            ...
            pydantic_core._pydantic_core.ValidationError: 1 validation error for RepairConfig
            ...
        """
        if "" in mappings:
            raise ValueError("character_mappings keys must not be empty")
        return mappings
    skip_references: list[str] = Field(
        default_factory=list,
        description="Reference IDs to skip during repair (known issues)",
    )
    trusted_low_similarity: list[str] = Field(
        default_factory=list,
        description="Reference IDs that are trusted despite low similarity scores",
    )


class SignedExcerptsSyncConfig(BaseModel):
    """Settings for ``excerpts sync``, which copies signed excerpt bundles from a
    private full-text store (e.g. claimstore) into a public repo's
    ``signed_excerpts_dir``.

    With no ``target_repo`` and no ``referenced_in`` every bundle is copied.
    Otherwise a bundle is copied if it is tagged for ``target_repo`` OR its
    ``reference_id`` is cited in a file matching ``referenced_in``.

    Examples:
        >>> SignedExcerptsSyncConfig().prune
        False
        >>> c = SignedExcerptsSyncConfig(target_repo="dismech", referenced_in=["kb/disorders/*.yaml"])
        >>> c.target_repo, c.referenced_in
        ('dismech', ['kb/disorders/*.yaml'])
    """

    source_dir: Optional[Path] = Field(
        default=None,
        description=(
            "Directory of signed excerpt bundles in a local checkout of the private "
            "store (e.g. ../claimstore/signed_excerpts). Usually supplied per user "
            "with --source or LRV_SIGNED_EXCERPTS_SOURCE instead."
        ),
    )
    target_repo: Optional[str] = Field(
        default=None,
        description=(
            "Select bundles with an excerpt whose target_repo entry is this name or "
            "starts with '<name>:' (e.g. 'dismech' matches 'dismech:kb/disorders/X.yaml')."
        ),
    )
    referenced_in: list[str] = Field(
        default_factory=list,
        description=(
            "Glob patterns (relative to the working directory) of data files; select "
            "bundles whose reference_id is cited in any of them."
        ),
    )
    prune: bool = Field(
        default=False,
        description="Remove bundles from the destination that are no longer selected.",
    )


class ReferenceValidationConfig(BaseModel):
    r"""Configuration for reference validation.

    Examples:
        >>> config = ReferenceValidationConfig()
        >>> config.cache_dir
        PosixPath('references_cache')
        >>> config.rate_limit_delay
        0.5
        >>> config = ReferenceValidationConfig(
        ...     supporting_text_regex=r'ex:supporting_text="([^"]*)\[(\S+:\S+)\]"',
        ...     text_group=1,
        ...     ref_group=2
        ... )
        >>> config.supporting_text_regex
        'ex:supporting_text="([^"]*)\\[(\\S+:\\S+)\\]"'
        >>> config = ReferenceValidationConfig(
        ...     reference_prefix_map={"geo": "GEO", "NCBIGeo": "GEO"}
        ... )
        >>> config.reference_prefix_map["geo"]
        'GEO'
        >>> config = ReferenceValidationConfig(
        ...     skip_prefixes=["SRA", "MGNIFY"],
        ...     unknown_prefix_severity=ValidationSeverity.WARNING
        ... )
        >>> config.skip_prefixes
        ['SRA', 'MGNIFY']
        >>> config.unknown_prefix_severity
        <ValidationSeverity.WARNING: 'WARNING'>
        >>> config = ReferenceValidationConfig(
        ...     literal_bracket_patterns=[r"\d", r"^[A-Z]$"]
        ... )
        >>> config.literal_bracket_patterns
        ['\\d', '^[A-Z]$']
        >>> ReferenceValidationConfig().min_excerpt_length
        0
        >>> ReferenceValidationConfig(min_excerpt_length=20).min_excerpt_length
        20
        >>> ReferenceValidationConfig().max_excerpt_length
        0
        >>> ReferenceValidationConfig(max_excerpt_length=400).max_excerpt_length
        400
        >>> ReferenceValidationConfig().ordered_excerpt_parts
        True
        >>> ReferenceValidationConfig().max_excerpt_gap
        0
    """

    cache_dir: Path = Field(
        default=Path("references_cache"),
        description="Directory for caching downloaded references",
    )
    signed_excerpts_dir: Optional[Path] = Field(
        default=None,
        description=(
            "Optional directory of pre-verified ('signed') excerpts synced from a "
            "private full-text store (e.g. claimstore). An excerpt is trusted if "
            "it EITHER substring-matches the reference cache OR exact-matches an "
            "excerpt recorded for that reference in signed_excerpts_dir."
        ),
    )
    signed_excerpts_require_verification: bool = Field(
        default=False,
        description=(
            "Accept a signed excerpt only if it carries a verification record "
            "with a source_sha256, as written by `excerpts sign`. Off by default "
            "so bundles written before that command keep working. The record is "
            "an attestation, not a cryptographic signature: it distinguishes "
            "signed entries from hand-typed ones, but whoever can edit a bundle "
            "can edit the record too."
        ),
    )
    signed_excerpts_sync: SignedExcerptsSyncConfig = Field(
        default_factory=SignedExcerptsSyncConfig,
        description=(
            "How `excerpts sync` selects bundles from the private store to copy "
            "into signed_excerpts_dir."
        ),
    )
    private_cache_dir: Path = Field(
        default_factory=lambda: Path.home()
        / ".cache"
        / "linkml-reference-validator"
        / "private",
        description=(
            "Separate private research cache for user-library full text. It is "
            "never read by ordinary validation and defaults "
            "outside the current project so closed manuscripts are not added "
            "to a checked-in public reference cache."
        ),
    )
    reference_base_dir: Optional[Path] = Field(
        default=None,
        description="Base directory for resolving relative file: references. If None, uses CWD.",
    )
    local_full_text: dict[str, Path] = Field(
        default_factory=dict,
        description=(
            "Map reference IDs to local full-text files the curator may read but "
            "not redistribute, e.g. {'DOI:10.1016/j.x.2025.11.017': "
            "'papers/x.md'}. While the file exists, quotes citing that ID are "
            "matched against it instead of any fetched text. Its text is never "
            "written to a cache; metadata is fetched and cached as usual. Relative "
            "paths resolve like file: references, against reference_base_dir or "
            "the working directory. An absent file is ignored, so CI without the "
            "file validates as before (use signed_excerpts_dir there)."
        ),
    )
    local_full_text_dir: Optional[Path] = Field(
        default=None,
        description=(
            "Directory of local full-text files named by cache filename stem, "
            "e.g. DOI_10.1016_j.x.2025.11.017.md (or .txt). Consulted after "
            "local_full_text; same rules otherwise, including resolving a "
            "relative directory against reference_base_dir."
        ),
    )
    cache_local_files: bool = Field(
        default=False,
        description=(
            "Write the text of file: references to cache_dir. Off by default: "
            "validation always reads a local file directly and never reads these "
            "entries back, and the file is often a paper the project may not "
            "redistribute, while cache_dir is usually committed (#173). Turn it "
            "on only for your own notes, if the cache commands or export should "
            "include them."
        ),
    )
    rate_limit_delay: float = Field(
        default=0.5,
        ge=0.0,
        description="Delay in seconds between API requests",
    )
    email: str = Field(
        default="linkml-reference-validator@example.com",
        description="Email for NCBI Entrez API (required by NCBI)",
    )
    supporting_text_regex: Optional[str] = Field(
        default=None,
        description="Regular expression for extracting supporting text and reference IDs from text files",
    )
    text_group: int = Field(
        default=1,
        ge=1,
        description="Regex capture group number containing the supporting text",
    )
    ref_group: int = Field(
        default=2,
        ge=1,
        description="Regex capture group number containing the reference ID",
    )
    literal_bracket_patterns: list[str] = Field(
        default_factory=list,
        description=(
            "Regular expressions matched against the content inside square brackets. "
            "If any pattern matches, the bracketed text is treated as literal source "
            "text and preserved during supporting text validation. "
            "If no patterns are configured, all bracketed text is stripped."
        ),
    )
    min_excerpt_length: int = Field(
        default=0,
        ge=0,
        description=(
            "Minimum number of non-whitespace characters of quoted text required "
            "in an excerpt. A short excerpt matches almost any reference by "
            "chance, so it is weak evidence even when the match succeeds. "
            "Editorial brackets and '...' separators do not count towards the "
            "length. Whitespace is ignored so that PDF-to-text extraction "
            "artifacts do not change the count. Set to 0 to disable the check; "
            "empty and whitespace-only excerpts are always rejected regardless."
        ),
    )
    max_excerpt_length: int = Field(
        default=0,
        ge=0,
        description=(
            "Maximum number of non-whitespace characters of quoted text allowed "
            "in a single excerpt (across all '...' parts) for fair-use compliance. "
            "Set to 0 to disable the check."
        ),
    )
    max_excerpt_part_length: int = Field(
        default=0,
        ge=0,
        description=(
            "Maximum number of non-whitespace characters of quoted text allowed "
            "in any single contiguous part between '...' separators. Encourages "
            "concise, ellipsis-interspersed quotations under fair use. "
            "Set to 0 to disable the check."
        ),
    )
    ordered_excerpt_parts: bool = Field(
        default=True,
        description=(
            "Require the parts of a quote joined with '...' to occur in the "
            "reference in the order written, without overlapping. Set to false "
            "to accept them in any order, which lets a quote join unrelated or "
            "reversed statements. Labels of a figure are never ordered."
        ),
    )
    max_excerpt_gap: int = Field(
        default=0,
        ge=0,
        description=(
            "Maximum number of non-whitespace characters, after normalization, "
            "that '...' may leave out between two neighbouring parts of a quote. "
            "Requires ordered_excerpt_parts. Does not apply between labels of a "
            "figure. Set to 0 to disable the check."
        ),
    )
    max_total_chars_per_reference: int = Field(
        default=0,
        ge=0,
        description=(
            "Maximum cumulative non-whitespace characters quoted across all distinct "
            "excerpts citing the same reference within a validation run. "
            "Set to 0 to disable the check."
        ),
    )
    max_reference_fraction: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description=(
            "Maximum fraction (0.0 to 1.0) of a reference's total non-whitespace "
            "character length that may be cumulatively quoted across all distinct "
            "excerpts citing that reference. Protects short works under fair use. "
            "Set to 0.0 to disable the check."
        ),
    )
    reference_prefix_map: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Optional mapping of alternate prefixes to canonical prefixes, "
            "e.g. {'geo': 'GEO', 'NCBIGeo': 'GEO'}"
        ),
    )
    source_extra_fields: dict[str, dict[str, str]] = Field(
        default_factory=dict,
        description=(
            "Per-source extra fields to capture. "
            "Keys are source prefixes (e.g. 'clinicaltrials', 'PMID', or the prefix of a "
            "configured JSON API source). "
            "Values map field_name -> JSONPath expression into the raw API response. "
            "Prefer JSONPath expressions that point to a single value (string/number). "
            "If the path selects a list, its elements are converted to strings and joined with spaces. "
            "If it selects an object or other type, its string representation is used. "
            "Within each source, field names must be unique (they become section headings in cached content). "
            "The same field name may be used for different sources. "
            "Captured fields are stored in ReferenceContent.metadata and persisted to cache."
        )
    )
    skip_prefixes: list[str] = Field(
        default_factory=list,
        description=(
            "List of reference prefixes to skip during validation. "
            "References with these prefixes will return is_valid=True with INFO severity. "
            "Useful for unsupported or unfetchable reference types. "
            "Case-insensitive. e.g. ['SRA', 'MGNIFY', 'BIOPROJECT']"
        ),
    )
    unknown_prefix_severity: ValidationSeverity = Field(
        default=ValidationSeverity.ERROR,
        description=(
            "Severity level for references that cannot be fetched "
            "(e.g., unsupported prefix or network error). "
            "Options: ERROR (default), WARNING, INFO. "
            "Does not apply to prefixes in skip_prefixes list."
        ),
    )
    download_supplementary_files: bool = Field(
        default=False,
        description=(
            "If True, download supplementary files from repositories like Zenodo. "
            "By default, only metadata is captured without downloading."
        ),
    )
    max_supplementary_file_size: int = Field(
        default=50 * 1024 * 1024,  # 50MB
        ge=0,
        description=(
            "Maximum size in bytes for downloading individual supplementary files. "
            "Files larger than this limit will have metadata captured but not downloaded. "
            "Default is 50MB (50 * 1024 * 1024 bytes)."
        ),
    )
    fetch_full_text: bool = Field(
        default=True,
        description=(
            "If True, attempt to obtain full text via the full_text_providers chain "
            "when a metadata source does not already return full text."
        ),
    )
    serve_stale_html_full_text: bool = Field(
        default=False,
        description=(
            "If True, serve a stale full_text_html cache entry as evidence instead "
            "of withholding it. Off by default: a pre-stamp HTML entry may be a "
            "publisher landing page rather than the article, and the default "
            "assumes a re-fetch can repair it. Set this only for a cache you "
            "control and review -- for a PMC-only article the repair route is "
            "unreachable (PMC answers a Python HTTP client with a bot-check "
            "interstitial on an HTTP 200), so the guard withholds text that "
            "cannot be recovered. Affects serving only, never overwriting, and "
            "the entry is left un-stamped so a later run still retries."
        ),
    )
    trust_cached_entries: bool = Field(
        default=False,
        description=(
            "If True, use a cache entry as it is on disk and never re-fetch it "
            "because an extractor stamp is missing or old. Off by default, so "
            "caches still migrate. Set it for a committed, reviewed cache, where "
            "a re-fetch is not an improvement but a risk: it can shorten a body, "
            "cache a bot-check page, or replace text a curator quoted. Imperfect "
            "cached text is a content problem to fix deliberately, not on every "
            "validation run."
        ),
    )
    check_full_text_identity: bool = Field(
        default=True,
        description=(
            "If True, a full-text file downloaded from a link must name the cited "
            "work near its start (its DOI, or most of its title close together), "
            "or it is declined as identity_mismatch. An index such as OpenAlex "
            "sometimes points a work at another document. Turn this off only to "
            "accept a real paper the check declined, for example a scan with poor "
            "text, then re-fetch it with `cache reference --force`."
        ),
    )
    full_text_providers: list[str] = Field(
        default_factory=lambda: [
            "pmc", "bookshelf", "epmc_preprint", "unpaywall", "openalex"
        ],
        description=(
            "Ordered list of full-text provider names to try until one yields usable "
            "full text. Names map to built-in providers (pmc, bookshelf, epmc_preprint, "
            "unpaywall, openalex, and the opt-in bioc and epmc) or custom providers "
            "loaded from YAML. The epmc_preprint provider fetches preprint body text "
            "via the Europe PMC fulltextRepo PDF route. The bookshelf provider reads "
            "NCBI Bookshelf chapters (GeneReviews) from bookshelf_archive_dir. The "
            "bioc provider reads PMC Open Access articles as BioC passages, and epmc "
            "reads the same articles' JATS from Europe PMC instead of NCBI."
        ),
    )
    bookshelf_archive_dir: Optional[Path] = Field(
        default=None,
        description=(
            "Directory of unpacked NCBI Bookshelf (litarch) books, one "
            "'<book>_<NBK>' folder per book, filled by "
            "'linkml-reference-validator cache bookshelf-download'. Without it, "
            "a PMID for a Bookshelf chapter such as a GeneReviews entry keeps "
            "only its abstract."
        ),
    )
    pdf_backend: str = Field(
        default="pypdf",
        description="Name of the PDF text-extraction backend to use (e.g. 'pypdf').",
    )
    download_pdfs: bool = Field(
        default=True,
        description="If True, persist downloaded PDFs to the files cache directory.",
    )
    full_text_providers_file: Optional[Path] = Field(
        default=None,
        description="Optional path to a YAML file defining custom full-text providers.",
    )
    zotero_base_url: str = Field(
        default="http://localhost:23119/api/users/0",
        description=(
            "Base URL for the read-only Zotero local API library. "
            "Zotero must be running with local API access enabled."
        ),
    )
    zotero_dir: Optional[Path] = Field(
        default=None,
        description=(
            "Optional local Zotero data directory (e.g. ~/Zotero) containing "
            "zotero.sqlite and storage/. When set, the zotero provider reads "
            "a safe copy of zotero.sqlite and storage/<KEY> directly instead "
            "of querying zotero_base_url over HTTP."
        ),
    )

    @model_validator(mode="after")
    def _gap_needs_order(self) -> "ReferenceValidationConfig":
        """Reject a gap limit that would never run because order is not checked.

        Examples:
            >>> ReferenceValidationConfig(max_excerpt_gap=200).max_excerpt_gap
            200
            >>> ReferenceValidationConfig(max_excerpt_gap=200, ordered_excerpt_parts=False)
            Traceback (most recent call last):
            ...
            pydantic_core._pydantic_core.ValidationError: 1 validation error for ReferenceValidationConfig
              Value error, max_excerpt_gap requires ordered_excerpt_parts ...
        """
        if self.max_excerpt_gap > 0 and not self.ordered_excerpt_parts:
            raise ValueError("max_excerpt_gap requires ordered_excerpt_parts")
        return self

    def get_cache_dir(self) -> Path:
        """Create and return the cache directory.

        Examples:
            >>> config = ReferenceValidationConfig()
            >>> cache_dir = config.get_cache_dir()
            >>> cache_dir.exists()
            True
        """
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        return self.cache_dir

    def get_files_cache_dir(self) -> Path:
        """Create and return the binary-files cache directory (for downloaded PDFs).

        Examples:
            >>> import tempfile
            >>> from pathlib import Path
            >>> config = ReferenceValidationConfig(cache_dir=Path(tempfile.mkdtemp()))
            >>> d = config.get_files_cache_dir()
            >>> d.name
            'files'
            >>> d.exists()
            True
        """
        files_dir = self.cache_dir / "files"
        files_dir.mkdir(parents=True, exist_ok=True)
        return files_dir

    def get_private_cache_dir(self) -> Path:
        """Create and return the owner-only private research-cache directory."""
        private_dir = self.private_cache_dir.expanduser()
        private_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        mode = private_dir.stat().st_mode & 0o777
        if mode & 0o077:
            private_dir.chmod(mode & 0o700)
        return private_dir

    def get_private_files_cache_dir(self) -> Path:
        """Create and return the owner-only private binary-files directory."""
        files_dir = self.get_private_cache_dir() / "files"
        files_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        mode = files_dir.stat().st_mode & 0o777
        if mode & 0o077:
            files_dir.chmod(mode & 0o700)
        return files_dir


#: What a JSON API source's ``fields`` entry may hold: one JSONPath, or, for
#: ``content`` only, a list of them or a mapping of labels to them. Every
#: other field (``title``, ``authors``, ``year`` ...) is always a string;
#: :func:`json_api_field_problem` enforces this, though the type cannot say so.
JSONAPIFieldSpec = Union[str, list[str], dict[str, str]]


def json_api_field_problem(field_name: str, spec: object) -> Optional[str]:
    """Say what is wrong with one ``fields`` entry, or None when it is valid.

    Every field takes one JSONPath string. ``content`` may also take a
    non-empty list of them, or a non-empty mapping of labels to them. Each
    path must parse, so a typo is reported when the source is configured
    rather than as a missing line at fetch time.

    Examples:
        >>> json_api_field_problem("title", "$.name") is None
        True
        >>> json_api_field_problem("content", ["$.a", "$.b"]) is None
        True
        >>> json_api_field_problem("content", {"Device class": "$.a"}) is None
        True
        >>> json_api_field_problem("title", ["$.a"])
        'must be a JSONPath string (only content takes a list or mapping)'
        >>> json_api_field_problem("content", {"Label": ["$.a"]})
        'must map each label to a JSONPath string'
        >>> json_api_field_problem("content", [])
        'must not be empty'
        >>> json_api_field_problem("content", {"Device class": "$.results[[0"})
        "has an invalid JSONPath '$.results[[0'"
    """
    paths: list[str]
    if isinstance(spec, str):
        paths = [spec]
    elif field_name != "content":
        return "must be a JSONPath string (only content takes a list or mapping)"
    elif isinstance(spec, list):
        if not spec:
            return "must not be empty"
        if not all(isinstance(path, str) for path in spec):
            return "must list JSONPath strings only"
        paths = spec
    elif isinstance(spec, dict):
        if not spec:
            return "must not be empty"
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in spec.items()):
            return "must map each label to a JSONPath string"
        paths = list(spec.values())
    else:
        return "must be a JSONPath string, a list of them, or a mapping of labels to them"
    for path in paths:
        try:  # parsing is the only way to know a path is valid
            jsonpath_parse(path)
        except JsonPathParserError:
            return f"has an invalid JSONPath {path!r}"
    return None


#: The ``content_type`` values a JSON API source may set. ``abstract_only`` lets
#: the full-text chain look further and notes "only abstract available" on a
#: failed quote; ``full_text`` says the record itself is the whole text.
JSON_API_CONTENT_TYPES = ("abstract_only", "full_text")


@dataclass
class JSONAPISourceConfig:
    """Configuration for a JSON API reference source.

    Allows defining custom reference sources via configuration rather than Python code.
    Sources are defined by a URL template and JSONPath expressions for field extraction.

    Environment variables can be interpolated in headers using ${VAR_NAME} syntax.

    Examples:
        >>> config = JSONAPISourceConfig(
        ...     prefix="MGNIFY",
        ...     url_template="https://www.ebi.ac.uk/metagenomics/api/v1/studies/{id}",
        ...     fields={
        ...         "title": "$.data.attributes.study-name",
        ...         "content": "$.data.attributes.study-abstract",
        ...     },
        ... )
        >>> config.prefix
        'MGNIFY'
        >>> config.url_template
        'https://www.ebi.ac.uk/metagenomics/api/v1/studies/{id}'
        >>> config.fields["title"]
        '$.data.attributes.study-name'

        >>> # With authentication via environment variable
        >>> config_with_auth = JSONAPISourceConfig(
        ...     prefix="PRIVATE_API",
        ...     url_template="https://api.example.com/records/{id}",
        ...     fields={"title": "$.title", "content": "$.description"},
        ...     headers={"Authorization": "Bearer ${API_KEY}"},
        ... )
        >>> config_with_auth.headers["Authorization"]
        'Bearer ${API_KEY}'

        >>> # Several fields in the quotable text, as "Label: value" lines
        >>> record = JSONAPISourceConfig(
        ...     prefix="FDA_PRODUCT_CODE",
        ...     url_template="https://api.fda.gov/device/classification.json?search=product_code:{id}",
        ...     fields={
        ...         "title": "$.results[0].device_name",
        ...         "content": {
        ...             "Device class": "$.results[0].device_class",
        ...             "Regulation number": "$.results[0].regulation_number",
        ...         },
        ...     },
        ... )
        >>> list(record.fields["content"])
        ['Device class', 'Regulation number']
    """

    prefix: str
    url_template: str  # URL with {id} placeholder, e.g. "https://api.example.com/v1/{id}"
    # Field name -> JSONPath expression. ``content`` alone may also be a list of
    # expressions, or a mapping of labels to expressions (see JSONAPISource).
    fields: dict[str, JSONAPIFieldSpec]
    id_patterns: list[str] = field(default_factory=list)  # Regex patterns for bare ID matching
    headers: dict[str, str] = field(default_factory=dict)  # HTTP headers (supports ${VAR} interpolation)
    store_raw_response: bool = False  # Store full response in metadata['raw_response']
    # One of JSON_API_CONTENT_TYPES. None: "full_text" when content is a list or
    # mapping of fields (a record, not an abstract), else "abstract_only".
    content_type: Optional[str] = None

    def __post_init__(self) -> None:
        """Apply the checks the YAML loader applies, so a config built in code meets them too.

        Raises:
            ValueError: ``prefix`` is not a usable reference prefix, a
                ``fields`` entry is malformed, or ``content_type`` is not one
                of :data:`JSON_API_CONTENT_TYPES`.

        Examples:
            >>> JSONAPISourceConfig(prefix="X", url_template="https://x/{id}",
            ...                     fields={"title": ["$.a"]})
            Traceback (most recent call last):
            ...
            ValueError: JSON API source 'X': field 'title' must be a JSONPath string (only content takes a list or mapping)
        """
        prefix_problem = reference_prefix_problem(self.prefix)
        if prefix_problem:
            raise ValueError(f"JSON API source {self.prefix!r}: {prefix_problem}")
        for field_name, spec in self.fields.items():
            problem = json_api_field_problem(field_name, spec)
            if problem:
                raise ValueError(f"JSON API source {self.prefix!r}: field {field_name!r} {problem}")
        if self.content_type is not None and self.content_type not in JSON_API_CONTENT_TYPES:
            raise ValueError(
                f"JSON API source {self.prefix!r}: content_type {self.content_type!r} is not "
                f"one of {', '.join(JSON_API_CONTENT_TYPES)}"
            )


#: The ``format`` values of a page source: the response is read as ``url:``
#: reads it, and this is what an unlabelled response is taken to be.
PAGE_SOURCE_FORMATS = ("html", "xml")


def template_problem(
    template: str, allowed: tuple[str, ...] = ("id",), *, require_id: bool = False
) -> Optional[str]:
    """Say what is wrong with a ``str.format`` template, or None when it only uses ``allowed``.

    With ``require_id``, the template must also use ``{id}``: a URL template
    without it would fetch the same page for every identifier.

    Examples:
        >>> template_problem("https://x/{id}") is None
        True
        >>> template_problem("https://x/fixed", require_id=True)
        'does not use {id}, so every id would fetch the same page'
        >>> template_problem("21 CFR") is None
        True
        >>> template_problem("https://x?part={part}&section={id}")
        'uses {part}; only {id} is filled in'
        >>> template_problem("https://x/{id")
        "is not a valid template (expected '}' before end of string)"
    """
    try:  # parsing is the only way to know a template is well formed
        names = [name for _, name, _, _ in string.Formatter().parse(template) if name is not None]
    except ValueError as e:
        return f"is not a valid template ({e})"
    for name in names:
        if name not in allowed:
            return f"uses {{{name}}}; only {', '.join('{' + a + '}' for a in allowed)} is filled in"
    if require_id and "id" not in names:
        return "does not use {id}, so every id would fetch the same page"
    return None


def _page_url_problem(url_template: str) -> Optional[str]:
    """Why a page ``url_template`` can't be used, or None: it must be an http(s)
    address whose host is fixed, so an id can't point the source elsewhere.

    Examples:
        >>> _page_url_problem("https://www.ecfr.gov/x?section={id}") is None
        True
        >>> _page_url_problem("{id}")
        'must start with http:// or https://'
        >>> _page_url_problem("https://{id}.example.org/")
        'puts a placeholder in the host; only the path and query may vary'
        >>> _page_url_problem("https://x/page#{id}")
        'puts a placeholder in the fragment, which is never sent; only the path and query may vary'
    """
    scheme, separator, rest = url_template.partition("://")
    if not separator or scheme.lower() not in ("http", "https"):
        return "must start with http:// or https://"
    host = re.split(r"[/?#]", rest, maxsplit=1)[0]
    if "{" in host or not host:
        return "puts a placeholder in the host; only the path and query may vary"
    if "{" in rest.partition("#")[2]:
        return "puts a placeholder in the fragment, which is never sent; only the path and query may vary"
    return None


@dataclass
class PageSourceConfig:
    """Configuration for a reference source that fetches an HTML or XML page.

    The page is read as a ``url:`` page is: HTML and XML flattened to text, a
    PDF read for its text. The reference is cited by a short identifier, which
    fills ``{id}`` in ``url_template``. ``title`` is an optional template for
    the cached title, for pages with no ``<title>`` of their own.

    Examples:
        >>> config = PageSourceConfig(
        ...     prefix="CFR",
        ...     url_template="https://www.ecfr.gov/api/renderer/v1/content/enhanced/current/title-21?section={id}",
        ...     format="html",
        ...     title="21 CFR {id}",
        ... )
        >>> config.title.format(id="872.3275")
        '21 CFR 872.3275'
        >>> PageSourceConfig(prefix="X", url_template="https://x/{part}", format="html")
        Traceback (most recent call last):
        ...
        ValueError: page source 'X': url_template uses {part}; only {id} is filled in
    """

    prefix: str
    url_template: str
    format: str  # one of PAGE_SOURCE_FORMATS
    title: Optional[str] = None  # template with {id}, e.g. "21 CFR {id}"
    id_patterns: list[str] = field(default_factory=list)  # Regex patterns for bare ID matching

    def __post_init__(self) -> None:
        """Check the prefix, the format and both templates.

        Raises:
            ValueError: ``prefix`` is not a usable reference prefix, ``format``
                is not one of :data:`PAGE_SOURCE_FORMATS`, or a template is
                malformed or uses a placeholder other than ``{id}``.
        """
        prefix_problem = reference_prefix_problem(self.prefix)
        if prefix_problem:
            raise ValueError(f"page source {self.prefix!r}: {prefix_problem}")
        if isinstance(self.format, str):
            self.format = self.format.lower()
        if self.format not in PAGE_SOURCE_FORMATS:
            raise ValueError(
                f"page source {self.prefix!r}: format {self.format!r} is not one of "
                f"json, {', '.join(PAGE_SOURCE_FORMATS)}"
            )
        for key in ("url_template", "title"):
            value = getattr(self, key)
            if value is None and key == "title":
                continue
            if not isinstance(value, str):
                raise ValueError(f"page source {self.prefix!r}: {key} must be a string")
            problem = template_problem(value, require_id=key == "url_template")
            if problem is None and key == "url_template":
                problem = _page_url_problem(value)
            if problem:
                raise ValueError(f"page source {self.prefix!r}: {key} {problem}")


#: A configured source of either kind, as the loader returns them.
SourceConfig = Union[JSONAPISourceConfig, PageSourceConfig]


@dataclass
class FullTextProviderConfig:
    """Configuration for a declarative custom full-text provider.

    Mirrors JSONAPISourceConfig but resolves a downloadable full-text location
    (or inline text) rather than metadata.

    Examples:
        >>> cfg = FullTextProviderConfig(
        ...     name="myrepo",
        ...     url_template="https://api.example.org/ft/{doi}",
        ...     location_field="$.pdf_url",
        ...     format_hint="pdf",
        ... )
        >>> cfg.name
        'myrepo'
    """

    name: str
    url_template: str               # supports {doi} / {pmid} / {pmcid} placeholders
    location_field: Optional[str] = None  # JSONPath to a downloadable URL
    text_field: Optional[str] = None      # JSONPath to inline text (alternative to a URL)
    format_hint: Optional[str] = None
    headers: dict[str, str] = field(default_factory=dict)  # ${VAR} interpolation


@dataclass
class SupplementaryFile:
    """Metadata for a supplementary file associated with a reference.

    Captures file information from repository APIs (Zenodo, Figshare, etc.)
    without necessarily downloading the file.

    Examples:
        >>> sf = SupplementaryFile(
        ...     filename="Table_S1.xlsx",
        ...     download_url="https://zenodo.org/api/records/123/files/Table_S1.xlsx/content",
        ...     content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ...     size_bytes=12345,
        ...     checksum="md5:88c66d378d886fea4969949c5877802f"
        ... )
        >>> sf.filename
        'Table_S1.xlsx'
        >>> sf.size_bytes
        12345
    """

    filename: str
    download_url: Optional[str] = None
    content_type: Optional[str] = None  # MIME type: "application/pdf", "text/csv"
    size_bytes: Optional[int] = None
    checksum: Optional[str] = None  # e.g., "md5:88c66d378d886fea4969949c5877802f"
    description: Optional[str] = None
    local_path: Optional[str] = None  # Relative path if downloaded


@dataclass
class ReferenceIdentifiers:
    """Cross-walked identifiers for a single reference.

    Used by full-text providers, several of which are keyed on DOI regardless of
    the original reference prefix.

    Examples:
        >>> ids = ReferenceIdentifiers(doi="10.1038/x", pmid="123")
        >>> ids.doi
        '10.1038/x'
        >>> ids.pmcid is None
        True
        >>> ReferenceIdentifiers(pprid="PPR123456").pprid
        'PPR123456'
    """

    doi: Optional[str] = None
    pmid: Optional[str] = None
    pmcid: Optional[str] = None
    url: Optional[str] = None
    pprid: Optional[str] = None  # Europe PMC preprint id (SRC:PPR), e.g. "PPR123456"
    # Carried from the metadata source so a preprint-specific provider can skip a
    # record already known to be peer-reviewed (False) without a wasted lookup.
    # None means "unknown", which providers must still attempt.
    is_preprint: Optional[bool] = None
    # An NCBI Bookshelf chapter (GeneReviews and the like), from the PubMed
    # record: the NBK accession, and "<book>/<part>" as litarch names the file.
    bookshelf_accession: Optional[str] = None
    bookshelf_part: Optional[str] = None


@dataclass
class FullTextLocation:
    """A located full-text resource for a reference.

    A provider returns one of three things: a downloadable ``url``
    (PDF/HTML/XML), inline ``text`` it has already extracted, or -- carrying
    neither -- a ``declined`` marker saying it found a candidate and refused it.
    Check ``declined`` before reading ``url``.

    Examples:
        >>> loc = FullTextLocation(url="https://x/y.pdf", format_hint="pdf")
        >>> loc.format_hint
        'pdf'
        >>> loc.text is None
        True
    """

    url: Optional[str] = None
    text: Optional[str] = None
    format_hint: Optional[str] = None  # "pdf" | "html" | "xml" | "text"
    oa_status: Optional[str] = None    # "gold" | "green" | "bronze" | ...
    license: Optional[str] = None
    provider: str = ""
    version: Optional[str] = None      # "publishedVersion" | "acceptedVersion" | ...
    # "open" | "publisher_free" | "user_library" | "institutional". Anything
    # other than "open" (or None) is withheld from ordinary validation and
    # routed to the private cache: see _enrich_with_full_text and
    # _save_by_access. "publisher_free" is free to read on the publisher's site
    # under no open licence -- readable, not redistributable.
    access_type: Optional[str] = None
    source_item_id: Optional[str] = None
    #: Set when a provider *found* a candidate and declined it on policy, rather
    #: than finding nothing. A declined location carries no ``url`` or ``text``
    #: and is never fetched; it exists so the chain can tell a decision we made
    #: apart from a fact about the article. Recording the first as the second is
    #: what leaves a bronze record that later converts to gold unexamined
    #: forever.
    declined: Optional[str] = None


@dataclass
class ReferenceContent:
    """Content retrieved from a reference.

    Examples:
        >>> ref = ReferenceContent(
        ...     reference_id="PMID:12345678",
        ...     title="Example Article",
        ...     content="This is the abstract and full text.",
        ...     content_type="abstract_only"
        ... )
        >>> ref.reference_id
        'PMID:12345678'
        >>> ref = ReferenceContent(
        ...     reference_id="DOI:10.5281/zenodo.123",
        ...     title="Dataset",
        ...     supplementary_files=[
        ...         SupplementaryFile(filename="data.csv", size_bytes=1000)
        ...     ]
        ... )
        >>> len(ref.supplementary_files)
        1
        >>> ref = ReferenceContent(
        ...     reference_id="DOI:10.1101/2024.01.01.573333",
        ...     title="A preprint",
        ...     is_preprint=True,
        ...     peer_review_status="preprint",
        ... )
        >>> ref.is_preprint
        True
        >>> ref.peer_review_status
        'preprint'
    """

    reference_id: str
    title: Optional[str] = None
    content: Optional[str] = None
    content_type: str = "unknown"  # abstract_only, full_text, etc.
    authors: Optional[list[str]] = None
    journal: Optional[str] = None
    year: Optional[str] = None
    doi: Optional[str] = None
    keywords: Optional[list[str]] = None  # MeSH terms, subjects, tags
    # PubMed PublicationTypeList values (https://www.nlm.nih.gov/mesh/pubtypes.html),
    # e.g. ["Journal Article", "Case Reports", "Clinical Trial"]. These classify the
    # source so downstream KBs can reason about evidence type. None when unknown.
    publication_types: Optional[list[str]] = None
    # For a book or book chapter (PubMed's BookDocument/Book): who published it,
    # where, and the series it belongs to. A NICE guideline has no authors or
    # journal, so these are what show it is a book (#183).
    publisher: Optional[str] = None
    publisher_location: Optional[str] = None
    collection: Optional[str] = None
    supplementary_files: Optional[list[SupplementaryFile]] = None
    metadata: dict = field(default_factory=dict)
    full_text_provider: Optional[str] = None
    full_text_url: Optional[str] = None
    oa_status: Optional[str] = None
    license: Optional[str] = None
    local_pdf_path: Optional[str] = None
    #: Why the provider chain refused a candidate it found, if it did. Distinct
    #: from ``full_text_attempted``, which asserts that a clean run concluded no
    #: full text is available: a decline is a decision about material that
    #: exists. Recorded so the chain is re-walked when the extractor version
    #: moves rather than on every run -- retryable, not retried indefinitely.
    full_text_declined: Optional[str] = None
    full_text_access_type: Optional[str] = None
    full_text_source_item_id: Optional[str] = None
    # Which version of a source that changes over time was read, so a committed
    # cache shows what a quote was checked against: for WIKIPEDIA, the article's
    # canonical URL, revision ID and that revision's timestamp.
    source_url: Optional[str] = None
    source_revision: Optional[str] = None
    source_revision_timestamp: Optional[str] = None
    # Preprint / peer-review status, surfaced so downstream KBs can apply policies
    # such as "a preprint may not be the sole support for a claim". Left as None
    # when the publication type is unknown; only asserted when positively detected
    # (e.g. Crossref type "posted-content"/subtype "preprint", or a Europe PMC
    # SRC:PPR record).
    is_preprint: Optional[bool] = None
    peer_review_status: Optional[str] = None  # e.g. "preprint", "peer_reviewed"
    # True once the full-text chain has been run to a clean (error-free) conclusion
    # for this record. Distinguishes "the abstract is all that exists" from "we
    # haven't successfully tried yet", so a transient outage isn't cached forever.
    full_text_attempted: bool = False


@dataclass
class SupportingTextMatch:
    """Result of matching supporting text against reference content.

    Examples:
        >>> match = SupportingTextMatch(
        ...     found=True,
        ...     similarity_score=0.95,
        ...     matched_text="This is the exact text found",
        ...     match_location="abstract"
        ... )
        >>> match.found
        True
        >>> match.similarity_score
        0.95

        >>> # With fuzzy matching suggestion
        >>> match = SupportingTextMatch(
        ...     found=False,
        ...     similarity_score=0.0,
        ...     error_message="Text not found",
        ...     suggested_fix="Capitalization differs - try: 'JAK1 protein'",
        ...     best_match="JAK1 protein is a tyrosine kinase"
        ... )
        >>> match.suggested_fix
        "Capitalization differs - try: 'JAK1 protein'"
    """

    found: bool
    similarity_score: float = 0.0
    matched_text: Optional[str] = None
    match_location: Optional[str] = None  # abstract, full_text, etc.
    error_message: Optional[str] = None
    suggested_fix: Optional[str] = None  # Actionable suggestion when validation fails
    best_match: Optional[str] = None  # Closest matching text found via fuzzy matching


@dataclass
class ValidationResult:
    """Result of validating a single supporting text against a reference.

    Examples:
        >>> result = ValidationResult(
        ...     is_valid=True,
        ...     reference_id="PMID:12345678",
        ...     supporting_text="example quote",
        ...     severity=ValidationSeverity.INFO
        ... )
        >>> result.is_valid
        True
    """

    is_valid: bool
    reference_id: str
    supporting_text: str
    severity: ValidationSeverity = ValidationSeverity.ERROR
    message: Optional[str] = None
    match_result: Optional[SupportingTextMatch] = None
    path: Optional[str] = None  # Path in data structure (e.g., "annotations[0].evidence")
    title_checked: bool = False  # An actual comparison against a fetched title
    skipped: bool = False  # Validation bypassed by configured reference prefix
    unavailable: bool = False  # Required reference content or title could not be obtained


@dataclass
class ValidationReport:
    """Summary report of all validation results.

    Examples:
        >>> report = ValidationReport()
        >>> report.add_result(ValidationResult(
        ...     is_valid=True,
        ...     reference_id="PMID:12345678",
        ...     supporting_text="test"
        ... ))
        >>> report.total_validations
        1
        >>> report.valid_count
        1
    """

    results: list[ValidationResult] = field(default_factory=list)

    def add_result(self, result: ValidationResult) -> None:
        """Add a validation result to the report.

        Examples:
            >>> report = ValidationReport()
            >>> report.add_result(ValidationResult(
            ...     is_valid=False,
            ...     reference_id="PMID:99999",
            ...     supporting_text="not found"
            ... ))
            >>> report.total_validations
            1
            >>> report.error_count
            1
        """
        self.results.append(result)

    @property
    def total_validations(self) -> int:
        """Total number of validations performed.

        Examples:
            >>> report = ValidationReport()
            >>> report.total_validations
            0
        """
        return len(self.results)

    @property
    def valid_count(self) -> int:
        """Number of valid results.

        Examples:
            >>> report = ValidationReport()
            >>> report.add_result(ValidationResult(
            ...     is_valid=True,
            ...     reference_id="PMID:1",
            ...     supporting_text="test"
            ... ))
            >>> report.valid_count
            1
        """
        return sum(1 for r in self.results if r.is_valid)

    @property
    def invalid_count(self) -> int:
        """Number of invalid results.

        Examples:
            >>> report = ValidationReport()
            >>> report.add_result(ValidationResult(
            ...     is_valid=False,
            ...     reference_id="PMID:1",
            ...     supporting_text="test"
            ... ))
            >>> report.invalid_count
            1
        """
        return sum(1 for r in self.results if not r.is_valid)

    @property
    def error_count(self) -> int:
        """Number of errors.

        Examples:
            >>> report = ValidationReport()
            >>> report.add_result(ValidationResult(
            ...     is_valid=False,
            ...     reference_id="PMID:1",
            ...     supporting_text="test",
            ...     severity=ValidationSeverity.ERROR
            ... ))
            >>> report.error_count
            1
        """
        return sum(1 for r in self.results if r.severity == ValidationSeverity.ERROR)

    @property
    def warning_count(self) -> int:
        """Number of warnings.

        Examples:
            >>> report = ValidationReport()
            >>> report.add_result(ValidationResult(
            ...     is_valid=False,
            ...     reference_id="PMID:1",
            ...     supporting_text="test",
            ...     severity=ValidationSeverity.WARNING
            ... ))
            >>> report.warning_count
            1
        """
        return sum(1 for r in self.results if r.severity == ValidationSeverity.WARNING)

    @property
    def is_valid(self) -> bool:
        """Whether all validations passed (no errors).

        Examples:
            >>> report = ValidationReport()
            >>> report.is_valid
            True
            >>> report.add_result(ValidationResult(
            ...     is_valid=False,
            ...     reference_id="PMID:1",
            ...     supporting_text="test",
            ...     severity=ValidationSeverity.ERROR
            ... ))
            >>> report.is_valid
            False
        """
        return self.error_count == 0
