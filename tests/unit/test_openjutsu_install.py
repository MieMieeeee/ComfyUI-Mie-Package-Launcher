from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from core.companion import installer, openjutsu_runtime as runtime
from core.companion.manager import CompanionServiceManager


def _environment(tmp_path):
    (tmp_path / "ComfyUI").mkdir()
    (tmp_path / "ComfyUI/main.py").touch()
    (tmp_path / "python_embeded").mkdir()
    (tmp_path / "python_embeded/python.exe").touch()
    app = SimpleNamespace(_cwd=tmp_path, config={"paths": {
        "comfyui_root": str(tmp_path),
        "python_path": "python_embeded/python.exe",
    }})
    return app, runtime.resolve_paths(app)


def _source(root):
    root.mkdir()
    for name in ("package.json", "package-lock.json", "patch_proxy.py"):
        (root / name).write_text("{}", encoding="utf-8")


def test_install_publishes_only_a_complete_checkout_and_can_retry(tmp_path, monkeypatch):
    app, paths = _environment(tmp_path)
    calls = []
    attempts = iter([False, True])

    def clone(app, root, **options):
        assert options["repo_url"] == runtime.OPENJUTSU_UPSTREAM
        assert not paths["root"].exists()
        _source(root)
        return {"ok": True}

    def setup(app, stage, **options):
        assert stage["root"] != paths["root"]
        assert stage["proxy_site"].parent == stage["root"]
        assert stage["py"] == paths["py"]
        calls.append(stage["root"])
        ok = next(attempts)
        return {"ok": ok, "error": None if ok else "build failed"}

    monkeypatch.setattr(installer, "clone_service", clone)
    monkeypatch.setattr(runtime, "setup", setup, raising=False)
    manager = CompanionServiceManager(app, "openjutsu")
    assert not manager.install()["ok"]
    assert not paths["root"].exists()
    assert not calls[0].exists()
    assert manager.install()["ok"]
    assert (paths["root"] / "patch_proxy.py").exists()


def test_install_preserves_an_unrecognized_nonempty_directory(tmp_path, monkeypatch):
    app, paths = _environment(tmp_path)
    paths["root"].mkdir()
    existing = paths["root"] / ".env.local"
    existing.write_text("user settings", encoding="utf-8")
    monkeypatch.setattr(installer, "clone_service", lambda *a, **k: None)
    result = CompanionServiceManager(app, "openjutsu").install()
    assert not result["ok"] and "目录" in result["error"]
    assert existing.read_text(encoding="utf-8") == "user settings"


def test_portable_node_rejects_unverified_archive(tmp_path, monkeypatch):
    _, paths = _environment(tmp_path)
    monkeypatch.setattr(runtime, "urlopen", lambda *a, **k: BytesIO(b"invalid"), raising=False)
    result = runtime._ensure_portable_node(paths)
    assert not result["ok"] and "SHA-256" in result["error"]
    assert not (tmp_path / "node").exists()


def test_setup_can_retry_and_preserves_local_settings(tmp_path, monkeypatch):
    app, paths = _environment(tmp_path)
    root = paths["root"]
    _source(root)
    (root / ".env.example").write_text("example", encoding="utf-8")
    local_settings = root / ".env.local"
    local_settings.write_text("user settings", encoding="utf-8")
    for path in (paths["node_exe"], paths["npm_cli"]):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    (root / "node_modules/next").mkdir(parents=True)
    paths["proxy_site"].mkdir()
    monkeypatch.setattr(runtime, "_probe_import", lambda *a, **k: True)
    for step in ("_npm", "_pip_target_upgrade", "_rerun_patch"):
        monkeypatch.setattr(runtime, step, lambda *a, **k: {"ok": True})

    def failed_build(*a, **k):
        return {"ok": False, "log": "SecurityFatalError", "error": "exit 1"}

    monkeypatch.setattr(runtime, "_npm_run", failed_build)
    manager = CompanionServiceManager(app, "openjutsu")
    outcome = manager.setup()
    assert not outcome["ok"] and "Next.js" in outcome["error"]
    assert not runtime.check_deps(paths)["ok"]

    def successful_build(*a, **k):
        (root / ".next").mkdir()
        (root / ".next/BUILD_ID").touch()
        return {"ok": True}

    monkeypatch.setattr(runtime, "_npm_run", successful_build)
    assert manager.setup()["ok"]
    assert runtime.check_deps(paths)["ok"]
    assert local_settings.read_text(encoding="utf-8") == "user settings"


