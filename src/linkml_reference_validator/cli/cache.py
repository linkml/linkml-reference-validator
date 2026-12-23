"""Cache subcommands for linkml-reference-validator."""

import json
import logging
import tarfile
from pathlib import Path
from typing import Iterable, Optional

import requests  # type: ignore
import typer
from typing_extensions import Annotated

from linkml_reference_validator.etl.reference_fetcher import ReferenceFetcher
from linkml_reference_validator.etl.csl_export import (
    export_identity,
    reference_to_csl_json,
)
from linkml_reference_validator.etl.fulltext.base import FullTextProviderRegistry
from linkml_reference_validator.etl.fulltext.bookshelf import LITARCH_URL, download_book
from linkml_reference_validator.models import ReferenceContent
from linkml_reference_validator.signed_excerpts import (
    expand_globs,
    find_cited_reference_ids,
)
from .shared import (
    CacheDirOption,
    VerboseOption,
    ForceOption,
    ConfigFileOption,
    setup_logging,
    load_validation_config,
)

logger = logging.getLogger(__name__)
MAX_CONSECUTIVE_PROVIDER_ERRORS = 3

# Option for showing file content
ContentOption = Annotated[
    bool,
    typer.Option(
        "--content",
        help="Show file content instead of just the path",
    ),
]

# Option for bypassing cache
NoCacheOption = Annotated[
    bool,
    typer.Option(
        "--no-cache",
        help="Bypass disk cache and fetch fresh from source",
    ),
]

# Create the cache subcommand group
cache_app = typer.Typer(
    help="Manage reference cache",
    no_args_is_help=True,
)

ProviderOption = Annotated[
    str,
    typer.Option(
        "--provider",
        help="Registered full-text provider to use (for example: zotero)",
    ),
]

DryRunOption = Annotated[
    bool,
    typer.Option(
        "--dry-run/--apply",
        help="Report matches without changing cache files, or apply usable matches",
    ),
]

PrivateCacheDirOption = Annotated[
    Optional[Path],
    typer.Option(
        "--private-cache-dir",
        help=(
            "Destination for private full text. Defaults outside the project to "
            "~/.cache/linkml-reference-validator/private"
        ),
    ),
]

ExportOutputOption = Annotated[
    Path,
    typer.Option(
        "--output",
        "-o",
        help="Destination CSL JSON file for Zotero import",
    ),
]

ExportFormatOption = Annotated[
    str,
    typer.Option(
        "--format",
        help="Bibliographic export format (currently: csl-json)",
    ),
]

NeedsFullTextOption = Annotated[
    bool,
    typer.Option(
        "--needs-full-text/--all",
        help="Export only records needing full text, or all publication records",
    ),
]

ExportForceOption = Annotated[
    bool,
    typer.Option(
        "--force",
        "-f",
        help="Replace the output file if it already exists",
    ),
]


