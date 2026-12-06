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
from unittest.mock import patch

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