def test_openjutsu_lan_requires_password_and_keeps_proxy_on_loopback(tmp_path, monkeypatch):
    app, _ = _environment(tmp_path)
    app.config["launch_options"] = {"listen_all": True}
    app.config["proxy_settings"] = {
        "hf_mirror_mode": "自定义", "hf_mirror_url": "https://hf.example",
        "pypi_proxy_mode": "custom", "pypi_proxy_url": "https://pip.example/simple",
    }
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local-appdata"))
    monkeypatch.delenv("OPENJUTSU_PASSWORD", raising=False)
    paths = runtime.resolve_paths(app)
    monkeypatch.setattr(runtime, "_lan_password_configured", lambda *a: False, raising=False)
    app_cmd, env, _ = runtime.build_app_cmd(paths, 8198, 8197, 18288)
    assert app_cmd[-2:] == ["--hostname", "127.0.0.1"]
    assert "OPENJUTSU_PASSWORD" not in env
    assert not (tmp_path / "local-appdata").exists()
    local_cmd, local_env, _ = runtime.build_app_cmd(dict(paths, listen_all=False), 8198, 8197, 18288)
    assert local_cmd[-2:] == ["--hostname", "127.0.0.1"]
    assert "OPENJUTSU_PASSWORD" not in local_env
    monkeypatch.setattr(runtime, "_lan_password_configured", lambda *a: True)
    app_cmd, env, _ = runtime.build_app_cmd(paths, 8198, 8197, 18288)
    assert app_cmd[-2:] == ["--hostname", "0.0.0.0"]
    assert "OPENJUTSU_PASSWORD" not in env  # Next.js 继续按原样加载用户配置的密码。
    assert env["HF_ENDPOINT"] == "https://hf.example"
    assert env["PIP_INDEX_URL"] == "https://pip.example/simple"
    assert env["COMFY_BASE_URL"] == "http://127.0.0.1:8197"
    proxy, _, _ = runtime.build_proxy_cmd(paths, 8197, 18288)
    assert proxy[proxy.index("--host") + 1] == "127.0.0.1"


def test_lan_password_probe_uses_script_and_exit_status(tmp_path, monkeypatch):
    _, paths = _environment(tmp_path)

    def run(cmd, env, cwd, timeout):
        assert len(cmd) == 2 and cmd[1].endswith(".cjs")
        assert Path(cmd[1]).is_file()
        assert Path(cwd) == paths["root"]
        return {"ok": False, "returncode": 21, "log": "unrelated Node output"}

    monkeypatch.setattr(runtime, "_run_logged", run)
    assert runtime._lan_password_configured(paths, {}) is False


def test_openjutsu_child_captures_output_without_inheriting_gui_stdin(tmp_path, monkeypatch):
    def run(cmd, **kwargs):
        if kwargs.get("stdin") != runtime.subprocess.DEVNULL:
            raise OSError(6, "invalid standard handle")
        assert kwargs["capture_output"] is True
        return SimpleNamespace(returncode=21, stdout="", stderr="")

    monkeypatch.setattr(runtime.subprocess, "run", run)
    result = runtime._run_logged(["node.exe", "check-password.cjs"], {}, str(tmp_path), 8)
    assert result["returncode"] == 21


def test_openjutsu_update_uses_current_github_mirror(tmp_path, monkeypatch):
    app, paths = _environment(tmp_path)
    app.resolve_git = lambda: ("git", "ready")
    app.config["proxy_settings"] = {
        "git_proxy_mode": "custom", "git_proxy_url": "https://new.example",
    }
    _source(paths["root"])
    (paths["root"] / ".git").mkdir()
    calls = []

    def git(argv, **kwargs):
        calls.append(argv)
        origin = "https://gh-proxy.com/https://github.com/example/openjutsu.git"
        return SimpleNamespace(returncode=0, stdout=origin if argv[3] == "remote" else "", stderr="")

    monkeypatch.setattr(runtime, "run_hidden", git)
    assert runtime._git_fetch_reset(app, paths["root"])["ok"]
    assert all(argv[0] == "git" for argv in calls)
    fetched = next(argv for argv in calls if "fetch" in argv)
    assert fetched[4] == "https://new.example/https://github.com/example/openjutsu.git"
