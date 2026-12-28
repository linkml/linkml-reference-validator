"""LinkML validation plugin for reference validation."""

import logging
from collections.abc import Iterator
from importlib.util import find_spec
from pathlib import Path
from typing import Any, NamedTuple, Optional

from curies import Converter

from linkml_reference_validator.field_detection import (
    FallbackSlotNames,
    is_excerpt_slot,
    is_reference_slot,
    is_title_slot,
)
from linkml_reference_validator.models import ReferenceValidationConfig
from linkml_reference_validator.validation.supporting_text_validator import (
    SupportingTextValidator,
)

_LINKML_AVAILABLE = (
    find_spec("linkml") is not None and find_spec(
        "linkml.validator") is not None
)

logger = logging.getLogger(__name__)


class ResolvedReference(NamedTuple):
    """A reference an instance cites, as read from its reference field."""

    reference_id: str
    #: The title carried by a reference object, if any.
    title: Optional[str]
    #: Where the reference is in the data, e.g. ``reference[1]``.
    path: str


def extract_reference_id(reference_value: Any) -> Optional[str]:
    """The identifier a single reference value names, or None.

    A string is the identifier; a reference object carries it as ``id`` (or
    ``reference_id``). Anything else, including a list of references or an
    identifier that is not text, names no single reference. Defined outside
    the plugin so code that runs without LinkML, such as ``repair data``,
    reads references the same way (#138).

    Examples:
        >>> extract_reference_id("PMID:12345678")
        'PMID:12345678'
        >>> extract_reference_id({"id": "PMID:12345678", "title": "T"})
        'PMID:12345678'
        >>> extract_reference_id({"reference_id": "PMID:1"})
        'PMID:1'
        >>> extract_reference_id({"id": 123}) is None
        True
        >>> extract_reference_id(["PMID:1", "PMID:2"]) is None
        True
    """
    if isinstance(reference_value, dict):
        reference_value = reference_value.get("id") or reference_value.get("reference_id")
    # Only text can be an identifier; {"id": 123} would crash parsing.
    if isinstance(reference_value, str) and reference_value:
        return reference_value
    return None


