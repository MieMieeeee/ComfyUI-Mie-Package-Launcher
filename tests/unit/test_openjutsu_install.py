from io import BytesIO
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
