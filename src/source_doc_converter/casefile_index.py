"""Casefile index manifest written beside conversion outputs.

Records source and output identity (name, path, size, SHA-256, page count) and a
truncation audit comparing source and output page counts per file. Importable
without Qt so headless tooling can reuse it.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path

SCHEMA_VERSION = 1
INDEX_FILENAME = "casefile_index.json"
MARKDOWN_PAGE_BREAK = "<!-- PDF_PAGE_BREAK -->"

LOG = logging.getLogger(__name__)

FORMATS = {".pdf": "pdf", ".md": "markdown", ".json": "json"}
PAGE_COUNT_METHODS = {
    "pdf": "pypdf.PdfReader page length",
    "markdown": f"count of '{MARKDOWN_PAGE_BREAK}' markers + 1",
    "json": "length of the Docling pages array",
    "docling": "docling conversion result page count",
    "docx": "Docling Markdown page-break markers (DOCX has no fixed pagination)",
    "unavailable": "no page count available",
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def output_format(path: Path) -> str:
    return FORMATS.get(path.suffix.lower(), "other")


def page_count(path: Path) -> tuple[int | None, str]:
    """Return (pages, method) for a converted output; never raises."""
    fmt = output_format(path)
    try:
        if fmt == "pdf":
            from pypdf import PdfReader

            return len(PdfReader(str(path)).pages), "pdf"
        text = path.read_text(encoding="utf-8", errors="replace")
        if fmt == "markdown":
            return text.count(MARKDOWN_PAGE_BREAK) + 1, "markdown"
        if fmt == "json":
            pages = json.loads(text).get("pages")
            if isinstance(pages, list) and pages:
                return len(pages), "json"
    except Exception:  # a reader outage is reported as unavailable, never raised
        LOG.debug("page count unavailable for %s", path, exc_info=True)
    return None, "unavailable"


def _entry(path: Path, output_directory: Path | None = None) -> dict:
    exists = path.is_file()
    pages, method = page_count(path) if exists else (None, "unavailable")
    entry = {
        "name": path.name,
        "bytes": path.stat().st_size if exists else None,
        "sha256": sha256_file(path) if exists else None,
        "pages": pages,
        "page_count_method": method,
        "format": output_format(path),
        "error": None if exists else "file not found at index time",
    }
    if output_directory is not None:
        entry["relative_path"] = (
            str(path.relative_to(output_directory))
            if path.is_relative_to(output_directory)
            else path.name
        )
    return entry


def _matching_source(name: str, sources: list[dict]) -> dict | None:
    for item in sources:
        if name == item["name"] or name.startswith(item["name"] + "."):
            return item
    candidates = [
        item for item in sources if name.startswith(Path(item["name"]).stem + ".")
    ]
    return candidates[0] if len(candidates) == 1 else None


def _truncation(
    outputs: list[dict], sources: list[dict], explicit: dict[str, str] | None = None
) -> dict:
    mismatches: list[dict] = []
    unverified: list[dict] = []
    by_name = {entry["name"]: entry for entry in sources}
    explicit = explicit or {}
    for output in outputs:
        source = by_name.get(explicit.get(output["name"], "")) or _matching_source(
            output["name"], sources
        )
        output["source"] = source["name"] if source else None
        if source is None or source["pages"] is None or output["pages"] is None:
            unverified.append(
                {
                    "output": output["name"],
                    "reason": (
                        "no matching source" if source is None else "page count unavailable"
                    ),
                }
            )
        elif output["pages"] != source["pages"]:
            source_pages, output_pages = source["pages"], output["pages"]
            mismatches.append(
                {
                    "output": output["name"],
                    "source": source["name"],
                    "source_pages": source_pages,
                    "output_pages": output_pages,
                    "missing_pages": max(0, source_pages - output_pages),
                    "status": "truncated" if output_pages < source_pages else "extra_pages",
                }
            )
    return {
        "compared": len(outputs) - len(unverified),
        "mismatches": mismatches,
        "unverified": unverified,
        "silent_truncation": any(m["output_pages"] < m["source_pages"] for m in mismatches),
    }


def build_casefile_index(
    sources: Iterable[Path],
    outputs: Iterable[Path],
    output_directory: Path,
    *,
    page_count_overrides: Mapping[Path, tuple[int | None, str]] | None = None,
    output_sources: Mapping[Path, Path] | None = None,
    generated_at: datetime | None = None,
) -> dict:
    overrides = dict(page_count_overrides or {})
    explicit = {Path(out).name: Path(src).name for out, src in (output_sources or {}).items()}
    destination = Path(output_directory).resolve()
    source_entries = []
    for item in sources:
        path = Path(item)
        entry = _entry(path)
        entry["path"] = str(path.resolve() if path.exists() else path)
        override = overrides.get(path) or overrides.get(path.resolve())
        if override is not None:
            entry["pages"], entry["page_count_method"] = override
        source_entries.append(entry)
    output_entries = [_entry(Path(item), destination) for item in outputs]
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": (generated_at or datetime.now(UTC)).isoformat(),
        "page_count_method": PAGE_COUNT_METHODS,
        "sources": source_entries,
        "outputs": output_entries,
        "totals": {
            "sources": len(source_entries),
            "outputs": len(output_entries),
            "pages": {
                "sources": sum(entry["pages"] or 0 for entry in source_entries),
                "outputs": sum(entry["pages"] or 0 for entry in output_entries),
            },
        },
        "truncation": _truncation(output_entries, source_entries, explicit),
    }


def write_casefile_index(
    sources: Iterable[Path],
    outputs: Iterable[Path],
    output_directory: Path,
    *,
    page_count_overrides: Mapping[Path, tuple[int | None, str]] | None = None,
    output_sources: Mapping[Path, Path] | None = None,
    generated_at: datetime | None = None,
) -> Path:
    destination_directory = Path(output_directory).resolve()
    destination_directory.mkdir(parents=True, exist_ok=True)
    index = build_casefile_index(
        sources,
        outputs,
        destination_directory,
        page_count_overrides=page_count_overrides,
        output_sources=output_sources,
        generated_at=generated_at,
    )
    destination = destination_directory / INDEX_FILENAME
    destination.write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return destination
