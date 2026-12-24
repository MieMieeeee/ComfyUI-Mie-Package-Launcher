import hashlib
import zipfile

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core import launcher_upgrade as upgrade


def test_signature_covers_channel_url_and_digest():
    key = Ed25519PrivateKey.generate()
    signed = upgrade.sign_index({
        "channel": "test", "latest_version": "v1.0.22", "file_size": 100,
        "download_url": "https://example.org/launcher.zip", "sha256": "1" * 64,
    }, key)
    public = key.public_key().public_bytes_raw().hex()
    assert upgrade.verify_index(signed, public, "test")["file_size"] == 100
    with pytest.raises(ValueError):
        upgrade.verify_index(signed, public, "stable")
    signed["manifest"]["sha256"] = "2" * 64
    with pytest.raises(ValueError):
        upgrade.verify_index(signed, public, "test")


def make_zip(path, extra=()):
    with zipfile.ZipFile(path, "w") as package:
        package.writestr("release/" + upgrade.EXE, b"MZnew")
        package.writestr("release/" + upgrade.WRAPPER, b"new wrapper")
        package.writestr("release/cli.md", b"docs")
        for name in extra:
            package.writestr(name, b"unexpected")


def test_archive_stages_only_the_launcher_exe_and_cli(tmp_path):
    archive = tmp_path / "official.zip"
    make_zip(archive)
    stage = tmp_path / "staged"
    stage.mkdir()
    upgrade.stage_zip(archive, stage)
    assert {path.name for path in stage.iterdir()} == {upgrade.EXE, upgrade.WRAPPER}


@pytest.mark.parametrize("entry", ["release/../config.json", "../launcher/config.json",
                                    "release/" + "COMFYUI" + "\u542f\u52a8\u5668.EXE"])
def test_archive_rejects_unsafe_or_ambiguous_names(tmp_path, entry):
    archive = tmp_path / "official.zip"
    make_zip(archive, [entry])
    stage = tmp_path / "staged"
    stage.mkdir()
    with pytest.raises(ValueError):
        upgrade.stage_zip(archive, stage)
    assert not list(stage.iterdir())


@pytest.mark.parametrize("ready", [True, False])
def test_install_waits_for_readiness_and_rolls_back(tmp_path, ready):
    exe = tmp_path / upgrade.EXE
    exe.write_bytes(b"MZold")
    data = tmp_path / "launcher"
    data.mkdir()
    config = data / "config.json"
    config.write_bytes(b"original")
    archive = tmp_path / "official.zip"
    make_zip(archive)
    upgrade.prepare(exe, archive, hashlib.sha256(archive.read_bytes()).hexdigest())
    called = []

    def trial(target, job):
        called.append("trial")
        assert target.read_bytes() == b"MZnew"
        assert config.read_bytes() == b"original"
        if not ready:
            config.write_bytes(b"changed during startup")
        return ready

    def restart(target):
        called.append("restart")
        assert target.read_bytes() == b"MZold"

    assert upgrade.install(exe, trial, restart) is ready
    assert exe.read_bytes() == (b"MZnew" if ready else b"MZold")
    assert (tmp_path / upgrade.WRAPPER).exists() is ready
    assert config.read_bytes() == b"original"
    assert called == (["trial"] if ready else ["trial", "restart"])


def test_check_update_only_offers_signed_index(monkeypatch):
    from types import SimpleNamespace
    from services.launcher_update_service import LauncherUpdateService

    key = Ed25519PrivateKey.generate()
    manifest = {
        "channel": "stable", "latest_version": "v9.0.0", "file_size": 42,
        "download_url": "https://example.org/launcher.zip", "sha256": "1" * 64,
    }
    monkeypatch.setattr(upgrade, "public_key", lambda: key.public_key().public_bytes_raw().hex())
    service = LauncherUpdateService(SimpleNamespace(config={}))
    monkeypatch.setattr(service, "_fetch_update_payload", lambda *args: manifest)
    assert service.check_update() is None
    monkeypatch.setattr(service, "_fetch_update_payload", lambda *args: upgrade.sign_index(manifest, key))
    assert service.check_update()["latest"] == manifest["latest_version"]


