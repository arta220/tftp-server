
import tempfile
import unittest

from pathlib import Path

from protocol import (
    ERROR_ACCESS_VIOLATION,
    ERROR_FILE_EXISTS,
    ERROR_FILE_NOT_FOUND,
)

from storage import Storage, StorageError


class StorageTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "server_files"
        self.root.mkdir()

        for directory in ("read_write", "read_only", "write_only"):
            (self.root / directory).mkdir()

        self.storage = Storage(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_read_existing_file(self):
        expected = b"Hello from storage"

        path = self.root / "read_only" / "test.txt"
        path.write_bytes(expected)

        with self.storage.open_read_file("read_only/test.txt") as file:
            self.assertEqual(file.read(), expected)

    def test_read_missing_file(self):
        with self.assertRaises(StorageError) as context:
            self.storage.open_read_file("read_write/missing.txt")

        self.assertEqual(
            context.exception.error_code,
            ERROR_FILE_NOT_FOUND,
        )

    def test_read_from_write_only(self):
        with self.assertRaises(StorageError) as context:
            self.storage.open_read_file("write_only/test.txt")

        self.assertEqual(
            context.exception.error_code,
            ERROR_ACCESS_VIOLATION,
        )

    def test_write_to_read_only(self):
        with self.assertRaises(StorageError) as context:
            self.storage.begin_upload("read_only/test.txt")

        self.assertEqual(
            context.exception.error_code,
            ERROR_ACCESS_VIOLATION,
        )

    def test_successful_upload(self):
        content = b"Uploaded file content"

        upload = self.storage.begin_upload("write_only/upload.txt")

        try:
            upload.write(content)
            upload.publish()
        finally:
            upload.cleanup()

        saved = (
            self.root / "write_only" / "upload.txt"
        ).read_bytes()

        self.assertEqual(saved, content)

        self.assertEqual(
            list((self.root / "write_only").glob(".tftp-upload-*")),
            [],
        )

    def test_no_overwrite(self):
        path = self.root / "write_only" / "existing.txt"
        path.write_bytes(b"Original content")

        with self.assertRaises(StorageError) as context:
            self.storage.begin_upload("write_only/existing.txt")

        self.assertEqual(
            context.exception.error_code,
            ERROR_FILE_EXISTS,
        )

        self.assertEqual(path.read_bytes(), b"Original content")

    def test_atomic_no_overwrite_race(self):
        upload1 = self.storage.begin_upload("write_only/shared.txt")
        upload2 = self.storage.begin_upload("write_only/shared.txt")

        try:
            upload1.write(b"First")
            upload2.write(b"Second")

            upload1.publish()

            with self.assertRaises(StorageError) as context:
                upload2.publish()

            self.assertEqual(
                context.exception.error_code,
                ERROR_FILE_EXISTS,
            )

        finally:
            upload1.cleanup()
            upload2.cleanup()

        saved = (
            self.root / "write_only" / "shared.txt"
        ).read_bytes()

        self.assertEqual(saved, b"First")

    def test_path_traversal_protection(self):
        invalid_paths = (
            "",
            "../outside.txt",
            "read_write/../outside.txt",
            "/etc/passwd",
            "unknown/file.txt",
            "read_write/subdir/file.txt",
            "read_write/",
            "read_write/..",
            "read_write/.tftp-upload-test",
        )

        for path in invalid_paths:
            with self.subTest(path=path):
                with self.assertRaises(StorageError) as context:
                    self.storage.validate_path(path)

                self.assertEqual(
                    context.exception.error_code,
                    ERROR_ACCESS_VIOLATION,
                )

    def test_symbolic_link_file_protection(self):
        outside = Path(self.temp.name) / "outside.txt"
        outside.write_bytes(b"Secret")

        link = self.root / "read_only" / "link.txt"
        link.symlink_to(outside)

        with self.assertRaises(StorageError) as context:
            self.storage.open_read_file("read_only/link.txt")

        self.assertEqual(
            context.exception.error_code,
            ERROR_ACCESS_VIOLATION,
        )

    def test_symbolic_link_directory_protection(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()

        link = self.root / "read_only"
        original = self.root / "read_only_original"

        link.rename(original)
        link.symlink_to(outside, target_is_directory=True)

        with self.assertRaises(StorageError) as context:
            self.storage.open_read_file("read_only/test.txt")

        self.assertEqual(
            context.exception.error_code,
            ERROR_ACCESS_VIOLATION,
        )

    def test_missing_directory(self):
        (self.root / "read_write").rmdir()

        with self.assertRaises(StorageError) as context:
            self.storage.open_read_file("read_write/test.txt")

        self.assertEqual(
            context.exception.error_code,
            ERROR_ACCESS_VIOLATION,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