if _LINKML_AVAILABLE:
    # NOTE: `linkml` is optional. We only import LinkML modules when available.
    # Ruff's E402 doesn't like imports in blocks, so we silence it per-import.
    from linkml.validator.plugins import ValidationPlugin  # type: ignore  # noqa: E402
    from linkml.validator.report import (  # type: ignore  # noqa: E402
        Severity,
        ValidationResult as LinkMLValidationResult,
    )
    from linkml.validator.validation_context import (  # type: ignore  # noqa: E402
        ValidationContext,
    )
    from linkml_runtime.utils.schemaview import SchemaView  # type: ignore  # noqa: E402
    from linkml_runtime.linkml_model.meta import SlotDefinition  # type: ignore  # noqa: E402

    class ReferenceValidationPlugin(ValidationPlugin):
        """LinkML validation plugin for supporting text and title validation.

        This plugin integrates with the LinkML validation framework to validate
        that supporting text quotes actually appear in their referenced publications
        and that reference titles match expected values.

        The plugin discovers reference, excerpt, and title fields using LinkML's
        interface mechanism (implements) or slot_uri. It supports:

        Excerpt fields (canonical: oa:exact, legacy: linkml:excerpt):
            - oa:exact (http://www.w3.org/ns/oa#exact) - W3C Web Annotation
            - linkml:excerpt (https://w3id.org/linkml/excerpt) - legacy

        Reference fields (canonical: dcterms:references, legacy: linkml:authoritative_reference):
            - dcterms:references (http://purl.org/dc/terms/references) - Dublin Core
            - dcterms:source (http://purl.org/dc/terms/source) - Dublin Core alt
            - linkml:authoritative_reference - legacy

        Title fields:
            - dcterms:title (http://purl.org/dc/terms/title) - Dublin Core

        Examples:
            >>> config = ReferenceValidationConfig()
            >>> plugin = ReferenceValidationPlugin(config=config)
            >>> plugin.config.cache_dir
            PosixPath('references_cache')
        """

        def __init__(
            self,
            config: Optional[ReferenceValidationConfig] = None,
            cache_dir: Optional[str] = None,
        ):
            """Initialize the validation plugin.

            Args:
                config: Full configuration object (if provided, other args ignored)
                cache_dir: Directory for caching references

            Examples:
                >>> plugin = ReferenceValidationPlugin(cache_dir="/tmp/cache")
                >>> plugin.config.cache_dir
                PosixPath('/tmp/cache')
            """
            if config is None:
                config = ReferenceValidationConfig()
                if cache_dir is not None:
                    config.cache_dir = Path(cache_dir)

            self.config = config
            self.validator = SupportingTextValidator(config)
            self.schema_view: Optional[SchemaView] = None
            self.reset_counts()

        def reset_counts(self) -> None:
            """Reset execution counters (also called before each LinkML validation).

            Checked snippets are comparisons with fetched content, whether they
            match or fail. Skipped prefixes and unavailable content are separate.
            Blank/absent excerpts and missing references perform no comparison.
            Titles count actual comparisons, including those bundled with snippets.
            Counts describe execution, never the number of yielded issues.
            With lazy process()/iter_results() callers, counts are final only
            after the result iterator is exhausted; early stopping leaves partial
            counts. Validator.validate() consumes that iterator before returning.
            """
            self.snippets_checked = 0
            self.snippets_skipped = 0
            self.snippets_unavailable = 0
            self.titles_checked = 0

        @property
        def cache_dir(self) -> Path:
            """Return the cache directory for this plugin."""
            return self.config.cache_dir

        @cache_dir.setter
        def cache_dir(self, value: Path) -> None:
            """Update the cache directory for this plugin."""
            self.config.cache_dir = value

        def pre_process(self, context: ValidationContext) -> None:
            """Pre-process hook called before validation.

            Args:
                context: Validation context from LinkML

            Examples:
                >>> from linkml.validator.validation_context import ValidationContext
                >>> config = ReferenceValidationConfig()
                >>> plugin = ReferenceValidationPlugin(config=config)
                >>> # Would be called by LinkML validator
            """
            self.reset_counts()
            if hasattr(context, "schema_view") and context.schema_view:
                self.schema_view = context.schema_view
            logger.info("ReferenceValidationPlugin initialized")

        def process(
            self,
            instance: dict[str, Any],
            context: ValidationContext,
        ) -> Iterator[LinkMLValidationResult]:
            """Validate an instance.

            Args:
                instance: Data instance to validate
                context: Validation context

            Yields:
                ValidationResult objects for any issues found

            Examples:
                >>> from linkml.validator.validation_context import ValidationContext
                >>> config = ReferenceValidationConfig()
                >>> plugin = ReferenceValidationPlugin(config=config)
                >>> # Would be called by LinkML validator:
                >>> # results = list(plugin.process(instance, context))
            """
            if not self.schema_view:
                logger.warning("No schema view available for validation")
                return

            target_class = (
                context.target_class if hasattr(
                    context, "target_class") else None
            )
            if not target_class:
                logger.warning("No target class specified")
                return

            yield from self._validate_instance(instance, target_class, path="")

        def _validate_instance(  # type: ignore
            self,
            instance: dict[str, Any],
            class_name: str,
            path: str,
            inherited_references: Optional[list[ResolvedReference]] = None,
            inherited_title: Optional[str] = None,
        ) -> Iterator[LinkMLValidationResult]:
            """Recursively validate an instance and nested objects.

            Args:
                instance: Instance data
                class_name: Class name from schema
                path: Current path in data structure
                inherited_references: Optional parent-resolved references for nested excerpt items
                inherited_title: Optional parent title when references are inherited

            Yields:
                ValidationResult objects
            """
            if not self.schema_view:
                return
            class_def = self.schema_view.get_class(class_name)
            if not class_def:
                return
            # A declared range (often abstract) may be narrowed by the object's
            # type designator; resolving here covers the top-level target
            # class and every recursion site, keyed mappings included (#170).
            concrete_class = self._resolve_concrete_class(instance, class_name)
            if concrete_class is None:
                # Falling back silently would hide a typo behind a passing
                # run that checked none of the subclass's slots.
                yield self._unresolved_type_warning(instance, class_name, path)
            else:
                class_name = concrete_class

            reference_fields = self._find_reference_fields(class_name)
            excerpt_fields = self._find_excerpt_fields(class_name)
            title_fields = self._find_title_fields(class_name)

            # Resolve local references once so child excerpt objects without their
            # own reference slot can inherit the enclosing reference context.
            local_resolved, local_unusable = self._resolve_references(
                instance, reference_fields, path
            )
            local_title_field = next((f for f in title_fields if instance.get(f)), None)
            local_title = instance[local_title_field] if local_title_field is not None else None
            effective_inherited_refs = local_resolved if local_resolved else inherited_references
            effective_inherited_title = (
                local_title if local_resolved else (local_title or inherited_title)
            )

            # Whether any excerpt was checked or attempted: that check includes
            # the title, or reports why neither can be checked.
            excerpt_attempted = False
            # A title field beside several references is checked once per
            # instance, after every excerpt field: (title, reference IDs, path).
            pending_title: Optional[tuple[str, list[str], str]] = None

            for excerpt_field in excerpt_fields:
                excerpt_value = instance.get(excerpt_field)
                excerpt_path = f"{path}.{excerpt_field}" if path else excerpt_field

                # A multivalued excerpt slot holds a list: each item is an
                # excerpt in its own right, checked at its own [i] path (#141).
                if isinstance(excerpt_value, list):
                    items = [
                        (item, f"{excerpt_path}[{i}]")
                        for i, item in enumerate(excerpt_value)
                    ]
                else:
                    items = [(excerpt_value, excerpt_path)]
                excerpts: list[tuple[str, str]] = []
                for item, item_path in items:
                    problem = self._excerpt_problem(item, excerpt_field, item_path)
                    if problem is not None:
                        yield problem
                    elif isinstance(item, str) and item:
                        # Anything not text was reported by _excerpt_problem.
                        excerpts.append((item, item_path))

                if not excerpts:
                    continue
                excerpt_attempted = True

                # A reference given but unusable must not let the excerpt pass
                # unchecked: it is reported, by _resolve_references.
                resolved, unusable = local_resolved, local_unusable
                for value, value_path in unusable:
                    yield self._unusable_reference(value, value_path, excerpt_path)
                using_inherited = False
                if not resolved and not unusable and inherited_references:
                    resolved = inherited_references
                    using_inherited = True
                if not resolved:
                    continue
                references = [(ref.reference_id, ref.title) for ref in resolved]
                # A title field names the paper, so it replaces any title a
                # reference object carries.
                title_field = local_title_field
                if len(references) == 1:
                    reference_id, expected_title = references[0]
                    if title_field is not None:
                        expected_title = instance[title_field]
                    elif using_inherited and inherited_title is not None:
                        expected_title = inherited_title
                    for excerpt, item_path in excerpts:
                        yield from self._validate_excerpt(
                            excerpt, reference_id, expected_title, item_path
                        )
                elif title_field is None:
                    # Listed objects carry their own titles.
                    for excerpt, item_path in excerpts:
                        yield from self._validate_excerpt_any(
                            excerpt, references, item_path
                        )
                else:
                    # One title for several references: like the excerpt, it
                    # passes if it is any one of theirs. Checked on its own, so
                    # the excerpt may come from one reference and the title
                    # name another, and once, after the excerpt fields.
                    reference_ids = [ref.reference_id for ref in resolved]
                    for excerpt, item_path in excerpts:
                        yield from self._validate_excerpt_any(
                            excerpt, [(rid, None) for rid in reference_ids], item_path
                        )
                    title_path = f"{path}.{title_field}" if path else title_field
                    pending_title = (instance[title_field], reference_ids, title_path)

            if pending_title is not None:
                yield from self._validate_title_any(*pending_title)

            # If there was no excerpt to check, validate titles on their own,
            # over the same reference shapes as excerpts (#146). An excerpt
            # whose references were unusable has already reported them, and
            # left no identifier to check a title against.
            if not excerpt_attempted:
                yield from self._validate_titles_only(
                    instance, reference_fields, title_fields, path
                )

            # Only slots actually defined on the class can be induced; data may
            # carry extra keys (a stray ``id``, metadata, a typo) that are not
            # slots. induced_slot() raises ValueError for those, so skip them.
            class_slots = set(self.schema_view.class_slots(class_name))

            for slot_name, value in instance.items():
                if value is None or slot_name not in class_slots:
                    continue

                slot = self.schema_view.induced_slot(slot_name, class_name)
                if not slot:
                    continue

                slot_path = f"{path}.{slot_name}" if path else slot_name

                if isinstance(value, dict):
                    range_class = slot.range
                    if range_class and self.schema_view.get_class(range_class):
                        if slot.multivalued and self._is_keyed_mapping(value, range_class):
                            # A keyed mapping (inlined_as_list: false), not one
                            # object: validate every object in it (#139).
                            yield from self._validate_keyed_objects(
                                value,
                                range_class,
                                slot_path,
                                effective_inherited_refs,
                                effective_inherited_title,
                            )
                        else:
                            yield from self._validate_instance(
                                value,
                                range_class,
                                slot_path,
                                effective_inherited_refs,
                                effective_inherited_title,
                            )

                elif isinstance(value, list):
                    for i, item in enumerate(value):
                        item_path = f"{slot_path}[{i}]"
                        if isinstance(item, dict):
                            range_class = slot.range
                            if range_class and self.schema_view.get_class(range_class):
                                yield from self._validate_instance(
                                    item,
                                    range_class,
                                    item_path,
                                    effective_inherited_refs,
                                    effective_inherited_title,
                                )

        def _resolve_references(
            self,
            instance: dict[str, Any],
            reference_fields: list[str],
            path: str,
        ) -> tuple[list[ResolvedReference], list[tuple[Any, str]]]:
            """The references an instance cites, and the values that name none.

            Reference fields are tried in turn; the first holding a usable
            identifier supplies the references. A multivalued slot holds a list;
            a single value is a list of one. Absent, null or an empty list is
            no reference, but any other value, "" and 0 included, was meant as
            one, so a value with no readable identifier is returned for the
            caller to report, with its path, rather than letting a check pass
            unchecked. They come from the field used, or, if none is usable,
            from the first field with a value only: one error is enough to say
            the check cannot be made.

            Returns:
                The usable references, and ``(value, path)`` for each unusable one

            Examples:
                >>> plugin = ReferenceValidationPlugin(config=ReferenceValidationConfig())
                >>> plugin._resolve_references(
                ...     {"ref": ["PMID:1", {"title": "T"}]}, ["ref"], "")
                ([ResolvedReference(reference_id='PMID:1', title=None, path='ref[0]')], [({'title': 'T'}, 'ref[1]')])
                >>> plugin._resolve_references({"ref": ""}, ["ref"], "e")
                ([], [('', 'e.ref')])
            """
            unusable: list[tuple[Any, str]] = []
            for ref_field in reference_fields:
                ref_value = instance.get(ref_field)
                if ref_value is None or ref_value == []:
                    continue
                ref_path = f"{path}.{ref_field}" if path else ref_field
                is_list = isinstance(ref_value, list)
                items = ref_value if is_list else [ref_value]
                references = []
                field_unusable = []
                for i, item in enumerate(items):
                    item_path = f"{ref_path}[{i}]" if is_list else ref_path
                    reference_id = self._extract_reference_id(item)
                    if reference_id:
                        references.append(
                            ResolvedReference(reference_id, self._extract_title(item), item_path)
                        )
                    else:
                        field_unusable.append((item, item_path))
                if references:
                    return references, field_unusable
                unusable = unusable or field_unusable
            return [], unusable

        def _validate_titles_only(
            self,
            instance: dict[str, Any],
            reference_fields: list[str],
            title_fields: list[str],
            path: str,
        ) -> Iterator[LinkMLValidationResult]:
            """Validate titles where there is no excerpt to validate them with.

            The instance's first title names one paper: with one reference it
            must be that reference's title; with several it passes if it is any
            one's, as an excerpt does. Without one, each listed reference object
            that carries its own ``title`` is checked against its own reference.
            A reference with no usable identifier is reported, not skipped.
            """
            title_field = next((f for f in title_fields if instance.get(f)), None)
            if title_field is not None:
                title_path = f"{path}.{title_field}" if path else title_field
                resolved, unusable = self._resolve_references(
                    instance, reference_fields, path
                )
                for value, value_path in unusable:
                    yield self._unusable_reference(value, value_path, title_path)
                title = instance[title_field]
                if len(resolved) == 1:
                    yield from self._validate_title(
                        title, resolved[0].reference_id, title_path
                    )
                elif resolved:
                    yield from self._validate_title_any(
                        title, [ref.reference_id for ref in resolved], title_path
                    )
                return

            resolved, unusable = self._resolve_references(instance, reference_fields, path)
            # Only a reference carrying a title of its own leaves one unchecked.
            for value, value_path in unusable:
                if self._extract_title(value):
                    yield self._unusable_reference(value, value_path, f"{value_path}.title")
            for ref in resolved:
                if ref.title:
                    yield from self._validate_title(
                        ref.title, ref.reference_id, f"{ref.path}.title"
                    )

        def _validate_title_any(
            self, title: str, reference_ids: list[str], path: str
        ) -> Iterator[LinkMLValidationResult]:
            """Validate a title that should be the title of one of several references.

            Mirrors :meth:`_validate_excerpt_any`: the first reference whose
            title matches passes it and the rest are not fetched; a skipped
            prefix vouches for nothing; the title counts once; if none matches,
            one error names each reference with its own reason.
            """
            results = []
            skipped = []
            for reference_id in reference_ids:
                result = self.validator.validate_title(
                    reference_id, expected_title=title, path=path
                )
                if result.skipped:
                    skipped.append(reference_id)
                    continue
                if result.is_valid:
                    self.titles_checked += int(result.title_checked)
                    return
                results.append((reference_id, result))
            if not results:
                return
            self.titles_checked += int(any(result.title_checked for _, result in results))
            severity = min(
                (self._convert_severity(result.severity) for _, result in results),
                key=list(Severity).index,
            )
            details = "; ".join(
                f"{reference_id}: {result.message or 'title validation failed'}"
                for reference_id, result in results
            )
            if skipped:
                details += f"; not checked (skipped prefix): {', '.join(skipped)}"
            yield LinkMLValidationResult(
                type="reference_validation",
                severity=severity,
                message=(
                    f"Title matches none of the {len(results)} cited references ({details})"
                ),
                instance={"title": title, "reference_ids": [r for r, _ in results]},
                instantiates=path,
                context=[path] if path else [],
                source="ReferenceValidationPlugin",
            )

        def _excerpt_problem(
            self, excerpt: Any, excerpt_field: str, path: str
        ) -> Optional[LinkMLValidationResult]:
            """Report an excerpt that cannot be evidence, or None if it may be.

            A present-but-insubstantial excerpt is evidence of nothing. It must
            be reported rather than skipped: downstream substring matching
            would accept it against almost any reference, and it may have no
            reference at all. An absent excerpt (None) is not a problem here;
            whether the slot is required is the schema's business.

            Examples:
                >>> plugin = ReferenceValidationPlugin(config=ReferenceValidationConfig())
                >>> plugin._excerpt_problem("Protein X binds Y", "supporting_text", "p") is None
                True
                >>> plugin._excerpt_problem(None, "supporting_text", "p") is None
                True
                >>> plugin._excerpt_problem(5, "supporting_text", "p").message
                "Supporting text must be text, not int (in 'supporting_text')"
            """
            if excerpt is None:
                return None
            if isinstance(excerpt, str):
                message = self.validator.check_excerpt_content(excerpt)
            else:
                message = f"Supporting text must be text, not {type(excerpt).__name__}"
            if not message:
                return None
            return LinkMLValidationResult(
                type="reference_validation",
                severity=Severity.ERROR,
                message=f"{message} (in '{excerpt_field}')",
                instance={excerpt_field: excerpt},
                instantiates=path,
                context=[path],
                source="ReferenceValidationPlugin",
            )

        def _type_designator(self, class_name: str) -> Optional[SlotDefinition]:
            """The ``designates_type`` slot of ``class_name``, own or inherited."""
            if not self.schema_view:
                return None
            return next(
                (
                    slot
                    for slot in self.schema_view.class_induced_slots(class_name)
                    if slot.designates_type
                ),
                None,
            )

        def _designator_value(
            self, instance: dict[str, Any], designator: SlotDefinition
        ) -> Any:
            """The value ``instance`` gives its type designator, by name or alias."""
            value = instance.get(designator.name)
            if value is None and designator.alias:
                value = instance.get(designator.alias)
            return value

        def _resolve_concrete_class(
            self, instance: dict[str, Any], class_name: str
        ) -> Optional[str]:
            """The class an instance names through its ``designates_type`` slot.

            If ``class_name`` has a type designator slot (its own or inherited)
            and the instance sets it, the value is matched against class names
            and then against each class's URI, so a name, a CURIE or a full URI
            all resolve. All three forms are accepted whatever the designator's
            range is (LinkML ties ``string`` to names, ``uriorcurie`` to CURIEs
            and ``uri`` to URIs): enforcing the exact form is the core LinkML
            validator's job, and this plugin only needs the class, so the
            leniency is deliberate.

            The named class is used only when it is ``class_name`` or a
            descendant of it, since the data cannot widen its declared range.
            With no designator, or no value set, the answer is ``class_name``.
            A value that is set but names no such class (an unknown name, an
            unrelated class, a value that is not text) gives ``None``, so the
            caller can report it rather than fall back silently.

            Examples:
                >>> from linkml_runtime.utils.schemaview import SchemaView
                >>> plugin = ReferenceValidationPlugin()
                >>> plugin.schema_view = SchemaView('''
                ... id: https://example.org/s
                ... name: s
                ... prefixes:
                ...   ex: https://example.org/s/
                ... default_prefix: ex
                ... classes:
                ...   Model:
                ...     abstract: true
                ...     attributes:
                ...       type:
                ...         designates_type: true
                ...   Organoid:
                ...     is_a: Model
                ...   Other: {}
                ... ''')
                >>> plugin._resolve_concrete_class({"type": "Organoid"}, "Model")
                'Organoid'
                >>> plugin._resolve_concrete_class({"type": "ex:Organoid"}, "Model")
                'Organoid'
                >>> plugin._resolve_concrete_class(
                ...     {"type": "https://example.org/s/Organoid"}, "Model")
                'Organoid'
                >>> plugin._resolve_concrete_class({}, "Model")
                'Model'
                >>> plugin._resolve_concrete_class({"type": "Other"}, "Model") is None
                True
            """
            if not self.schema_view:
                return class_name
            sv = self.schema_view
            designator = self._type_designator(class_name)
            if designator is None:
                return class_name
            value = self._designator_value(instance, designator)
            if value is None:
                return class_name
            if not isinstance(value, str) or not value:
                return None

            candidates = [class_name, *sv.class_descendants(class_name, reflexive=False)]
            if value in candidates:
                return value
            expanded = sv.expand_curie(value)
            for candidate in candidates:
                if expanded in (
                    sv.get_uri(candidate, expand=True),
                    sv.expand_curie(sv.get_uri(candidate)),
                ):
                    return candidate
            return None

        def _unresolved_type_warning(
            self, instance: dict[str, Any], class_name: str, path: str
        ) -> LinkMLValidationResult:
            """A warning that an object's type designator names no usable class.

            The object is still validated as ``class_name``, but any slots its
            intended subclass defines go unchecked, so the run must not pass
            in silence (#170).
            """
            designator = self._type_designator(class_name)
            assert designator is not None  # only called after a designator was found
            value = self._designator_value(instance, designator)
            return LinkMLValidationResult(
                type="reference_validation",
                severity=Severity.WARN,
                message=(
                    f"Type designator '{designator.name}' value {value!r} names "
                    f"neither {class_name} nor a subclass of it; validated as "
                    f"{class_name}, so slots defined only on subclasses were not "
                    f"checked"
                ),
                instance={designator.name: value},
                instantiates=path,
                context=[path] if path else [],
                source="ReferenceValidationPlugin",
            )

        def _is_keyed_mapping(self, value: dict[str, Any], class_name: str) -> bool:
            """Whether a dict in a multivalued slot maps keys to objects of ``class_name``.

            Decided by the keys: a dict any of whose keys is a slot of the class
            (or a slot's alias) is one object written without the list, and is
            validated as such, as it always was. Otherwise it is a keyed mapping,
            which only a class with an identifier or ``key`` slot can have. The
            values are not consulted, so a compact entry beside an object does
            not hide that object; :meth:`_validate_keyed_objects` skips such
            entries one by one.
            """
            if not self.schema_view or not value:
                return False
            if self.schema_view.get_identifier_slot(class_name, use_key=True) is None:
                return False
            slot_names = set(self.schema_view.class_slots(class_name))
            for slot_name in list(slot_names):
                alias = self.schema_view.induced_slot(slot_name, class_name).alias
                if alias:
                    slot_names.add(alias)
            return not any(key in slot_names for key in value)

        def _validate_keyed_objects(
            self,
            mapping: dict[str, Any],
            class_name: str,
            path: str,
            inherited_references: Optional[list[ResolvedReference]] = None,
            inherited_title: Optional[str] = None,
        ) -> Iterator[LinkMLValidationResult]:
            """Validate each object of a keyed mapping (``inlined_as_list: false``).

            The key is the object's identifier, so it is supplied when the
            object omits it, as LinkML loaders do. A value that is not a mapping
            is the compact form, which sets one non-key slot and so cannot hold
            both a reference and an excerpt; it is left to schema validation.
            """
            if not self.schema_view:
                return
            identifier = self.schema_view.get_identifier_slot(class_name, use_key=True)
            for key, obj in mapping.items():
                if obj is None:
                    obj = {}
                if not isinstance(obj, dict):
                    continue
                if identifier is not None and identifier.name not in obj:
                    obj = {identifier.name: key, **obj}
                yield from self._validate_instance(
                    obj,
                    class_name,
                    f"{path}[{key}]",
                    inherited_references,
                    inherited_title,
                )

        def _convert_severity(self, severity: Any) -> Severity:
            """Translate internal severities to LinkML Severity enum.

            Handles ValidationSeverity (uses WARNING) and falls back to ERROR
            for unknown values to avoid AttributeErrors when LinkML expects
            WARN instead of WARNING.
            """
            if isinstance(severity, Severity):
                return severity

            sev_value = getattr(severity, "value", severity)
            if hasattr(sev_value, "value"):
                sev_value = sev_value.value

            sev_str = str(sev_value).upper() if sev_value is not None else ""
            if sev_str == "ERROR":
                return Severity.ERROR
            if sev_str in {"WARN", "WARNING"}:
                return Severity.WARN
            if sev_str == "INFO":
                return Severity.INFO

            logger.warning(
                "Unknown severity %s, defaulting to ERROR", severity)
            return Severity.ERROR

        def _get_converter(self) -> Optional[Converter]:
            """Get a curies Converter from the schema for CURIE expansion.

            Returns:
                Converter instance or None if unavailable
            """
            if not self.schema_view:
                return None
            schema = self.schema_view.schema
            if schema and schema.prefixes:
                # schema.prefixes is a list of Prefix objects
                # Each Prefix object has a prefix_name and prefix_reference attribute
                prefix_map: dict[str, str] = {}
                for prefix in schema.prefixes:
                    prefix_name = getattr(prefix, "prefix_name", None)
                    prefix_reference = getattr(prefix, "prefix_reference", None)
                    if isinstance(prefix_name, str) and prefix_reference is not None:
                        prefix_map[prefix_name] = str(prefix_reference)
                if prefix_map:
                    return Converter.from_prefix_map(prefix_map)
            return None

        # type: ignore
        def _find_reference_fields(self, class_name: str) -> list[str]:
            """Find slots that represent authoritative references.

            Supports canonical URIs (dcterms:references, dcterms:source) and
            legacy URIs (linkml:authoritative_reference) via implements or slot_uri.
            Custom prefixes are resolved using the schema's prefix map.

            Args:
                class_name: Class to search

            Returns:
                List of slot names

            Examples:
                >>> config = ReferenceValidationConfig()
                >>> plugin = ReferenceValidationPlugin(config=config)
                >>> # Would need schema_view to actually work
            """
            fields: list[str] = []
            if not self.schema_view:
                return fields
            class_def = self.schema_view.get_class(class_name)
            if not class_def:
                return fields

            converter = self._get_converter()

            for slot_name in self.schema_view.class_slots(class_name):
                slot = self.schema_view.induced_slot(slot_name, class_name)
                if slot and is_reference_slot(slot, converter):
                    fields.append(slot_name)

            # Fallback: check for common reference slot names
            class_slots = list(self.schema_view.class_slots(class_name))
            for fallback_name in FallbackSlotNames.REFERENCE:
                if fallback_name in class_slots and fallback_name not in fields:
                    fields.append(fallback_name)

            return fields

        # type: ignore
        def _find_excerpt_fields(self, class_name: str) -> list[str]:
            """Find slots that represent excerpt/supporting text fields.

            Supports canonical URI (oa:exact) and legacy URI (linkml:excerpt)
            via implements or slot_uri. Custom prefixes are resolved using
            the schema's prefix map.

            Args:
                class_name: Class to search

            Returns:
                List of slot names

            Examples:
                >>> config = ReferenceValidationConfig()
                >>> plugin = ReferenceValidationPlugin(config=config)
                >>> # Would need schema_view to actually work
            """
            fields: list[str] = []
            if not self.schema_view:
                return fields
            class_def = self.schema_view.get_class(class_name)
            if not class_def:
                return fields

            converter = self._get_converter()

            for slot_name in self.schema_view.class_slots(class_name):
                slot = self.schema_view.induced_slot(slot_name, class_name)
                if slot and is_excerpt_slot(slot, converter):
                    fields.append(slot_name)

            # Fallback: check for common excerpt slot names
            class_slots = list(self.schema_view.class_slots(class_name))
            for fallback_name in FallbackSlotNames.EXCERPT:
                if fallback_name in class_slots and fallback_name not in fields:
                    fields.append(fallback_name)

            return fields

        # type: ignore
        def _find_title_fields(self, class_name: str) -> list[str]:
            """Find slots that represent title fields.

            Supports dcterms:title via implements or slot_uri. Custom prefixes
            are resolved using the schema's prefix map. A slot named ``title``
            that declares no slot_uri is also a title field.

            Args:
                class_name: Class to search

            Returns:
                List of slot names

            Examples:
                >>> config = ReferenceValidationConfig()
                >>> plugin = ReferenceValidationPlugin(config=config)
                >>> # Would need schema_view to actually work
            """
            fields: list[str] = []
            if not self.schema_view:
                return fields
            class_def = self.schema_view.get_class(class_name)
            if not class_def:
                return fields

            converter = self._get_converter()

            for slot_name in self.schema_view.class_slots(class_name):
                slot = self.schema_view.induced_slot(slot_name, class_name)
                if slot and is_title_slot(slot, converter):
                    fields.append(slot_name)

            # Fallback: check for common title slot names. A slot_uri that is not
            # a title URI says the title is the record's own, not a reference's.
            class_slots = list(self.schema_view.class_slots(class_name))
            for fallback_name in FallbackSlotNames.TITLE:
                if fallback_name in class_slots and fallback_name not in fields:
                    slot = self.schema_view.induced_slot(fallback_name, class_name)
                    if not slot.slot_uri:
                        fields.append(fallback_name)

            return fields

        def _extract_reference_id(self, reference_value: Any) -> Optional[str]:
            """Extract reference ID from various value formats.

            Supports:
            - String: "PMID:12345678"
            - Dict with 'id': {"id": "PMID:12345678", "title": "..."}

            Args:
                reference_value: Reference value from data

            Returns:
                Reference ID string or None

            Examples:
                >>> config = ReferenceValidationConfig()
                >>> plugin = ReferenceValidationPlugin(config=config)
                >>> plugin._extract_reference_id("PMID:12345678")
                'PMID:12345678'
                >>> plugin._extract_reference_id({"id": "PMID:12345678"})
                'PMID:12345678'
                >>> plugin._extract_reference_id({"id": 123}) is None
                True
            """
            return extract_reference_id(reference_value)

        def _extract_title(self, reference_value: Any) -> Optional[str]:
            """Extract title from reference value.

            Args:
                reference_value: Reference value from data

            Returns:
                Title string or None

            Examples:
                >>> config = ReferenceValidationConfig()
                >>> plugin = ReferenceValidationPlugin(config=config)
                >>> plugin._extract_title({"id": "PMID:12345678", "title": "Test"})
                'Test'
            """
            if isinstance(reference_value, dict):
                return reference_value.get("title") or reference_value.get(
                    "reference_title"
                )
            return None

        def _validate_excerpt(
            self,
            excerpt: str,
            reference_id: str,
            expected_title: Optional[str],
            path: str,
        ) -> Iterator[LinkMLValidationResult]:
            """Validate an excerpt against a reference.

            Args:
                excerpt: Supporting text to validate
                reference_id: Reference identifier
                expected_title: Optional expected title
                path: Path in data structure

            Yields:
                ValidationResult if validation fails
            """
            result = self.validator.validate(
                excerpt, reference_id, expected_title=expected_title, path=path
            )
            if result.match_result is not None:
                self.snippets_checked += 1
            elif result.skipped:
                self.snippets_skipped += 1
            elif result.unavailable:
                self.snippets_unavailable += 1
            self.titles_checked += int(result.title_checked)

            if not result.is_valid:
                severity = self._convert_severity(result.severity)
                yield LinkMLValidationResult(
                    type="reference_validation",
                    severity=severity,
                    message=result.message or "Supporting text validation failed",
                    instance={"supporting_text": excerpt,
                              "reference_id": reference_id},
                    instantiates=path,
                    context=[path] if path else [],
                    source="ReferenceValidationPlugin",
                )

        def _validate_excerpt_any(
            self,
            excerpt: str,
            references: list[tuple[str, Optional[str]]],
            path: str,
        ) -> Iterator[LinkMLValidationResult]:
            """Validate an excerpt that may come from any of several references.

            The excerpt passes if one reference holds it; curators cite every
            paper a statement rests on, and a quote comes from one of them.
            References are tried in order and the rest are not fetched once
            one passes. A reference with a skipped prefix vouches for nothing:
            the excerpt is skipped only if every reference is. The excerpt
            counts once, however many were tried.

            Args:
                excerpt: Supporting text to validate
                references: (reference ID, expected title) pairs, in data order
                path: Path in data structure

            Yields:
                One ValidationResult naming every reference, if none holds it
            """
            results = []
            skipped = []
            for reference_id, expected_title in references:
                result = self.validator.validate(
                    excerpt, reference_id, expected_title=expected_title, path=path
                )
                # A skipped prefix is valid only in that nothing was checked;
                # it is no evidence for the excerpt, so the others still decide.
                if result.skipped:
                    skipped.append(reference_id)
                    continue
                if result.is_valid:
                    self.snippets_checked += int(result.match_result is not None)
                    self.titles_checked += int(result.title_checked)
                    return
                results.append((reference_id, result))

            if not results:
                self.snippets_skipped += 1
                return

            if any(result.match_result is not None for _, result in results):
                self.snippets_checked += 1
            elif any(result.unavailable for _, result in results):
                self.snippets_unavailable += 1
            self.titles_checked += int(any(result.title_checked for _, result in results))

            # Severity is declared most severe first; take the most severe so
            # the outcome does not depend on the order references are listed.
            severity = min(
                (self._convert_severity(result.severity) for _, result in results),
                key=list(Severity).index,
            )
            details = "; ".join(
                f"{reference_id}: {result.message or 'validation failed'}"
                for reference_id, result in results
            )
            if skipped:
                details += f"; not checked (skipped prefix): {', '.join(skipped)}"
            yield LinkMLValidationResult(
                type="reference_validation",
                severity=severity,
                message=(
                    f"Supporting text not found in any of the {len(results)} "
                    f"cited references ({details})"
                ),
                instance={
                    "supporting_text": excerpt,
                    "reference_ids": [reference_id for reference_id, _ in results],
                },
                instantiates=path,
                context=[path] if path else [],
                source="ReferenceValidationPlugin",
            )

        def _unusable_reference(
            self, value: Any, path: str, excerpt_path: str
        ) -> LinkMLValidationResult:
            """Report a reference value from which no identifier can be read.

            Examples:
                >>> plugin = ReferenceValidationPlugin(config=ReferenceValidationConfig())
                >>> plugin._unusable_reference({"title": "T"}, "reference", "supporting_text").message
                "Reference at 'reference' has no usable identifier ({'title': 'T'}), so 'supporting_text' cannot be checked"
            """
            return LinkMLValidationResult(
                type="reference_validation",
                severity=Severity.ERROR,
                message=(
                    f"Reference at '{path}' has no usable identifier ({value!r}), "
                    f"so '{excerpt_path}' cannot be checked"
                ),
                instance={"reference": value},
                instantiates=path,
                context=[path, excerpt_path],
                source="ReferenceValidationPlugin",
            )

        def _validate_title(
            self,
            title: str,
            reference_id: str,
            path: str,
        ) -> Iterator[LinkMLValidationResult]:
            """Validate a title against a reference.

            Uses exact matching after normalization (case, whitespace, punctuation).

            Args:
                title: Expected title to validate
                reference_id: Reference identifier
                path: Path in data structure

            Yields:
                ValidationResult if validation fails
            """
            result = self.validator.validate_title(
                reference_id, expected_title=title, path=path
            )
            self.titles_checked += int(result.title_checked)

            if not result.is_valid:
                severity = self._convert_severity(result.severity)
                yield LinkMLValidationResult(
                    type="reference_validation",
                    severity=severity,
                    message=result.message or "Title validation failed",
                    instance={"title": title, "reference_id": reference_id},
                    instantiates=path,
                    context=[path] if path else [],
                    source="ReferenceValidationPlugin",
                )

        def post_process(self, context: ValidationContext) -> None:
            """Post-process hook called after validation.

            Args:
                context: Validation context

            Examples:
                >>> from linkml.validator.validation_context import ValidationContext
                >>> config = ReferenceValidationConfig()
                >>> plugin = ReferenceValidationPlugin(config=config)
                >>> # Would be called by LinkML validator
            """
            logger.info("ReferenceValidationPlugin validation complete")

else:

    class ReferenceValidationPlugin:  # type: ignore[no-redef]
        """Placeholder when `linkml` is not installed.

        This module is intentionally importable without LinkML installed (so plugin
        discovery / module scanning won't crash). Attempting to *use* this plugin
        without LinkML will fail fast.
        """

        def __init__(
            self,
            config: Optional[ReferenceValidationConfig] = None,
            cache_dir: Optional[str] = None,
        ):
            raise ImportError(
                "`linkml` is not installed; `ReferenceValidationPlugin` is unavailable."
            )
