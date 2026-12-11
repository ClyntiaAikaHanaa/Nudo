"""The Alat PDF backend: validation, conversion, merge order and the size target.

Every file here is built inside ``tmp_path``; the suite must never open a document
that belongs to the developer.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pymupdf
import pytest
from PIL import Image, ImageDraw

from app.pdf_tools import service


def make_pdf(path: Path, lines: int = 3, pages: int = 1) -> Path:
    document = pymupdf.open()
    for page_index in range(pages):
        page = document.new_page(width=595, height=842)
        page.insert_text((72, 120), f"{path.stem} halaman {page_index}: " + "x" * lines)
    path.write_bytes(document.tobytes(garbage=3, deflate=True))
    document.close()
    return path


def make_photo(path: Path, suffix: str = ".jpg", width: int = 900, height: int = 700) -> Path:
    """A drawing busy enough that recompressing it is a real decision, not a no-op."""
    image = Image.new("RGB", (width, height), "#101018")
    draw = ImageDraw.Draw(image)
    for step in range(0, width, 5):
        draw.line([(step, 0), (min(width - 1, step + 180), height - 1)], fill=(step % 255, 40, 255 - step % 255))
    for band in range(0, height, 60):
        draw.rectangle([0, band, width - 1, band + 40], outline=(250 - band % 200, band % 255, 60))
    image.save(path, quality=96)
    return path


# --- the queue's rules ---------------------------------------------------------


def test_inspect_paths_accepts_supported_and_refuses_the_rest(tmp_path):
    good = make_pdf(tmp_path / "cover.pdf")
    photo = make_photo(tmp_path / "shot.png", ".png")
    weird = tmp_path / "notes.txt"
    weird.write_text("bukan dokumen", encoding="utf-8")
    missing = tmp_path / "hilang.docx"

    items = service.inspect_paths([good, photo, weird, missing])

    assert [item.error for item in items[:2]] == ["", ""]
    assert "tidak didukung" in items[2].error
    assert "tidak ditemukan" in items[3].error
    assert items[0].needs_conversion is False
    assert items[1].needs_conversion is True


def test_oversized_file_is_refused_with_its_size(tmp_path, monkeypatch):
    # The real ceiling is 50 MB; shrinking it here keeps the test off the disk.
    monkeypatch.setattr(service, "MAX_FILE_BYTES", 1024 * 1024)
    huge = tmp_path / "big.pdf"
    huge.write_bytes(b"%PDF-1.4\n" + b"0" * (2 * 1024 * 1024))

    item = service.inspect_paths([huge])[0]

    assert item.size_bytes == huge.stat().st_size
    assert "melewati batas" in item.error
    assert "1.0 MB" in item.error


def test_format_size_reads_the_way_the_mockup_writes_it():
    assert service.format_size(int(1.2 * service.MB)) == "1.2 MB"
    assert service.format_size(850 * 1024) == "850 KB"
    assert service.format_size(512) == "512 B"


# --- conversion ----------------------------------------------------------------


def test_image_lands_on_a_page_without_being_re_encoded(tmp_path):
    photo = make_photo(tmp_path / "scan.jpg")

    data = service.image_to_pdf(photo)
    document = pymupdf.open(stream=data, filetype="pdf")

    assert document.page_count == 1
    # DCTDecode means the JPEG bytes travelled intact; FlateDecode would mean a
    # second lossy pass on top of the file he already compressed.
    xref = document.get_page_images(0)[0][0]
    assert document.xref_get_key(xref, "Filter")[1] == "/DCTDecode"
    document.close()


def test_office_conversion_reports_a_missing_libreoffice(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "find_soffice", lambda: None)
    docx = tmp_path / "makalah.docx"
    docx.write_bytes(b"not really a docx")

    with pytest.raises(service.PdfToolError) as caught:
        service.to_pdf(docx)

    assert caught.value.category == "LibreOffice"
    assert "LibreOffice" in str(caught.value)


def test_queue_refuses_office_files_while_libreoffice_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "find_soffice", lambda: None)
    docx = tmp_path / "makalah.docx"
    docx.write_bytes(b"not really a docx")
    pdf = make_pdf(tmp_path / "bab1.pdf")

    items = service.inspect_paths([docx, pdf])

    assert items[0].error.startswith("makalah.docx: butuh LibreOffice")
    assert items[1].error == ""


def test_queue_accepts_office_files_once_libreoffice_is_found(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "find_soffice", lambda: r"C:\Program Files\LibreOffice\program\soffice.exe")
    docx = tmp_path / "makalah.docx"
    docx.write_bytes(b"not really a docx")

    assert service.inspect_paths([docx])[0].error == ""


def test_libreoffice_gets_its_throwaway_profile_with_one_dash(tmp_path, monkeypatch):
    """Two dashes are not an assignment: LibreOffice 26.8 opens no profile, converts
    nothing and never exits, so every Office job dies on the 180 second timeout."""
    docx = tmp_path / "makalah.docx"
    docx.write_bytes(b"not really a docx")
    out_dir = tmp_path / "keluar"
    out_dir.mkdir()
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        (out_dir / "makalah.pdf").write_bytes(b"%PDF-1.4 stub")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(service.subprocess, "run", fake_run)
    monkeypatch.setattr(service, "find_soffice", lambda: r"C:\Program Files\LibreOffice\program\soffice.exe")

    produced = service.convert_with_libreoffice(docx, out_dir)

    profile_flags = [arg for arg in calls[0] if arg.startswith("-env:UserInstallation=")]
    assert len(profile_flags) == 1
    assert not any(arg.startswith("--env:") for arg in calls[0])
    assert produced == out_dir / "makalah.pdf"


def test_encrypted_pdf_is_named_not_merged(tmp_path):
    source = tmp_path / "rahasia.pdf"
    document = pymupdf.open()
    document.new_page()
    document.save(str(source), encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="kunci", owner_pw="kunci")
    document.close()

    with pytest.raises(service.PdfToolError) as caught:
        service.to_pdf(source)

    assert "kata sandi" in str(caught.value)


def test_corrupt_pdf_says_so(tmp_path):
    broken = tmp_path / "rusak.pdf"
    broken.write_bytes(b"ini bukan pdf sama sekali")

    with pytest.raises(service.PdfToolError) as caught:
        service.to_pdf(broken)

    assert "bukan PDF" in str(caught.value)


# --- merge and compression -----------------------------------------------------


def test_merge_keeps_queue_order(tmp_path):
    first = service.to_pdf(make_pdf(tmp_path / "a.pdf", pages=2))
    second = service.to_pdf(make_pdf(tmp_path / "b.pdf", pages=1))

    merged = pymupdf.open(stream=service.merge([first, second]), filetype="pdf")

    assert merged.page_count == 3
    assert "a halaman 0" in merged[0].get_text()
    assert "b halaman 0" in merged[2].get_text()
    merged.close()


def test_compress_leaves_a_small_enough_document_alone():
    document = pymupdf.open()
    document.new_page()
    tiny = document.tobytes(garbage=3, deflate=True)
    document.close()

    data, met = service.compress_to_target(tiny, 10 * service.MB)

    assert met is True
    assert data == tiny


def test_compress_reaches_the_slider_target(tmp_path):
    photo = make_photo(tmp_path / "big.jpg", width=1400, height=1000)
    source = service.to_pdf(photo)
    target = service.MB

    assert len(source) > target

    data, met = service.compress_to_target(source, target)

    assert met is True
    assert len(data) <= target


def test_compress_admits_when_the_target_is_unreachable(tmp_path):
    source = service.to_pdf(make_photo(tmp_path / "p.jpg", width=1200, height=900))

    data, met = service.compress_to_target(source, 4096)

    assert met is False
    assert len(data) < len(source)


# --- the whole job -------------------------------------------------------------


def test_run_job_merges_and_compresses_in_queue_order(tmp_path):
    queue = [
        make_pdf(tmp_path / "cover.pdf", pages=1),
        make_photo(tmp_path / "scan.jpg"),
        make_pdf(tmp_path / "bab1.pdf", pages=2),
    ]
    labels: list[tuple[int, int, str]] = []

    result = service.run_job(
        queue,
        service.MODE_MERGE,
        8.0,
        tmp_path / "hasil.pdf",
        progress=lambda done, total, label: labels.append((done, total, label)),
    )

    output = Path(result.outputs[0])
    assert output.exists()
    document = pymupdf.open(str(output))
    assert document.page_count == 4
    assert "cover halaman 0" in document[0].get_text()
    assert document[1].get_images()
    document.close()
    assert result.converted == 1
    assert [step[0] for step in labels] == [1, 2, 3, 4, 5]
    assert [step[1] for step in labels] == [5] * 5
    assert "Menggabung" in labels[-2][2]


def test_run_job_writes_one_pdf_per_input_without_touching_the_original(tmp_path):
    source = make_pdf(tmp_path / "sumber.pdf", pages=1)
    before = source.read_bytes()
    out_dir = tmp_path / "keluaran"

    result = service.run_job([source], service.MODE_EACH, 2.0, out_dir)

    assert source.read_bytes() == before
    assert [p.parent for p in result.outputs] == [out_dir]
    assert out_dir.name in str(result.outputs[0])


def test_run_job_never_replaces_a_file_that_is_already_there(tmp_path):
    source = make_pdf(tmp_path / "sama.pdf", pages=1)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    clash = out_dir / "sama.pdf"
    clash.write_bytes(b"jangan timpa saya")

    result = service.run_job([source], service.MODE_EACH, 2.0, out_dir)

    assert clash.read_bytes() == b"jangan timpa saya"
    assert result.outputs[0].name == "sama (1).pdf"


def test_run_job_stops_when_the_window_asks_it_to(tmp_path):
    queue = [make_pdf(tmp_path / f"p{index}.pdf") for index in range(3)]

    with pytest.raises(service.JobCancelled):
        service.run_job(queue, service.MODE_MERGE, 2.0, tmp_path / "x.pdf", should_stop=lambda: True)

    assert not (tmp_path / "x.pdf").exists()


def test_run_job_refuses_an_empty_queue(tmp_path):
    with pytest.raises(service.PdfToolError) as caught:
        service.run_job([], service.MODE_MERGE, 2.0, tmp_path / "x.pdf")

    assert "kosong" in str(caught.value)


def test_output_gains_a_pdf_suffix(tmp_path):
    queue = [make_pdf(tmp_path / "a.pdf"), make_pdf(tmp_path / "b.pdf")]

    result = service.run_job(queue, service.MODE_MERGE, 5.0, tmp_path / "hasil")

    assert result.outputs[0].suffix == ".pdf"