@cache_app.command(name="reference")
def reference_command(
    reference_id: Annotated[str, typer.Argument(help="Reference ID (e.g., PMID:12345678 or DOI:10.1234/example)")],
    config_file: ConfigFileOption = None,
    cache_dir: CacheDirOption = None,
    force: ForceOption = False,
    verbose: VerboseOption = False,
):
    """Cache a reference for offline use.

    Downloads and caches the full text of a reference for offline validation.
    Useful for pre-populating the cache or ensuring a reference is available.

    Exits zero when the cache holds a current entry for the reference afterwards,
    and non-zero when it does not - including when the reference could not be
    re-fetched and only an out-of-date entry could be served, so a script gating
    on the exit status does not treat that as cached.

    Examples:

        linkml-reference-validator cache reference PMID:12345678

        linkml-reference-validator cache reference PMID:12345678 --force --verbose

        linkml-reference-validator cache reference DOI:10.1038/nature12373
    """
    setup_logging(verbose)

    config = load_validation_config(config_file)
    if cache_dir:
        config.cache_dir = cache_dir

    fetcher = ReferenceFetcher(config)

    typer.echo(f"Fetching {reference_id}...")

    # Report what the cache holds, not a local full text overlaid on it.
    outcome = fetcher.fetch_with_provenance(
        reference_id, force_refresh=force, use_local_full_text=False
    )

    # What this command promises is that the cache holds a current entry
    # afterwards - not that it downloaded one, since an entry the current
    # extractor already wrote needs no download. Two paths leave that promise
    # unmet, and the message has to be true of both: the reference could not be
    # re-fetched and an out-of-date entry was served instead, or it was
    # re-fetched and the result was refused for holding less full text than the
    # entry already cached. Either way the write was skipped, so what is
    # reported is that, rather than a guess at which path ran. Reporting success
    # would take a script that gates on the exit status green through an outage.
    if outcome.served_stale:
        typer.echo(
            f"Failed to cache {reference_id}: it could not be re-fetched, or the "
            "refresh came back with no full text where the cache holds some. "
            "Either way no entry was written, so the cache still holds no current "
            "entry for it. Re-run when the source serves full text again. "
            "(--force replaces cached text with whatever a refresh returns, so it "
            "resolves the second case and not the first: with the source "
            "unreachable there is nothing to put in its place.)",
            err=True,
        )
        raise typer.Exit(1)

    reference = outcome.content

    if reference and reference.reference_id.startswith("file:") and not config.cache_local_files:
        typer.echo(
            f"Read {reference_id}, but did not cache it: file: references are "
            "not cached unless cache_local_files is set."
        )
        raise typer.Exit(0)
    if reference:
        typer.echo(f"Successfully cached {reference_id}")
        typer.echo(f"  Title: {reference.title}")
        if reference.authors:
            typer.echo(f"  Authors: {', '.join(reference.authors[:3])}")
        typer.echo(f"  Content type: {reference.content_type}")
        if reference.content:
            typer.echo(f"  Content length: {len(reference.content)} characters")
        raise typer.Exit(0)
    else:
        typer.echo(f"Failed to fetch {reference_id}", err=True)
        raise typer.Exit(1)


@cache_app.command(name="lookup")
def lookup_command(
    reference_id: Annotated[str, typer.Argument(help="Reference ID (e.g., PMID:12345678)")],
    config_file: ConfigFileOption = None,
    cache_dir: CacheDirOption = None,
    content: ContentOption = False,
    no_cache: NoCacheOption = False,
    verbose: VerboseOption = False,
):
    """Look up a cached reference and return its file path.

    Returns the path to the frontmatter file for the given reference ID.
    Use --content to display the file contents instead of just the path.
    Use --no-cache to bypass the disk cache and fetch fresh from the source.

    Examples:

        linkml-reference-validator cache lookup PMID:12345678

        linkml-reference-validator cache lookup PMID:12345678 --content

        linkml-reference-validator cache lookup PMID:12345678 --no-cache
    """
    setup_logging(verbose)

    config = load_validation_config(config_file)
    if cache_dir:
        config.cache_dir = cache_dir

    fetcher = ReferenceFetcher(config)

    # Get the cache path for this reference
    normalized_id = fetcher.normalize_reference_id(reference_id)
    cache_path = fetcher.find_cache_file(normalized_id)

    if no_cache:
        # Fetch fresh from source
        reference = fetcher.fetch(reference_id, force_refresh=True)
        if not reference:
            typer.echo(f"Reference {reference_id} not found or could not be fetched", err=True)
            raise typer.Exit(1)
        # Re-get cache path after fetch (in case it was normalized differently)
        cache_path = fetcher.get_cache_path(reference.reference_id)

    if not cache_path.exists():
        typer.echo(f"Reference {reference_id} is not cached", err=True)
        raise typer.Exit(1)

    if content:
        typer.echo(cache_path.read_text(encoding="utf-8"))
    else:
        typer.echo(str(cache_path.absolute()))


