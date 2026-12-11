"""Convert, merge and compress documents for the Alat PDF page.

Nothing in here imports Qt: the page calls these functions from a worker thread,
so a three-minute LibreOffice handoff cannot stall the window.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

import pymupdf
from PIL import Image

from app.ai.ollama_service import windowless_console

MB = 1024 * 1024
MAX_FILE_BYTES = 50 * MB
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
OFFICE_SUFFIXES = {".docx", ".pptx"}
SUPPORTED_SUFFIXES = {".pdf", *IMAGE_SUFFIXES, *OFFICE_SUFFIXES}

IMAGE_DPI = 96
CONVERT_TIMEOUT_SECONDS = 180.0

MODE_MERGE = "merge"
MODE_EACH = "each"
MODES = (MODE_MERGE, MODE_EACH)

MIN_TARGET_MB = 0.5
MAX_TARGET_MB = 10.0
DEFAULT_TARGET_MB = 2.0

# (dpi_target, jpeg quality); a zero pair means "only tighten the container".
# Every rung starts from the original bytes so a document is never re-encoded
# on top of an earlier lossy pass.
COMPRESSION_RUNGS = ((0, 0), (150, 75), (120, 65), (96, 55), (72, 45))

SOFFICE_MISSING_MESSAGE = (
    "LibreOffice tidak ditemukan di komputer ini. Dokumen Word dan PowerPoint "
    "dikonversi lewat LibreOffice mode tanpa-antarmuka; pasang dari "
    "https://www.libreoffice.org/download lalu mulai ulang Nudo."
)


class PdfToolError(RuntimeError):
    """A failure the page can name without a traceback. `category` titles the dialog."""

    def __init__(self, message: str, category: str = "PDF") -> None:
        super().__init__(message)
        self.category = category


class JobCancelled(PdfToolError):
    def __init__(self) -> None:
        super().__init__("Pekerjaan dibatalkan.", category="Batal")


@dataclass(frozen=True)
class QueueItem:
    path: Path
    size_bytes: int
    error: str = ""

    @property
    def suffix(self) -> str:
        return self.path.suffix.lower()

    @property
    def needs_conversion(self) -> bool:
        return self.suffix != ".pdf"


@dataclass(frozen=True)
class JobResult:
    outputs: tuple[Path, ...]
    target_met: bool
    converted: int


ProgressFn = Callable[[int, int, str], None]
StopFn = Callable[[], bool]


def format_size(size_bytes: int) -> str:
    """The queue row's size text, in the shape the mockup writes it."""
    if size_bytes >= MB:
        return f"{size_bytes / MB:.1f} MB"
    if size_bytes >= 1024:
        return f"{round(size_bytes / 1024)} KB"
    return f"{size_bytes} B"


def inspect_paths(paths: Sequence[str | Path]) -> list[QueueItem]:
    """Sort every drop into usable rows plus rows the page should refuse."""
    items: list[QueueItem] = []
    office = [raw for raw in paths if Path(raw).suffix.lower() in OFFICE_SUFFIXES]
    # Asking once per drop keeps a folder of Word files from globbing Program
    # Files twenty times, and it is the answer the queue needs up front: an
    # Office file that cannot be converted should never reach the save dialog.
    soffice = find_soffice() if office else None
    for raw in paths:
        path = Path(raw)
        suffix = path.suffix.lower()
        if suffix not in SUPPORTED_SUFFIXES:
            items.append(
                QueueItem(path, 0, f"{path.name}: format {suffix or 'tanpa ekstensi'} tidak didukung.")
            )
            continue
        if not path.is_file():
            items.append(QueueItem(path, 0, f"{path.name}: file tidak ditemukan."))
            continue
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            items.append(
                QueueItem(
                    path,
                    size,
                    f"{path.name}: {format_size(size)} melewati batas {format_size(MAX_FILE_BYTES)} per file.",
                )
            )
            continue
        if suffix in OFFICE_SUFFIXES and soffice is None:
            items.append(QueueItem(path, size, f"{path.name}: butuh LibreOffice, yang belum terpasang."))
            continue
        items.append(QueueItem(path, size))
    return items


def find_soffice() -> str | None:
    """Locate soffice.exe, preferring a real install over whatever PATH resolves to."""
    for directory in (
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")),
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
    ):
        for candidate in directory.glob("LibreOffice*/program/soffice.exe"):
            if candidate.exists():
                return str(candidate)
    return shutil.which("soffice") or shutil.which("soffice.exe")


