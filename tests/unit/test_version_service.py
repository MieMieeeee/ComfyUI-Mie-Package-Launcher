import subprocess
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from services.version_service import VersionService


@unittest.skipUnless(shutil.which("git"), "requires git")
class TestStableKernelUpdate(unittest.TestCase):
    """#115: exercise actual Git refs and checkout without touching the user's repo."""

    def git(self, path, *args):
        return subprocess.check_output(
            ["git", "-C", str(path), "-c", "user.name=Test",
             "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
             "-c", "tag.gpgsign=false", *args], text=True,
        ).strip()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.origin, self.repo = root / "upstream", root / "ComfyUI"
        self.origin.mkdir()
        self.git(self.origin, "init", "-q")
        self.old = self.publish("0.49.0")
        self.git(root, "clone", "-q", str(self.origin), "ComfyUI")
        self.new = self.publish("0.49.3", annotated=True)
        self.svc = VersionService(SimpleNamespace(
            config={}, git_path=shutil.which("git"),
            get_active_paths=lambda: {"comfyui_root": str(root)},
        ))
        self.svc._get_releases = MagicMock(return_value=[{"tag_name": "v0.49.0"}])

    def publish(self, version, annotated=False):
        (self.origin / "comfyui_version.py").write_text(f'__version__ = "{version}"\n')
        self.git(self.origin, "add", "comfyui_version.py")
        self.git(self.origin, "commit", "-qm", version)
        extra = ["-a", "-m", version] if annotated else []
        self.git(self.origin, "tag", *extra, "v" + version)
        return self.git(self.origin, "rev-parse", "HEAD")

    def test_patch_without_release_then_noop_and_manual_rollback(self):
        self.git(self.origin, "tag", "v0.50.0-rc1")
        result = self.svc.upgrade_latest()
        self.assertTrue(result.get("updated"), result)
        self.assertEqual(result["tag"], "v0.49.3")
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), self.new)
        self.assertIs(self.svc.upgrade_latest()["updated"], False)
        self.assertTrue(self.svc.checkout_ref("exact", "v0.49.0")["updated"])
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), self.old)

    def test_numeric_patch_order(self):
        self.publish("0.49.10")
        self.assertEqual(self.svc.upgrade_latest()["tag"], "v0.49.10")

    def test_stale_remote_never_downgrades_even_without_local_tag(self):
        self.svc.upgrade_latest()
        self.git(self.origin, "tag", "-d", "v0.49.3")
        for tagged in (True, False):
            if not tagged:
                self.git(self.repo, "tag", "-d", "v0.49.3")
            result = self.svc.upgrade_latest()
            self.assertEqual(result["error_code"], "DOWNGRADE_BLOCKED")
            self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), self.new)

    def test_conflicting_tag_or_ineffective_checkout_never_reports_success(self):
        self.git(self.repo, "tag", "v0.49.3", self.old)
        self.assertIn("error", self.svc.upgrade_latest())
        self.git(self.repo, "tag", "-d", "v0.49.3")
        with patch.object(self.svc, "_checkout_tag", return_value={"updated": True}):
            self.assertIn("error", self.svc.upgrade_latest())
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), self.old)

    def test_failed_refresh_does_not_use_stale_cache(self):
        self.svc.get_latest_stable_kernel()
        self.git(self.repo, "remote", "remove", "origin")
        self.assertIn("error", self.svc.upgrade_latest())
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), self.old)


class TestVersionServiceGitNetworkLock(unittest.TestCase):
    def setUp(self):
        self.app = MagicMock()
        self.app.logger = MagicMock()
        self.svc = VersionService(self.app)

    def test_run_git_network_returns_busy_when_lock_held_and_non_blocking(self):
        self.svc._git_network_lock.acquire()
        try:
            with patch.object(self.svc, "_run_git") as run_git:
                result = self.svc.run_git_network(
                    ["git", "fetch"],
                    blocking=False,
                    busy_message="busy lock",
                    capture_output=True,
                    text=True,
                    timeout=1,
                    cwd=".",
                )
            self.assertEqual(result.returncode, 2)
            self.assertIn("busy lock", result.stderr)
            run_git.assert_not_called()
        finally:
            self.svc._git_network_lock.release()

    def test_run_git_network_calls_normal_runner_by_default(self):
        ok = subprocess.CompletedProcess(
            args=["git", "fetch"], returncode=0, stdout="", stderr=""
        )
        with patch.object(self.svc, "_run_git", return_value=ok) as run_git:
            result = self.svc.run_git_network(
                ["git", "fetch"],
                capture_output=True,
                text=True,
                timeout=1,
                cwd=".",
            )
        self.assertEqual(result.returncode, 0)
        run_git.assert_called_once()

    def test_run_git_network_calls_cancellable_runner_when_requested(self):
        ok = subprocess.CompletedProcess(
            args=["git", "pull"], returncode=0, stdout="", stderr=""
        )
        with patch.object(self.svc, "_run_git_cancellable", return_value=ok) as run_git_cancellable:
            with patch.object(self.svc, "_run_git") as run_git:
                result = self.svc.run_git_network(
                    ["git", "pull", "--ff-only"],
                    cancellable=True,
                    timeout=1,
                    cwd=".",
                )
        self.assertEqual(result.returncode, 0)
        run_git_cancellable.assert_called_once()
        run_git.assert_not_called()
