"""First-person offscreen GUI journey: add a scanned PDF, click Convert, verify outputs."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest
from PySide6.QtCore import Qt, QThread, QTimer
from PySide6.QtTest import QTest

from source_doc_converter import main_window as main_window_module
from source_doc_converter.main_window import MainWindow

FIXTURES = Path("/tmp/sdc_fixture")
SCANNED = FIXTURES / "scanned.pdf"

pytestmark = pytest.mark.skipif(
    not SCANNED.is_file(), reason="scanned fixture missing at /tmp/sdc_fixture/scanned.pdf"
)


def test_user_converts_scanned_pdf_offscreen(qtbot, monkeypatch, tmp_path: Path) -> None:
    # Dialogues would block an unattended run; the assertions below cover the result.
    monkeypatch.setattr(main_window_module.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(main_window_module.QMessageBox, "warning", lambda *a, **k: None)

    uncaught: list[object] = []
    original_hook, original_thread_hook = sys.excepthook, threading.excepthook
    sys.excepthook = lambda kind, value, tb: uncaught.append(value)
    threading.excepthook = lambda args: uncaught.append(args.exc_value)
    try:
        window = MainWindow()
        qtbot.addWidget(window)
        window.show()

        output_directory = tmp_path / "out"
        window.set_output_directory(output_directory)
        window.add_paths([str(SCANNED)])
        window.searchable_pdf_checkbox.setChecked(True)
        window.markdown_checkbox.setChecked(False)
        window.json_checkbox.setChecked(False)

        assert window.pdf_paths == (SCANNED.resolve(),)
        assert window.process_button.isEnabled()

        observed: list[tuple[str, str]] = []

        def record() -> None:
            observed.append(
                (window.activity_label.text(), window.progress_bar.format())
            )

        sampler = QTimer()
        sampler.setInterval(50)
        sampler.timeout.connect(record)
        sampler.start()

        QTest.mouseClick(window.process_button, Qt.MouseButton.LeftButton)
        worker = window._worker
        assert worker is not None, "clicking Convert did not start a worker"
        stages: list[str] = []
        worker.stage_changed.connect(stages.append)
        assert window._processing is True

        qtbot.waitUntil(
            lambda: window._worker is None and window._thread is None and not window._processing,
            timeout=180_000,
        )
        sampler.stop()
        qtbot.wait(100)

        # Live progress: the activity line left its resting state and the worker
        # reported OCR stages while the conversion was in flight.
        activity_states = {state for state, _ in observed if not state.startswith("Activity: Ready")}
        assert activity_states, f"no live activity observed: {observed[:5]}"
        assert any("Running OCRmyPDF" in stage for stage in stages), stages
        assert any("OCR mode:" in stage for stage in stages), stages
        assert any("Processing" in state or "OCR" in state for state, _ in observed), observed

        # Completion cue and on-disk results.
        assert window.progress_bar.format().startswith("Completed"), window.progress_bar.format()
        searchable = output_directory / "scanned.searchable.pdf"
        manifest = output_directory / "casefile_index.json"
        assert searchable.is_file() and searchable.stat().st_size > 0
        assert manifest.is_file() and manifest.stat().st_size > 0

        payload = json.loads(manifest.read_text(encoding="utf-8"))
        assert payload["totals"]["sources"] == 1
        assert payload["totals"]["outputs"] == 1
        assert payload["sources"][0]["pages"] == 2
        assert payload["outputs"][0]["pages"] == 2
        assert payload["truncation"]["silent_truncation"] is False

        assert window._worker is None and window._thread is None
        assert [thread for thread in window.findChildren(QThread) if thread.isRunning()] == []
        assert uncaught == []
    finally:
        sys.excepthook = original_hook
        threading.excepthook = original_thread_hook