def convert_with_libreoffice(
    path: str | Path, out_dir: str | Path, soffice: str | None = None
) -> Path:
    """Hand one Office document to `soffice --headless --convert-to pdf`.

    The profile is a throwaway directory rather than his real one: LibreOffice
    refuses to start a second time while a profile is locked, and writing into
    his profile would change his settings for the rest of the desktop.
    """
    source = Path(path)
    exe = soffice or find_soffice()
    if not exe:
        raise PdfToolError(SOFFICE_MISSING_MESSAGE, category="LibreOffice")
    out_dir = Path(out_dir)
    profile = Path(tempfile.mkdtemp(prefix="nudo-lo-"))
    flags, startupinfo = windowless_console()
    try:
        result = subprocess.run(
            [
                exe,
                # One dash, not two: LibreOffice 26.8 does not recognise "--env:" as
                # an assignment, so the double-dashed form starts the office suite
                # with nothing to do and the conversion never returns.
                f"-env:UserInstallation={profile.as_uri()}",
                "--headless",
                "--norestore",
                "--invisible",
                "--convert-to",
                "pdf",
                "--outdir",
                str(out_dir),
                str(source),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=CONVERT_TIMEOUT_SECONDS,
            creationflags=flags,
            startupinfo=startupinfo,
        )
    except subprocess.TimeoutExpired:
        raise PdfToolError(
            f"Konversi {source.name} berhenti setelah {int(CONVERT_TIMEOUT_SECONDS)} detik.",
            category="LibreOffice",
        )
    except OSError as exc:
        raise PdfToolError(f"LibreOffice gagal berjalan: {exc}", category="LibreOffice")
    finally:
        shutil.rmtree(profile, ignore_errors=True)

    produced = out_dir / f"{source.stem}.pdf"
    if not produced.exists():
        detail = (result.stderr or result.stdout or "").strip()
        raise PdfToolError(
            f"LibreOffice tidak menghasilkan PDF untuk {source.name}."
            + (f" Pesan LibreOffice: {detail[-200:]}" if detail else ""),
            category="LibreOffice",
        )
    return produced


def image_to_pdf(path: str | Path) -> bytes:
    """Place one picture on a page sized to its own pixels.

    MuPDF copies a JPEG's own stream into the document instead of decoding it,
    so the picture survives the trip at its original quality; a PNG keeps its
    lossless flate stream the same way.
    """
    source = Path(path)
    with Image.open(source) as image:
        width_px, height_px = image.size
        dpi_x, dpi_y = image.info.get("dpi", (IMAGE_DPI, IMAGE_DPI))
    dpi_x = dpi_x or IMAGE_DPI
    dpi_y = dpi_y or dpi_x
    width_pt = min(max(width_px * 72.0 / dpi_x, 1.0), 14400.0)
    height_pt = min(max(height_px * 72.0 / dpi_y, 1.0), 14400.0)

    document = pymupdf.open()
    try:
        page = document.new_page(width=width_pt, height=height_pt)
        page.insert_image(page.rect, filename=str(source))
        return document.tobytes(deflate=True, garbage=3)
    finally:
        document.close()


def to_pdf(path: str | Path, soffice: str | None = None) -> bytes:
    """Return the PDF bytes for any supported input, converting only when needed."""
    source = Path(path)
    suffix = source.suffix.lower()
    if suffix == ".pdf":
        # Read the whole file once instead of handing MuPDF a handle, so a job
        # never leaves his document locked while the window is still open.
        try:
            document = pymupdf.open(stream=source.read_bytes(), filetype="pdf")
        except (pymupdf.FileDataError, pymupdf.FileNotFoundError) as exc:
            raise PdfToolError(f"{source.name} bukan PDF yang bisa dibaca.", category="PDF") from exc
        try:
            if document.needs_pass or document.is_encrypted:
                raise PdfToolError(
                    f"{source.name} terkunci kata sandi. Buka kuncinya lebih dulu.",
                    category="PDF",
                )
            if document.page_count == 0:
                raise PdfToolError(f"{source.name} tidak punya halaman.", category="PDF")
            return document.tobytes(deflate=True, garbage=3)
        finally:
            document.close()
    if suffix in IMAGE_SUFFIXES:
        return image_to_pdf(source)
    if suffix in OFFICE_SUFFIXES:
        with tempfile.TemporaryDirectory(prefix="nudo-pdf-") as workdir:
            produced = convert_with_libreoffice(source, workdir, soffice=soffice)
            return produced.read_bytes()
    raise PdfToolError(f"{source.name}: format {suffix} tidak didukung.", category="Format")


def merge(pdf_parts: Sequence[bytes]) -> bytes:
    """Glue converted documents together in queue order."""
    merged = pymupdf.open()
    try:
        for part in pdf_parts:
            source = pymupdf.open(stream=part, filetype="pdf")
            try:
                merged.insert_pdf(source)
            finally:
                source.close()
        if merged.page_count == 0:
            raise PdfToolError("Tidak ada halaman untuk digabung.", category="PDF")
        return merged.tobytes(deflate=True, garbage=3)
    finally:
        merged.close()


def compress_to_target(
    source: bytes, target_bytes: int, should_stop: StopFn | None = None
) -> tuple[bytes, bool]:
    """Shrink until the document fits the slider, and report whether it did.

    A rung that MuPDF refuses (an image format it will not rewrite) only skips
    that rung; the next one starts from the original bytes again.
    """
    if len(source) <= target_bytes:
        return source, True
    best = source
    for dpi_target, quality in COMPRESSION_RUNGS:
        if should_stop is not None and should_stop():
            raise JobCancelled
        try:
            document = pymupdf.open(stream=source, filetype="pdf")
            try:
                if dpi_target:
                    document.rewrite_images(dpi_target=dpi_target, quality=quality)
                candidate = document.tobytes(
                    garbage=4, deflate=True, deflate_images=True, deflate_fonts=True, clean=True
                )
            finally:
                document.close()
        except Exception:
            continue
        if len(candidate) < len(best):
            best = candidate
        if len(best) <= target_bytes:
            break
    return best, len(best) <= target_bytes


def _free_path(dest: Path) -> Path:
    """A write target that never replaces a file already sitting there."""
    if not dest.exists():
        return dest
    for attempt in range(1, 1000):
        candidate = dest.with_name(f"{dest.stem} ({attempt}){dest.suffix}")
        if not candidate.exists():
            return candidate
    raise PdfToolError(f"Terlalu banyak varian nama berkas di {dest.parent}.", category="Simpan")


def _clamp_target_mb(target_mb: float) -> float:
    return max(MIN_TARGET_MB, min(MAX_TARGET_MB, float(target_mb)))


def run_job(
    paths: Sequence[str | Path],
    mode: str,
    target_mb: float,
    output: str | Path,
    progress: ProgressFn | None = None,
    should_stop: StopFn | None = None,
    soffice: str | None = None,
) -> JobResult:
    """Convert, merge and compress the whole queue, writing one finished document.

    `output` is the destination file in merge mode and the destination folder in
    "convert each" mode; that is the shape the page's dialogs hand back.
    """
    queue = [Path(p) for p in paths]
    if not queue:
        raise PdfToolError("Antrean file masih kosong.", category="Antrean")
    if mode not in MODES:
        raise PdfToolError(f"Mode {mode!r} tidak dikenal.", category="Antrean")

    target = _clamp_target_mb(target_mb)
    target_bytes = int(target * MB)
    # Merge mode adds one step for the glue and one for the squeeze; per-file
    # mode squeezes each row, so every row owns two steps.
    total = len(queue) + 2 if mode == MODE_MERGE else len(queue) * 2
    done = 0

    def step(label: str) -> None:
        nonlocal done
        done += 1
        if progress is not None:
            progress(done, total, label)

    def check_stop() -> None:
        if should_stop is not None and should_stop():
            raise JobCancelled

    check_stop()
    parts: list[bytes] = []
    converted = 0
    for path in queue:
        if path.suffix.lower() != ".pdf":
            converted += 1
            step(f"Mengonversi {path.name}")
        else:
            step(f"Membaca {path.name}")
        parts.append(to_pdf(path, soffice=soffice))

    if mode == MODE_EACH:
        out_dir = Path(output)
        out_dir.mkdir(parents=True, exist_ok=True)
        outputs: list[Path] = []
        for path, part in zip(queue, parts):
            check_stop()
            step(f"Menekan ukuran {path.name}")
            data, _ = compress_to_target(part, target_bytes, should_stop=should_stop)
            dest = _free_path(out_dir / f"{path.stem}.pdf")
            dest.write_bytes(data)
            outputs.append(dest)
        return JobResult(tuple(outputs), True, converted)

    check_stop()
    step(f"Menggabung {len(parts)} dokumen")
    merged = merge(parts)

    check_stop()
    step(f"Menekan ukuran ke {target:g} MB")
    data, target_met = compress_to_target(merged, target_bytes, should_stop=should_stop)

    dest = Path(output)
    if dest.suffix.lower() != ".pdf":
        dest = dest.with_suffix(".pdf")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    outputs = (dest,)

    return JobResult(outputs, target_met, converted)
