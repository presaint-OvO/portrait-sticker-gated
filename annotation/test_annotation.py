"""Run from the repository root with python -m unittest annotation.test_annotation."""
import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from annotation import serve


class AnnotationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.file = self.root / "p0101_4x4.png"
        self.file.write_bytes(serve.PNG + b"sample")
        self.samples = serve.scan(self.root)
        self.hash = self.samples[0]["sheet_sha256"]
        self.path = self.root / "log.csv"
        self.log = serve.Ledger(self.root, self.samples, self.path)
        self.initial = self.log.snapshot()["revision"]

    def row(self, verdict="pass", **values):
        return dict(id="p0101", emotion="upset", sheet_sha256=self.hash, verdict=verdict,
                    reason_tags="", reason_text="") | values

    def save(self, *rows, source="manual", revision=None):
        return self.log.save(dict(rows=list(rows), source=source, revision=revision or self.initial))

    def read(self):
        with self.path.open("r", encoding="utf-8-sig", newline="") as stream:
            return list(csv.DictReader(stream))

    def test_append_history_and_reject_stale_revision(self):
        self.assertEqual(self.samples[0]["task"], 2)
        stamp = self.save(self.row("failed", reason_tags="表情不准确|画面裁切或杂点", reason_text='=a,"b"\nc'))
        with self.assertRaises(FileExistsError):
            self.save(self.row())
        self.save(self.row("unsure"), revision=stamp["revision"])
        rows = self.read()
        self.assertTrue(self.path.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertEqual([r["verdict"] for r in rows], ["failed", "unsure"])
        self.assertEqual(rows[0]["label"], "烦躁")
        self.assertEqual(rows[0]["reason_text"], "'=a,\"b\"\nc")
        self.assertEqual(rows[0]["marked_at"], stamp["marked_at"])
        self.assertEqual(rows[1]["reason_tags"], "")
        self.assertEqual(rows[1]["reason_text"], "")

    def test_validate_manual_and_legacy_import(self):
        for row in [self.row("failed"), self.row("failed", reason_text=" \n "), self.row(reason_tags="错误"),
                    self.row("skip"), self.row(emotion="other"), self.row(sheet_sha256="wrong")]:
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.save(row)
        self.assertEqual(self.read(), [])
        self.save(self.row("failed"), source="import")
        self.assertEqual(self.read()[0]["source"], "import")

    def test_changed_image_and_invalid_batch_leave_file_intact(self):
        with self.assertRaises(ValueError):
            self.save(self.row(), self.row(id="p0001"), source="import")
        self.file.write_bytes(serve.PNG+b"other")
        with self.assertRaises(ValueError):
            self.save(self.row())
        self.assertEqual(self.initial, self.log.snapshot()["revision"])

    def test_locked_file_does_not_consume_judgment(self):
        with patch.object(serve.os, "replace", side_effect=PermissionError()), self.assertRaises(PermissionError):
            self.save(self.row())
        self.assertEqual(self.initial, self.log.snapshot()["revision"])
        self.assertEqual(set(self.root.iterdir()), {self.file, self.path})
        self.save(self.row())
        self.assertEqual(len(self.read()), 1)

    def test_bundle_contains_images_but_no_private_marks(self):
        self.save(self.row("failed", reason_text="私有记录"))
        target = self.root / "batch.html"
        serve.bundle(self.root, self.samples, target)
        text = target.read_text("utf-8")
        self.assertIn("data:image/png;base64,", text)
        self.assertNotIn("私有记录", text)
        self.assertNotIn(str(self.root), text)
        self.assertNotIn("<!--catalog-->", text)
        self.assertNotIn("/*app.js*/", text)
        self.assertNotIn("/*csv.js*/", text)

    def test_unrelated_csv_is_never_overwritten(self):
        self.path.write_bytes(b"other\n")
        with self.assertRaises(ValueError):
            serve.Ledger(self.root, self.samples, self.path)
        self.assertEqual(self.path.read_bytes(), b"other\n")
