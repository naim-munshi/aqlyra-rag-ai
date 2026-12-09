"""Verify the offline object archive reader using synthetic local data."""
from hashlib import sha256
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ops" / "verify_offsite_bundle.py"
_spec = importlib.util.spec_from_file_location("aqlyra_offsite_verify", _SCRIPT)
assert _spec and _spec.loader
verify = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(verify)

NAME = "objects/" + ("a" * 64) + ".bin"
BODY = b"synthetic recovery data"


class VerifyObjectArchiveTests(unittest.TestCase):
    def check_archive(self, entries, *, count=1, exit_code=0, extra_padding=False):
        objects = [{"archive_name": NAME, "size": len(BODY), "sha256": sha256(BODY).hexdigest()}]
        if count == 0:
            objects = []
        manifest = json.dumps({"format": 1, "objects": objects}).encode()
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            archive = directory / "synthetic.tar"
            with tarfile.open(archive, "w") as output:
                for name, data in [("manifest.json", manifest), *entries]:
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    output.addfile(info, io.BytesIO(data))
            if extra_padding:
                with archive.open("ab") as padding:
                    padding.write(bytes(1024 * 1024))
            # Use a real bounded OS pipe so a premature close fails the writer.
            def decrypt(_path, _identity):
                return subprocess.Popen(
                    [sys.executable, "-c",
                     "import shutil, sys; "
                     "source = open(sys.argv[1], 'rb'); "
                     "shutil.copyfileobj(source, sys.stdout.buffer); "
                     "sys.exit(int(sys.argv[2]))",
                     str(archive), str(exit_code)],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                )
            with patch.object(verify, "_decrypt_pipe", side_effect=decrypt):
                verify.verify_objects(directory, directory / "unused", {"object_count": count})

    def test_accepts_valid_object_archive(self):
        self.check_archive([(NAME, BODY)])

    def test_accepts_manifest_only_empty_archive(self):
        self.check_archive([], count=0)

    def test_drains_the_stream_before_checking_decryption_exit(self):
        self.check_archive([(NAME, BODY)], extra_padding=True)

    def test_rejects_bad_decryption_exit_after_valid_tar(self):
        with self.assertRaisesRegex(verify.InvalidBackup, "could not be decrypted"):
            self.check_archive([(NAME, BODY)], exit_code=1)

    def test_rejects_mismatched_checksum(self):
        with self.assertRaisesRegex(verify.InvalidBackup, "object changed"):
            self.check_archive([(NAME, bytes(len(BODY)))])

    def test_rejects_duplicate_archive_entry(self):
        with self.assertRaisesRegex(verify.InvalidBackup, "Wrong archived object metadata"):
            self.check_archive([(NAME, BODY), (NAME, BODY)])

    def test_rejects_missing_object(self):
        with self.assertRaisesRegex(verify.InvalidBackup, "Incomplete"):
            self.check_archive([])


class VerifyDatabaseArchiveTests(unittest.TestCase):
    image = "postgres:18@sha256:" + "a" * 64

    def make_process(self, status, *, stdout=None):
        process = Mock()
        process.stdout = stdout
        process.wait.return_value = status
        process.poll.return_value = status
        return process

    def check_database(self, restore_status=0, age_status=0):
        pipe = io.BytesIO()
        age = self.make_process(age_status, stdout=pipe)
        restore = self.make_process(restore_status)
        with patch.object(verify, "_pinned_pg18_image", return_value=self.image), \
             patch.object(verify, "_decrypt_pipe", return_value=age), \
             patch.object(verify.subprocess, "Popen", return_value=restore) as launch:
            verify.verify_database(Path("/fixture"), Path("/test-identity"))

        args, kwargs = launch.call_args
        self.assertEqual(args[0][:2], ["docker", "run"])
        self.assertIn("--network=none", args[0])
        self.assertIn("--pull=never", args[0])
        self.assertEqual(args[0][-4:], [self.image, "pg_restore", "--format=custom", "--file=-"])
        self.assertNotIn("--list", args[0])
        self.assertIs(kwargs["stdin"], pipe)
        self.assertIs(kwargs["stdout"], subprocess.DEVNULL)
        self.assertTrue(pipe.closed)
        age.wait.assert_called()
        restore.wait.assert_called()

    def test_decodes_payload_without_writing_sql_or_opening_a_database(self):
        self.check_database()

    def test_rejects_unsuccessful_full_decode(self):
        with self.assertRaisesRegex(verify.InvalidBackup, "fully decoded"):
            self.check_database(restore_status=1)

    def test_rejects_invalid_final_age_status(self):
        with self.assertRaisesRegex(verify.InvalidBackup, "fully decoded"):
            self.check_database(age_status=1)

    def test_missing_pinned_image_fails_before_opening_decryption(self):
        with patch.object(verify, "_pinned_pg18_image", side_effect=verify.InvalidBackup), \
             patch.object(verify, "_decrypt_pipe") as decrypt:
            with self.assertRaises(verify.InvalidBackup):
                verify.verify_database(Path("/fixture"), Path("/test-identity"))
        decrypt.assert_not_called()
