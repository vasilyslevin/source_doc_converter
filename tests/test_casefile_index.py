import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from pypdf import PdfWriter

from source_doc_converter import ocr_worker
from source_doc_converter.casefile_index import (
    INDEX_FILENAME,
    build_casefile_index,
    write_casefile_index,
)
from source_doc_converter.ocr_pipeline import OcrResult
from source_doc_converter.ocr_worker import ProcessingWorker


def make_pdf(path: Path, pages: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    with path.open("wb") as handle:
        writer.write(handle)
    return path


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_manifest_records_two_outputs_with_hashes_and_page_counts(tmp_path: Path) -> None:
    source = make_pdf(tmp_path / "filing.pdf", 3)
    searchable = make_pdf(tmp_path / "out" / "filing.searchable.pdf", 3)
    markdown = tmp_path / "out" / "filing.md"
    markdown.write_text(
        "<!-- PDF_PAGE_BREAK -->\npage two\n<!-- PDF_PAGE_BREAK -->\npage three\n",
        encoding="utf-8",
    )

    index = build_casefile_index(
        [source],
        [searchable, markdown],
        tmp_path / "out",
        generated_at=datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc),
    )

    assert index["schema_version"] == 1
    assert index["generated_at"] == "2026-11-29T12:00:00+00:00"
    source_entry = index["sources"][0]
    assert source_entry["name"] == "filing.pdf"
    assert Path(source_entry["path"]).is_absolute()
    assert source_entry["bytes"] == source.stat().st_size
    assert source_entry["sha256"] == digest(source)
    assert source_entry["pages"] == 3
    assert source_entry["page_count_method"] == "pdf"

    outputs = {entry["name"]: entry for entry in index["outputs"]}
    assert set(outputs) == {"filing.searchable.pdf", "filing.md"}
    searchable_entry = outputs["filing.searchable.pdf"]
    assert searchable_entry["relative_path"] == "filing.searchable.pdf"
    assert searchable_entry["bytes"] == searchable.stat().st_size
    assert searchable_entry["sha256"] == digest(searchable)
    assert searchable_entry["pages"] == 3
    assert searchable_entry["format"] == "pdf"

    markdown_entry = outputs["filing.md"]
    assert markdown_entry["sha256"] == digest(markdown)
    assert markdown_entry["pages"] == 3
    assert markdown_entry["page_count_method"] == "markdown"
    assert markdown_entry["format"] == "markdown"

    assert index["totals"] == {
        "sources": 1,
        "outputs": 2,
        "pages": {"sources": 3, "outputs": 6},
    }
    assert index["truncation"]["mismatches"] == []
    assert index["truncation"]["silent_truncation"] is False


def test_manifest_flags_a_truncated_output(tmp_path: Path) -> None:
    source = make_pdf(tmp_path / "record.pdf", 4)
    complete = make_pdf(tmp_path / "out" / "record.searchable.pdf", 4)
    truncated_markdown = tmp_path / "out" / "record.md"
    truncated_markdown.write_text(
        "<!-- PDF_PAGE_BREAK -->\nonly two pages survived\n", encoding="utf-8"
    )

    index = write_casefile_index([source], [complete, truncated_markdown], tmp_path / "out")
    payload = json.loads((tmp_path / "out" / INDEX_FILENAME).read_text(encoding="utf-8"))

    assert payload["truncation"]["silent_truncation"] is True
    mismatch = payload["truncation"]["mismatches"][0]
    assert mismatch["output"] == "record.md"
    assert mismatch["source"] == "record.pdf"
    assert mismatch["source_pages"] == 4
    assert mismatch["output_pages"] == 2
    assert mismatch["missing_pages"] == 2
    assert mismatch["status"] == "truncated"
    assert index == tmp_path / "out" / INDEX_FILENAME


def test_manifest_reports_missing_sources_without_raising(tmp_path: Path) -> None:
    missing = tmp_path / "gone.pdf"
    output = make_pdf(tmp_path / "out" / "gone.searchable.pdf", 1)

    index = write_casefile_index([missing, Path("relative-missing.pdf")], [output], tmp_path / "out")

    payload = json.loads(index.read_text(encoding="utf-8"))
    entries = {entry["name"]: entry for entry in payload["sources"]}
    assert entries["gone.pdf"]["error"] == "file not found at index time"
    assert entries["gone.pdf"]["bytes"] is None
    assert entries["gone.pdf"]["sha256"] is None
    assert entries["gone.pdf"]["pages"] is None
    assert entries["relative-missing.pdf"]["error"] == "file not found at index time"
    assert payload["totals"]["sources"] == 2
    assert payload["truncation"]["unverified"][0]["reason"] == "page count unavailable"


def test_manifest_uses_explicit_output_source_mapping_for_shared_stems(
    tmp_path: Path,
) -> None:
    pdf_source = make_pdf(tmp_path / "memo.pdf", 1)
    docx_source = tmp_path / "memo.docx"
    docx_source.write_bytes(b"docx bytes")
    markdown = tmp_path / "out" / "memo.md"
    searchable = make_pdf(tmp_path / "out" / "memo.searchable.pdf", 1)
    markdown.write_text("memo body without page breaks\n", encoding="utf-8")

    index = build_casefile_index(
        [pdf_source, docx_source],
        [markdown, searchable],
        tmp_path / "out",
        page_count_overrides={docx_source: (1, "docx")},
        output_sources={markdown: docx_source, searchable: pdf_source},
    )

    sources = {entry["name"]: entry["source"] for entry in index["outputs"]}
    assert sources == {"memo.md": "memo.docx", "memo.searchable.pdf": "memo.pdf"}
    assert index["truncation"]["compared"] == 2
    assert index["truncation"]["unverified"] == []
    assert index["truncation"]["mismatches"] == []


def test_worker_writes_casefile_index_after_conversion(monkeypatch, tmp_path: Path) -> None:
    source = make_pdf(tmp_path / "filing.pdf", 2)
    output_directory = tmp_path / "out"
    searchable = output_directory / "filing.searchable.pdf"

    def fake_run_ocr(*args, **kwargs):
        make_pdf(searchable, 2)
        return OcrResult(source, searchable, ("ocrmypdf",), "", "")

    monkeypatch.setattr(ocr_worker, "run_ocr", fake_run_ocr)
    worker = ProcessingWorker(
        (source,),
        output_directory,
        create_searchable_pdf=True,
        create_markdown=False,
        create_json=False,
        executable="ocrmypdf",
    )

    worker.run()

    manifest = output_directory / INDEX_FILENAME
    assert manifest.is_file()
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    assert payload["sources"][0]["sha256"] == digest(source)
    assert payload["outputs"][0]["sha256"] == digest(searchable)
    assert payload["outputs"][0]["pages"] == 2
    assert payload["truncation"]["silent_truncation"] is False