@cache_app.command(name="enrich")
def enrich_command(
    provider: ProviderOption = "zotero",
    config_file: ConfigFileOption = None,
    cache_dir: CacheDirOption = None,
    private_cache_dir: PrivateCacheDirOption = None,
    zotero_dir: Annotated[
        Optional[Path],
        typer.Option(
            "--zotero-dir",
            envvar="ZOTERO_DIR",
            help=(
                "Local Zotero data directory (e.g. ~/Zotero) containing zotero.sqlite "
                "and storage/. Reads Zotero directly without needing Zotero's HTTP API."
            ),
        ),
    ] = None,
    reference: Annotated[
        Optional[list[str]],
        typer.Option(
            "--reference",
            "-r",
            help="Only enrich this reference ID (repeatable)",
        ),
    ] = None,
    referenced_in: Annotated[
        Optional[list[str]],
        typer.Option(
            "--referenced-in",
            help="Glob of data files; only enrich cached references cited there (repeatable)",
        ),
    ] = None,
    dry_run: DryRunOption = True,
    verbose: VerboseOption = False,
):
    """Inventory or enrich cached references from one full-text provider.

    Dry-run is the default and never changes cache files. Use ``--apply`` only
    after reviewing matches; private full text may be copyrighted and should not
    be committed or shared.

    Examples:

        linkml-reference-validator cache enrich --provider zotero --dry-run

        linkml-reference-validator cache enrich --provider zotero --apply

        linkml-reference-validator cache enrich --provider zotero \\
            --zotero-dir ~/Zotero --referenced-in 'kb/disorders/MyDisease.yaml' --apply
    """
    setup_logging(verbose)

    if FullTextProviderRegistry.get(provider) is None:
        typer.echo(f"Unknown full-text provider: {provider}", err=True)
        raise typer.Exit(2)

    config = load_validation_config(config_file)
    if cache_dir:
        config.cache_dir = cache_dir
    if private_cache_dir:
        config.private_cache_dir = private_cache_dir
    if zotero_dir:
        config.zotero_dir = zotero_dir
    fetcher = ReferenceFetcher(config)

    cached_refs: Iterable[ReferenceContent] = fetcher.iter_cached_references()
    if reference or referenced_in:
        all_cached = list(cached_refs)

        def _id_key(ref_id: str) -> str:
            norm = fetcher.normalize_reference_id(ref_id)
            return norm.casefold() if norm.upper().startswith("DOI:") else norm

        cached_keys = {_id_key(r.reference_id) for r in all_cached}
        wanted_keys: set[str] = set()
        for req in reference or []:
            key = _id_key(req)
            wanted_keys.add(key)
            if key not in cached_keys:
                typer.echo(
                    f"Warning: requested reference not found in cache: {req}",
                    err=True,
                )
        if referenced_in:
            try:
                paths = expand_globs(referenced_in, Path("."))
            except ValueError as err:
                typer.echo(str(err), err=True)
                raise typer.Exit(2)
            cited = find_cited_reference_ids(
                (r.reference_id for r in all_cached), paths
            )
            wanted_keys.update(_id_key(r) for r in cited)
        cached_refs = [
            r for r in all_cached if _id_key(r.reference_id) in wanted_keys
        ]

    found = 0
    applied = 0
    errors = 0
    scanned = 0
    consecutive_errors = 0
    for ref_item in cached_refs:
        scanned += 1
        if not fetcher.needs_full_text(ref_item):
            typer.echo(f"{ref_item.reference_id}\talready_full_text\t-")
            continue
        try:  # provider is an external-system boundary
            location = fetcher.locate_full_text(ref_item, provider)
        except Exception as exc:
            errors += 1
            consecutive_errors += 1
            typer.echo(f"{ref_item.reference_id}\terror\t{exc}")
            if consecutive_errors >= MAX_CONSECUTIVE_PROVIDER_ERRORS:
                typer.echo(
                    "Stopping after "
                    f"{MAX_CONSECUTIVE_PROVIDER_ERRORS} consecutive provider errors; "
                    "check that the provider is available.",
                    err=True,
                )
                break
            continue

        consecutive_errors = 0

        if location is None:
            typer.echo(f"{ref_item.reference_id}\tnot_found\t-")
            continue

        if location.declined:
            # Reported as its own outcome, not as a find and not as an absence.
            # A declined location carries no url and no text, so counting it
            # would inflate `Found:` by exactly the references the provider
            # refused -- and this command's whole output is an inventory.
            typer.echo(f"{ref_item.reference_id}\tdeclined\t{location.declined}")
            continue

        found += 1
        source = f"{location.provider or provider}:{location.source_item_id or '-'}"
        if dry_run:
            typer.echo(f"{ref_item.reference_id}\tfound\t{source}")
            continue

        was_applied, declined = fetcher.try_full_text_location(
            ref_item, location, provider, private=True
        )
        if was_applied:
            applied += 1
            typer.echo(f"{ref_item.reference_id}\tapplied\t{source}")
        elif declined:
            typer.echo(f"{ref_item.reference_id}\tdeclined\t{declined}")
        else:
            typer.echo(f"{ref_item.reference_id}\tunusable\t{source}")

    typer.echo(f"Scanned: {scanned}")
    typer.echo(f"Found: {found}")
    if not dry_run:
        typer.echo(f"Applied: {applied}")
        typer.echo(f"Private cache: {config.private_cache_dir.expanduser()}")
    if errors:
        typer.echo(f"Errors: {errors}", err=True)
        raise typer.Exit(1)


