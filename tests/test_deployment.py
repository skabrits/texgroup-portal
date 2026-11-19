"""Local deployment checks. Real PostgreSQL restore is performed by ops/portalctl.py verify."""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from ops import filesnapshot, portalctl

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("deployment_init", ROOT / "ops/init.py")
initializer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(initializer)


class DeploymentTests(unittest.TestCase):
    def test_separate_idempotent_demo_and_production_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env.example").write_text((ROOT / ".env.example").read_text())
            with patch.object(initializer, "ROOT", root), patch.dict(os.environ, {}, clear=True):
                with contextlib.redirect_stdout(io.StringIO()):
                    initializer.init(False, None)
                    original = (root / "secrets/app_secret").read_text()
                    initializer.init(False, None)
                    initializer.init(True, None)
            self.assertEqual((root / "secrets/app_secret").read_text(), original)
            self.assertNotEqual((root / "runtime/demo-secrets/app_secret").read_text(), original)
            self.assertEqual((root / "secrets/portal_db_password").stat().st_mode & 0o777, 0o444)
            self.assertEqual((root / "secrets").stat().st_mode & 0o777, 0o700)
            self.assertIn("APP_MODE=production\n", (root / ".env").read_text())
            demo_env = (root / ".env.demo").read_text()
            self.assertIn("PUBLIC_URL=http://127.0.0.1:8090\n", demo_env)
            self.assertIn("COMPOSE_PROJECT_NAME=techgroup-demo\n", demo_env)
            self.assertNotIn(original.strip(), demo_env)

    def test_files_roundtrip_permissions_and_media_integrity(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "files"
            target = Path(tmp) / "restored"
            for path in (source, target, source / "attachments", source / "runner", source / "empty"):
                path.mkdir()
            photo = source / "attachments/микрофон.bin"
            photo.write_bytes(bytes(range(256)) * 4137)
            (source / "runner/in.json").write_text("ephemeral")
            with tempfile.TemporaryFile() as archive:
                filesnapshot.pack(source, archive)
                archive.seek(0)
                filesnapshot.unpack(target, archive)
            self.assertEqual(filesnapshot.content_index(source), filesnapshot.content_index(target))
            self.assertFalse((target / "runner").exists())
            self.assertEqual((target / "attachments/микрофон.bin").stat().st_mode & 0o777, 0o600)
            (target / "attachments/микрофон.bin").write_bytes(b"changed")
            self.assertNotEqual(filesnapshot.content_index(source), filesnapshot.content_index(target))
            with self.assertRaisesRegex(ValueError, "пустой"):
                filesnapshot.unpack(target, io.BytesIO())

    def test_manifest_detects_damage_before_starting_restoration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for part in portalctl.SNAPSHOT_FILES:
                (root / part).write_bytes(part.encode())
            sha = {part: portalctl.digest(root / part) for part in portalctl.SNAPSHOT_FILES}
            manifest = {"format": 1, "sha256": sha,
                        "portal_image": {"tag": "techgroup-recovery-web:" + "a" * 20},
                        "pg_image": {"tag": "techgroup-recovery-db:" + "b" * 20}}
            (root / "manifest.json").write_text(json.dumps(manifest))
            self.assertEqual(manifest, portalctl.checked_manifest(root))
            (root / "db.dump").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "db.dump"):
                portalctl.checked_manifest(root)

    def test_dump_failure_resumes_only_previously_running_writers(self):
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "snapshot"
            stack = MagicMock()
            stack.configuration.return_value = {"services": {"db": {"environment": {
                "POSTGRES_DB": "portal", "PORTAL_DB_USER": "portal_app"}}}}
            stack.running_writers.return_value = ["web"]

            def compose(*args, **kwargs):
                if "pg_dump" in " ".join(args):
                    raise RuntimeError("dump unavailable")

            stack.do.side_effect = compose
            with patch.object(portalctl, "run"), patch.object(portalctl, "image_for", return_value={"tag": "image"}), patch.object(
                portalctl, "output", return_value='[{"Destination":"/data","Name":"test-volume"}]'
            ):
                with self.assertRaisesRegex(RuntimeError, "dump unavailable"):
                    portalctl.backup(stack, destination)
            stack.do.assert_any_call("stop", "--timeout", "45", "web")
            stack.do.assert_any_call("start", "web")
            self.assertFalse(destination.exists())
            self.assertEqual(list(Path(tmp).iterdir()), [])
