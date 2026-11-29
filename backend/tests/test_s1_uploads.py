"""Sprint 1: upload and parser defences not covered by the M2 gate (docs/SPRINT1_SECURITY_REPORT.md, section 5).

Every fixture is generated here, in memory or a temporary directory, and only crosses low test-only thresholds; none
is a real decompression bomb. Two layers: the archive preflight as a pure function (fast, exact), and end to end
through the upload API and the sandboxed parser for the cases that must hold in the real pipeline.
"""

from __future__ import annotations

import io
import shutil
import stat
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any

from backend.app.services.documents import REASONS
from backend.app.worker.preflight import (
    ARCHIVE_REJECTED,
    CORRUPTED,
    PASSWORD_PROTECTED,
    ZipLimits,
    inspect_ooxml,
    inspect_pdf,
)
from backend.tests import m2_fixtures as fx
from backend.tests.test_g2_upload import UploadCase

PLACEHOLDER = "word/AAAAAAAAAAAAAA.xml"


def docx_with_raw_name(prefix: bytes) -> bytes:
    """A valid DOCX plus one entry whose stored name starts with ``prefix`` (zipfile would normalise some names, such
    as a NUL byte, so the bytes are patched in afterwards; "A"s pad the name to the placeholder's length)."""
    raw = prefix + b"A" * (len(PLACEHOLDER) - len(prefix) - 4) + b".xml"
    assert len(raw) == len(PLACEHOLDER), prefix
    data = fx.rezip(fx.docx_bytes(), add={PLACEHOLDER: b"<x/>"})
    return data.replace(PLACEHOLDER.encode(), raw)


def docx_with_symlink() -> bytes:
    buffer = io.BytesIO(fx.docx_bytes())
    with zipfile.ZipFile(buffer, "a") as archive:
        info = zipfile.ZipInfo("word/media/link.png")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(info, b"/etc/passwd")
    return buffer.getvalue()


def docx_with_duplicate_names() -> bytes:
    import warnings

    buffer = io.BytesIO(fx.docx_bytes())
    with warnings.catch_warnings(), zipfile.ZipFile(buffer, "a") as archive:
        warnings.simplefilter("ignore")  # zipfile warns about the duplicate, which is the point
        archive.writestr("word/document.xml", b"<w:document/>")
    return buffer.getvalue()


def zip_encrypted_flag(data: bytes) -> bytes:
    """Set the 'encrypted' bit in every local and central header (the entries are not really encrypted)."""
    out = bytearray(data)
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        start = 0
        while (index := out.find(signature, start)) >= 0:
            flags = struct.unpack_from("<H", out, index + offset)[0]
            struct.pack_into("<H", out, index + offset, flags | 0x1)
            start = index + 4
    return bytes(out)


class PreflightTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="intellistudy-s1-up-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def check(self, data: bytes, limits: ZipLimits = ZipLimits(), kind: str = "docx") -> str:
        path = self.tmp / f"probe.{kind}"
        path.write_bytes(data)
        return inspect_ooxml(path, kind, limits, max_pages=300)

    def test_s1_upl_01_hostile_archive_member_names(self) -> None:
        self.assertEqual(self.check(fx.docx_bytes()), "")  # the control case is clean
        for raw in (b"/etc/", b"C:/windows/", b"word\\", b"word/AAAAAAA\x00", b"../../", b"word/../../"):
            with self.subTest(name=raw):
                self.assertEqual(self.check(docx_with_raw_name(raw)), ARCHIVE_REJECTED)

    def test_s1_upl_02_duplicate_and_symlink_entries(self) -> None:
        self.assertEqual(self.check(docx_with_duplicate_names()), ARCHIVE_REJECTED)
        self.assertEqual(self.check(docx_with_symlink()), ARCHIVE_REJECTED)

    def test_s1_upl_03_limits_at_low_test_thresholds(self) -> None:
        self.assertEqual(self.check(fx.many_entries_docx(30), ZipLimits(max_entries=20)), ARCHIVE_REJECTED)
        self.assertEqual(self.check(fx.many_entries_docx(5), ZipLimits(max_entries=30)), "")
        big = fx.rezip(fx.docx_bytes(), add={"word/media/noise.bin": bytes(range(256)) * 400},
                       compression=zipfile.ZIP_STORED)  # 100 KiB stored: ratio 1, size only
        self.assertEqual(self.check(big, ZipLimits(max_uncompressed=64 * 1024)), ARCHIVE_REJECTED)
        self.assertEqual(self.check(big, ZipLimits(max_uncompressed=1024 * 1024)), "")
        ratio = fx.rezip(fx.docx_bytes(), add={"word/media/zeros.bin": bytes(64 * 1024)})  # deflates to ~1/1000
        self.assertEqual(self.check(ratio, ZipLimits(max_ratio=50)), ARCHIVE_REJECTED)

    def test_s1_upl_04_zip_level_encryption_truncation_and_garbage(self) -> None:
        self.assertEqual(self.check(zip_encrypted_flag(fx.docx_bytes())), PASSWORD_PROTECTED)
        whole = fx.docx_bytes()
        self.assertEqual(self.check(whole[: len(whole) // 2]), CORRUPTED)  # the central directory is gone
        self.assertEqual(self.check(b"PK\x03\x04" + bytes(500)), CORRUPTED)
        pdf = self.tmp / "garbage.pdf"
        pdf.write_bytes(b"%PDF-1.7\n" + bytes(range(256)) * 8)
        self.assertEqual(inspect_pdf(pdf, max_pages=300), CORRUPTED)


class PipelineTests(UploadCase):
    """End to end: the upload API, the sandboxed parser and the reason shown to the user."""

    def test_s1_upl_05_hostile_archives_fail_in_the_real_pipeline(self) -> None:
        for name, data, reason in (
            ("absolute.docx", docx_with_raw_name(b"/etc/"), ARCHIVE_REJECTED),
            ("symlink.docx", docx_with_symlink(), ARCHIVE_REJECTED),
            ("duplicate.docx", docx_with_duplicate_names(), ARCHIVE_REJECTED),
            ("zipcrypto.docx", zip_encrypted_flag(fx.docx_bytes()), PASSWORD_PROTECTED),
            ("truncated.pptx", fx.pptx_bytes()[:2000], CORRUPTED),
        ):
            with self.subTest(name=name):
                state = self.failed_with(name, data, reason)
                self.assertEqual(state["error_message"], REASONS[reason])

    def test_s1_upl_06_the_declared_mime_type_is_ignored(self) -> None:
        data = fx.pdf_bytes(text="Declared as HTML, stored as PDF.")
        response = self.a.post(f"/api/v1/courses/{self.a_course}/documents", headers=self.bearer(self.a_token),
                               files=[("files", ("notes.pdf", data, "text/html"))])
        self.assertEqual(response.status_code, 202, response.text)
        document = response.json()["documents"][0]
        self.assertEqual(document["file_type"], "pdf")
        download = self.a.get(f"/api/v1/documents/{document['id']}/file", headers=self.bearer(self.a_token))
        self.assertEqual(download.headers["content-type"], "application/pdf")  # from the verified type, never declared
        self.assertEqual(download.headers["x-content-type-options"], "nosniff")
        with self.assertLogs("intellistudy.security", level="WARNING"):  # and a type that contradicts the bytes fails
            rejected = self.a.post(f"/api/v1/courses/{self.a_course}/documents", headers=self.bearer(self.a_token),
                                   files=[("files", ("notes.pdf", fx.docx_bytes(), "application/pdf"))])
        self.assertEqual(rejected.status_code, 422)

    def test_s1_upl_07_embedded_objects_and_nested_archives_are_ignored_not_opened(self) -> None:
        inner = fx.zip_bomb_docx(2 * 1024 * 1024)  # an archive inside the archive, stored as an opaque file
        for name, data in (
            ("embedded.docx", fx.rezip(fx.docx_bytes(), add={"word/embeddings/oleObject1.bin": fx.ole_bytes(encrypted=False)})),
            ("nested.docx", fx.rezip(fx.docx_bytes(), add={"word/media/inner.zip": inner}, compression=zipfile.ZIP_STORED)),
        ):
            with self.subTest(name=name):
                document = self.upload_ok(self.a, self.a_token, self.a_course, (name, data))[0]
                self.process()
                state = self.document(self.a_token, document["id"])
                self.assertEqual(state["status"], "ready", state)  # the text is indexed; the object is never parsed


class OutputLimitTests(UploadCase):
    """Excessive extracted text: the sandbox's output is bounded (here 4 KiB instead of 256 MiB)."""

    def settings_overrides(self) -> dict[str, Any]:
        return {**super().settings_overrides(), "parse_max_output_bytes": 4096}

    def test_s1_upl_08_extracted_text_over_the_output_limit_fails_safely(self) -> None:
        state = self.failed_with("long.pdf", fx.pdf_bytes(pages=3, text="Extracted text that keeps going. " * 60),
                                 "invalid_output")
        self.assertNotIn("Extracted text", str(state))
