"""Custom source prefixes must use one disk cache key across fetchers."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from linkml_reference_validator.etl.reference_fetcher import ReferenceFetcher
from linkml_reference_validator.etl.sources.base import ReferenceSourceRegistry
from linkml_reference_validator.etl.sources.loader import register_custom_sources
from linkml_reference_validator.models import ReferenceValidationConfig


@pytest.fixture
def source_config(tmp_path, monkeypatch):
    """Serve synthetic reference text and count actual local HTTP requests."""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            body, content_type = {
                "/json/id": (
                    b'{"title":"Example","text":"Example reference text."}',
                    "application/json",
                ),
                "/html/id": (
                    b"<html><body><main>Example reference text.</main></body></html>",
                    "text/html",
                ),
                "/xml/id": (
                    b"<document><p>Example reference text.</p></document>",
                    "application/xml",
                ),
            }[self.path]
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        monkeypatch.setattr(
            ReferenceSourceRegistry, "_sources", list(ReferenceSourceRegistry._sources)
        )

        def configure(prefix, source_format):
            sources = tmp_path / "sources.yaml"
            base = f"http://127.0.0.1:{server.server_port}"
            fields = (
                '    fields: {title: "$.title", content: "$.text"}\n'
                if source_format == "json"
                else ""
            )
            sources.write_text(
                f"sources:\n  {prefix}:\n    format: {source_format}\n"
                f'    url_template: "{base}/{source_format}/{{id}}"\n{fields}',
                encoding="utf-8",
            )
            assert register_custom_sources(sources_file=sources) == 1
            return ReferenceValidationConfig(
                cache_dir=tmp_path / "cache", rate_limit_delay=0
            )

        try:
            yield configure, requests
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize(
    ("prefix", "source_format"),
    [
        ("abc", "json"),
        ("Abc", "json"),
        ("iso.3166", "json"),
        ("EXAMPLE_1", "json"),
        ("web", "html"),
        ("Web", "xml"),
    ],
)
def test_custom_source_reuses_disk_cache(source_config, prefix, source_format):
    configure, requests = source_config
    config = configure(prefix, source_format)
    reference_id = f"{prefix}:id"
    initial = ReferenceFetcher(config).fetch(reference_id)
    cached = ReferenceFetcher(config).fetch(reference_id)
    assert initial is not None and cached is not None
    assert "Example reference text." in cached.content
    assert requests == [f"/{source_format}/id"]
    assert (config.cache_dir / f"{prefix.upper()}_id.md").is_file()


def test_cached_legacy_source_spelling_is_reused(source_config):
    configure, requests = source_config
    config = configure("Abc", "json")
    fetcher = ReferenceFetcher(config)
    assert fetcher.fetch("ABC:id") is not None
    canonical = config.cache_dir / "ABC_id.md"
    legacy = config.cache_dir / "Abc_id.md"
    if canonical.is_file():
        legacy.write_text(
            canonical.read_text(encoding="utf-8").replace(
                "reference_id: ABC:id", "reference_id: Abc:id"
            ),
            encoding="utf-8",
        )
        canonical.unlink()
    assert legacy.is_file()
    assert ReferenceFetcher(config).fetch("ABC:id") is not None
    assert requests == ["/json/id"]


def test_legacy_file_for_a_different_reference_is_not_reused(source_config):
    configure, requests = source_config
    config = configure("Abc", "json")
    fetcher = ReferenceFetcher(config)
    assert fetcher.fetch("ABC:id") is not None
    canonical = config.cache_dir / "ABC_id.md"
    legacy = config.cache_dir / "Abc_id.md"
    legacy.write_text(
        canonical.read_text(encoding="utf-8")
        .replace("reference_id: ABC:id", "reference_id: Abc:different")
        .replace("Example reference text.", "Different reference text."),
        encoding="utf-8",
    )
    canonical.unlink()

    content = ReferenceFetcher(config).fetch("ABC:id")
    assert content is not None
    assert "Example reference text." in content.content
    assert requests == ["/json/id", "/json/id"]