@cache_app.command(name="bookshelf-download")
def bookshelf_download_command(
    accession: Annotated[
        str,
        typer.Argument(help="NBK accession of the book, e.g. NBK1116 for GeneReviews"),
    ],
    archive_dir: Annotated[
        Optional[Path],
        typer.Option(
            "--archive-dir",
            help="Where to unpack the book (default: bookshelf_archive_dir from config)",
        ),
    ] = None,
    mirror: Annotated[
        str,
        typer.Option("--mirror", help="Base URL of the litarch archive"),
    ] = LITARCH_URL,
    config_file: ConfigFileOption = None,
    verbose: VerboseOption = False,
):
    """Download an NCBI Bookshelf book so its chapters get full text.

    Fetches the book's tarball from NCBI's litarch archive and keeps only the
    chapter XML. GeneReviews (NBK1116) is a 640 MB download that unpacks to a
    fraction of that. Point ``bookshelf_archive_dir`` at the same directory,
    then re-fetch cited chapters with ``cache reference PMID:... --force``.

    The archive is only read when a chapter is cached. Validation reads the
    cached reference, so a committed cache needs no archive and no download.

    Examples:

        linkml-reference-validator cache bookshelf-download NBK1116 --archive-dir bookshelf
    """
    setup_logging(verbose)
    config = load_validation_config(config_file)
    target = archive_dir or config.bookshelf_archive_dir
    if target is None:
        typer.echo(
            "No archive directory: pass --archive-dir or set bookshelf_archive_dir "
            "in the config file.",
            err=True,
        )
        raise typer.Exit(2)

    try:  # external system boundary: the download and the mirror's file list
        book_dir = download_book(accession, target, config, mirror=mirror)
    except (ValueError, requests.RequestException, tarfile.TarError) as exc:
        typer.echo(f"Could not download {accession}: {exc}", err=True)
        raise typer.Exit(1)

    chapters = sum(1 for _ in book_dir.glob("*.nxml"))
    typer.echo(f"Unpacked {chapters} chapter{'s' if chapters != 1 else ''} into {book_dir}")


@cache_app.command(name="export")
def export_command(
    output: ExportOutputOption,
    export_format: ExportFormatOption = "csl-json",
    needs_full_text: NeedsFullTextOption = True,
    config_file: ConfigFileOption = None,
    cache_dir: CacheDirOption = None,
    force: ExportForceOption = False,
    verbose: VerboseOption = False,
):
    """Export public bibliographic metadata for import into Zotero.

    The export is an allowlisted CSL JSON projection. It never contains cached
    article text, excerpts, PDFs, local paths, or private-cache data. By default,
    only DOI/PMID records that still need full text are included.
    """
    setup_logging(verbose)

    if export_format != "csl-json":
        typer.echo(f"Unsupported export format: {export_format}", err=True)
        raise typer.Exit(2)
    if output.exists() and not force:
        typer.echo(
            f"Output already exists: {output}. Use --force to replace it.",
            err=True,
        )
        raise typer.Exit(2)

    config = load_validation_config(config_file)
    if cache_dir:
        config.cache_dir = cache_dir
    fetcher = ReferenceFetcher(config)
    records: list[dict[str, object]] = []
    seen: set[str] = set()
    duplicates = 0
    skipped_full_text = 0
    skipped_identifier = 0
    scanned = 0
    for reference in fetcher.iter_cached_references():
        scanned += 1
        if needs_full_text and not fetcher.needs_full_text(reference):
            skipped_full_text += 1
            continue
        identity = export_identity(reference)
        if identity is None:
            skipped_identifier += 1
            continue
        if identity in seen:
            duplicates += 1
            continue
        record = reference_to_csl_json(reference)
        if record is None:
            skipped_identifier += 1
            continue
        seen.add(identity)
        records.append(record)

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(records, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    typer.echo(f"Scanned: {scanned}")
    typer.echo(f"Exported: {len(records)}")
    typer.echo(f"Duplicates: {duplicates}")
    typer.echo(f"Skipped with full text: {skipped_full_text}")
    typer.echo(f"Skipped without DOI/PMID: {skipped_identifier}")
    typer.echo(f"Output: {output}")
