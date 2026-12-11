"""The thread that runs PDF jobs so the window stays responsive."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

from app.pdf_tools import service


class PdfJobWorker(QThread):
    """Convert, merge and compress a queue outside the UI thread.

    Interruption is wired to `should_stop`, so a window closing mid-job drops the
    thread on its own terms instead of killing it while MuPDF still holds memory.
    """

    progress = pyqtSignal(int, int, str)
    finished_result = pyqtSignal(object, str, str)

    def __init__(
        self,
        paths: list[str | Path],
        mode: str,
        target_mb: float,
        output: str | Path,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.paths = [Path(path) for path in paths]
        self.mode = mode
        self.target_mb = target_mb
        self.output = Path(output)

    def run(self) -> None:
        try:
            result = service.run_job(
                self.paths,
                self.mode,
                self.target_mb,
                self.output,
                progress=lambda done, total, label: self.progress.emit(done, total, label),
                should_stop=self.isInterruptionRequested,
            )
            self.finished_result.emit(result, "", "")
        except service.PdfToolError as error:
            self.finished_result.emit(None, str(error), error.category)
        except Exception as error:
            self.finished_result.emit(None, f"{type(error).__name__}: dokumen gagal diproses.", "PDF")