@pytest.mark.parametrize("lang,choice,host", [
    ("zh-CN", None, "gitee.com"),
    ("en", "auto", "github.com"),
    ("en", "gitee", "gitee.com"),
    ("zh-CN", "github", "github.com"),
    ("en", "unknown", "github.com"),
])
def test_update_source_drives_both_signed_lookup_and_download(monkeypatch, lang, choice, host):
    from types import SimpleNamespace
    from urllib.parse import urlsplit
    from core import i18n
    from services.launcher_update_service import LauncherUpdateService

    monkeypatch.setattr(i18n, "_language", lang)
    config = {"launcher_update": {"source": choice}} if choice else {}
    service = LauncherUpdateService(SimpleNamespace(config=config))
    assert urlsplit(service.get_update_url()).hostname == host
    sources = service.download_sources({"download_url": "https://gitee.com/launcher.zip",
                                       "backup_urls": ["https://github.com/launcher.zip"]})
    assert urlsplit(sources[0][1]).hostname == host
    assert {urlsplit(url).hostname for _, url in sources[:2]} == {"gitee.com", "github.com"}


@pytest.mark.parametrize("failed", [
    "404", "timeout", "incomplete", "bad_status", "bad_json", "bad_signature", "test",
])
def test_update_source_fallback_respects_signature_and_channel(monkeypatch, failed):
    from http.client import BadStatusLine, IncompleteRead
    from json import JSONDecodeError
    from types import SimpleNamespace
    from unittest.mock import Mock
    from urllib.error import HTTPError
    from services.launcher_update_service import LauncherUpdateService

    service = LauncherUpdateService(SimpleNamespace(config={"launcher_update": {"source": "github"}}))
    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(upgrade, "public_key", lambda: key.public_key().public_bytes_raw().hex())
    signed = upgrade.sign_index({
        "channel": "stable", "latest_version": "v9.0.0", "file_size": 42,
        "download_url": "https://gitee.com/launcher.zip", "sha256": "1" * 64,
    }, key)
    if failed == "test":
        service.set_channel("test")
    first = {"404": HTTPError(service.GITHUB_INDEX, 404, "Missing", {}, None),
             "incomplete": IncompleteRead(b"partial", 10),
             "bad_status": BadStatusLine("invalid"),
             "bad_json": JSONDecodeError("invalid", "{", 1),
             "bad_signature": {**signed, "signature": "00"}}.get(failed, TimeoutError())
    fetch = Mock(side_effect=[first, signed])
    monkeypatch.setattr(service, "_fetch_update_payload", fetch)
    result = service.check_update()
    urls = [call.args[0] for call in fetch.call_args_list]
    if failed == "test":
        assert result is None and urls == [service.get_test_channel_url()]
    elif failed in ("bad_signature", "bad_json"):
        assert result is None and urls == [service.GITHUB_INDEX]
    else:
        assert result["latest"] == "v9.0.0"
        assert urls == [service.GITHUB_INDEX, service.UPDATE_SOURCES["stable"]]


def test_interrupted_replacement_recovers_next_start(tmp_path):
    exe = tmp_path / upgrade.EXE
    exe.write_bytes(b"MZold")
    archive = tmp_path / "update.zip"
    make_zip(archive)
    upgrade.prepare(exe, archive, hashlib.sha256(archive.read_bytes()).hexdigest())

    def interrupted(*args):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        upgrade.install(exe, interrupted, lambda _: pytest.fail("Unexpected restart"))
    assert exe.read_bytes() == b"MZnew"
    calls = []
    assert not upgrade.install(exe, lambda *_: pytest.fail("Interrupted update retried"), calls.append)
    assert calls == [exe]
    assert exe.read_bytes() == b"MZold"
    assert not (tmp_path / upgrade.WRAPPER).exists()


def test_gui_readiness_requires_expected_token_and_version(tmp_path, monkeypatch):
    from core.version import LAUNCHER_VERSION

    exe = tmp_path / upgrade.EXE
    archive = tmp_path / "update.zip"
    make_zip(archive)
    upgrade.prepare(exe, archive, hashlib.sha256(archive.read_bytes()).hexdigest(), LAUNCHER_VERSION)
    job = upgrade._job(exe)
    state = upgrade._read_state(job)
    monkeypatch.setenv(upgrade.TRIAL_TOKEN, "unrelated")
    upgrade.mark_gui_ready(exe)
    assert not upgrade._is_ready(job, state["token"])
    upgrade._write_state(job, {**state, "version": "v0.1.0", "phase": "applying"})
    monkeypatch.setenv(upgrade.TRIAL_TOKEN, state["token"])
    upgrade.mark_gui_ready(exe)
    assert not upgrade._is_ready(job, state["token"])
    upgrade._write_state(job, {**state, "phase": "applying"})
    monkeypatch.setenv(upgrade.TRIAL_TOKEN, state["token"])
    upgrade.mark_gui_ready(exe)
    assert upgrade._is_ready(job, state["token"])


def test_start_pending_streams_worker_without_windows_copy_fast_path(tmp_path, monkeypatch):
    exe = tmp_path / upgrade.EXE
    exe.write_bytes(b"MZcurrent")
    archive = tmp_path / "update.zip"
    make_zip(archive)
    upgrade.prepare(exe, archive, hashlib.sha256(archive.read_bytes()).hexdigest(), "v1.0.22")
    calls = []

    def fast_copy(*args, **kwargs):
        pytest.fail("Enigma cannot fast-copy its running image")

    def launch(argv, **kwargs):
        calls.append((argv, kwargs))
        assert argv[0].read_bytes() == exe.read_bytes()

    monkeypatch.setattr(upgrade.shutil, "copy2", fast_copy)
    monkeypatch.setattr(upgrade.subprocess, "Popen", launch)
    assert upgrade.start_pending(exe)
    argv, kwargs = calls[0]
    assert argv[1:3] == [upgrade.WORKER_ARG, exe]
    assert kwargs["cwd"] == tmp_path


def test_current_executable_uses_physical_process_image(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    import psutil

    physical_exe = tmp_path / upgrade.EXE
    physical_exe.write_bytes(b"MZlauncher")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
    monkeypatch.setattr(psutil, "Process", lambda: SimpleNamespace(exe=lambda: str(physical_exe)))
    assert upgrade.current_executable() == physical_exe.resolve()


@pytest.mark.parametrize("settings, mirror_host", [
    ({}, "gh-proxy.com"),
    ({"git_proxy_mode": "custom", "git_proxy_url": "https://mirror.example.org"}, "mirror.example.org"),
    ({"git_proxy_mode": "custom", "git_proxy_url": "http://insecure.example.org"}, "gh-proxy.com"),
])
def test_release_download_sources_include_direct_and_github_mirror(settings, mirror_host):
    from types import SimpleNamespace
    from services.launcher_update_service import LauncherUpdateService

    github = "https://github.com/owner/repo/releases/download/v1.0.22/launcher.zip"
    gitee = "https://gitee.com/owner/repo/releases/download/v1.0.22/launcher.zip"
    service = LauncherUpdateService(SimpleNamespace(config={"proxy_settings": settings}))
    sources = service.download_sources({"download_url": github, "backup_urls": [gitee, github]})
    assert sources == [
        ("Gitee", gitee),
        ("GitHub（直连）", github),
        (f"GitHub 镜像（{mirror_host}）", f"https://{mirror_host}/{github}"),
    ]
    assert service.download_sources({"download_url": gitee}) == [("Gitee", gitee)]
    assert service.download_sources({"download_url": github})[0] == ("GitHub（直连）", github)
