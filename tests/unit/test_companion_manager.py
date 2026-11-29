"""Tests for core.companion.manager.CompanionServiceManager (fake runtime, 不真 spawn).

生命周期门槛 (7/8/6/端口占用) / already_running / 幽灵自愈 / 收养 / stop 幂等.
真 spawn 的完整链路在 tests/e2e/test_companion_lifecycle_e2e.py.
"""
from __future__ import annotations

import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest


def _mk_pkg(tmp_path: Path, env="openjutsu") -> Path:
    pkg = tmp_path / "pkg"
    root = pkg / env
    root.mkdir(parents=True)
    (root / "package.json").write_text("{}", encoding="utf-8")
    (root / "patch_proxy.py").write_text("# patch", encoding="utf-8")
    return pkg


def _app(tmp_path: Path, pkg: Path, ports: dict) -> SimpleNamespace:
    cfg = {
        "environments": [
            {"id": "env_a", "comfyui_root": str(pkg), "python_path": "py"},
        ],
        "active_env_id": "env_a",
        "services": {"openjutsu": {"proxy_port": ports["proxy"], "app_port": ports["app"]}},
    }
    return SimpleNamespace(
        _cwd=str(tmp_path), config=cfg,
        logger=type("L", (), {"info": lambda *a, **kw: None,
                              "warning": lambda *a, **kw: None})(),
    )


def _free_ports(n: int = 2) -> list:
    """拿 n 个当前空闲端口 (bind 后立刻关; 测试内占用风险可接受)."""
    socks, ports = [], []
    for _ in range(n):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        socks.append(s)
        ports.append(s.getsockname()[1])
    for s in socks:
        s.close()
    return ports


def _fake_runtime(paths: dict, *, deps_ok=True):
    """假 runtime: 不真跑命令 (gating 测试到不了 spawn)."""
    def build_step_cmd(p):
        return [sys.executable, "-c", "pass"], {}, str(p["root"])

    def build_proxy_cmd(p, port, comfy_port):
        return [sys.executable, "-c", "pass"], {}, str(p["root"])

    def build_app_cmd(p, app_port, proxy_port, comfy_port):
        return [sys.executable, "-c", "pass"], {}, str(p["root"])

    return SimpleNamespace(
        resolve_paths=lambda app, env_id=None: dict(paths, env_id="env_a"),
        check_deps=lambda p, **kw: {"ok": deps_ok, "missing": [] if deps_ok else ["node"],
                                    "available": [] if deps_ok else []},
        build_step_cmd=build_step_cmd,
        build_proxy_cmd=build_proxy_cmd,
        build_app_cmd=build_app_cmd,
        comfyui_port=lambda app: 8188,
        update=lambda app, p, on_progress=None: {"ok": True, "updated": True},
    )


def _mgr(app):
    from core.companion.manager import CompanionServiceManager
    return CompanionServiceManager(app, "openjutsu")


@pytest.mark.parametrize("service_id, user_file", [
    ("openjutsu", ".env.local"),
    ("h3-engine", "asset_library/project.json"),
])
def test_remove_moves_install_out_of_service_path_and_keeps_user_files(tmp_path, monkeypatch, service_id, user_file):
    from core.companion import registry
    from core.companion.manager import CompanionServiceManager

    pkg = _mk_pkg(tmp_path)
    app = _app(tmp_path, pkg, dict(zip(("proxy", "app"), _free_ports())))
    manager = CompanionServiceManager(app, service_id)
    root = pkg / manager.spec.root
    for marker in manager.spec.entry_markers:
        entry = root / marker
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.touch()
    user_data = root / user_file
    user_data.parent.mkdir(parents=True, exist_ok=True)
    user_data.write_text("local settings", encoding="utf-8")
    monkeypatch.setattr(manager, "_find_live_processes", lambda: [])
    monkeypatch.setattr(manager, "_matching_listeners", lambda ports: [])
    monkeypatch.setattr(manager, "_comfyui_running", lambda: False)

    result = manager.remove(expected_root=root)

    assert result["ok"], result
    backup = Path(result["backup_path"])
    assert backup.is_relative_to(pkg / "launcher" / "removed-services")
    assert (backup / user_file).read_text(encoding="utf-8") == "local settings"
    assert not registry.availability(app, manager.spec)["available"]
    assert not root.exists()


def test_remove_refuses_changed_target_and_running_service(tmp_path, monkeypatch):
    pkg = _mk_pkg(tmp_path)
    manager = _mgr(_app(tmp_path, pkg, dict(zip(("proxy", "app"), _free_ports()))))
    root = pkg / "openjutsu"
    monkeypatch.setattr(manager, "_find_live_processes", lambda: [])
    assert manager.remove(expected_root=pkg / "another-service")["ok"] is False
    monkeypatch.setattr(manager, "_find_live_processes", lambda: [{"pid": 42, "role": "app"}])
    assert manager.remove(expected_root=root)["ok"] is False
    assert root.is_dir()
    assert not (pkg / "launcher" / "removed-services").exists()


def test_h3_remove_requires_comfyui_to_stop(tmp_path, monkeypatch):
    from core.companion.manager import CompanionServiceManager

    pkg = _mk_pkg(tmp_path)
    manager = CompanionServiceManager(_app(tmp_path, pkg, dict(zip(("proxy", "app"), _free_ports()))),
                                      "h3-engine")
    root = pkg / manager.spec.root
    root.mkdir(parents=True)
    monkeypatch.setattr(manager, "_find_live_processes", lambda: [])
    monkeypatch.setattr(manager, "_matching_listeners", lambda ports: [])
    monkeypatch.setattr(manager, "_comfyui_running", lambda: True)
    result = manager.remove(expected_root=root)
    assert not result["ok"] and "ComfyUI" in result["error"]
    assert root.is_dir()


# ---------------- start 门槛 ----------------

def test_start_not_installed_exit7(tmp_path):
    pkg = _mk_pkg(tmp_path)
    (pkg / "openjutsu" / "package.json").unlink()  # 缺 marker
    app = _app(tmp_path, pkg, {"proxy": 18189, "app": 13000})
    m = _mgr(app)
    res = m.start()
    assert res["ok"] is False
    assert res["exit_code"] == 7
    assert "未安装" in res["error"]


def test_start_deps_missing_exit8(tmp_path):
    pkg = _mk_pkg(tmp_path)
    app = _app(tmp_path, pkg, {"proxy": 18189, "app": 13000})
    m = _mgr(app)
    paths = {"pkg_root": pkg, "root": pkg / "openjutsu",
             "node_exe": pkg / "node/node.exe", "npm_cli": pkg / "node/npm.js",
             "py": sys.executable, "proxy_site": pkg / "openjutsu/.proxy-site"}
    with patch.object(type(m), "_runtime", return_value=_fake_runtime(paths, deps_ok=False)):
        res = m.start()
    assert res["ok"] is False
    assert res["exit_code"] == 8
    assert "依赖缺失" in res["error"]


def test_start_requires_comfyui_exit6(tmp_path):
    pkg = _mk_pkg(tmp_path)
    app = _app(tmp_path, pkg, {"proxy": 18189, "app": 13000})
    m = _mgr(app)
    paths = {"pkg_root": pkg, "root": pkg / "openjutsu",
             "node_exe": pkg / "node/node.exe", "npm_cli": pkg / "node/npm.js",
             "py": sys.executable, "proxy_site": pkg / "openjutsu/.proxy-site"}
    with patch.object(type(m), "_runtime", return_value=_fake_runtime(paths)), \
            patch.object(type(m), "_comfyui_running", return_value=False):
        res = m.start()
    assert res["ok"] is False
    assert res["exit_code"] == 6
    assert "ComfyUI 未运行" in res["error"]


def test_start_port_in_use(tmp_path):
    pkg = _mk_pkg(tmp_path)
    p1, _p2 = _free_ports(2)
    app = _app(tmp_path, pkg, {"proxy": p1, "app": _p2})
    m = _mgr(app)
    paths = {"pkg_root": pkg, "root": pkg / "openjutsu",
             "node_exe": pkg / "node/node.exe", "npm_cli": pkg / "node/npm.js",
             "py": sys.executable, "proxy_site": pkg / "openjutsu/.proxy-site"}
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", p1))
    blocker.listen(1)
    try:
        with patch.object(type(m), "_runtime", return_value=_fake_runtime(paths)), \
                patch.object(type(m), "_comfyui_running", return_value=True):
            res = m.start()
    finally:
        blocker.close()
    assert res["ok"] is False
    assert res.get("port_in_use") is True
    assert str(p1) in res["error"]


# ---------------- already_running / 幽灵 / 收养 ----------------

def test_start_already_running_short_circuits(tmp_path):
    pkg = _mk_pkg(tmp_path)
    app = _app(tmp_path, pkg, {"proxy": 18189, "app": 13000})
    m = _mgr(app)
    # 写一个「活 PID + 身份通过」的 pidstore (身份 mock 成真, pid 用测试自身)
    from core.companion import pidstore
    pidstore.write(m._pidfile_path(), "openjutsu",
                   [{"pid": 4321, "role": "proxy"}, {"pid": 4322, "role": "app"}],
                   {"proxy": 18189, "app": 13000}, None, env_id="env_a")
    with patch("core.companion.proctree.is_service_pid", return_value=True), \
            patch("core.companion.pidstore.is_alive", return_value=True), \
            patch("core.companion.manager._port_listening", return_value=True), \
            patch("core.probe.find_pids_by_port_safe",
                  side_effect=lambda port: {"18189": [4321], "13000": [4322]}[port]):
        res = m.start()
    assert res["ok"] is True
    assert res["already_running"] is True
    assert res["exit_code"] == 0


def test_openjutsu_start_retries_after_status_releases_lock(tmp_path):
    pkg = _mk_pkg(tmp_path)
    m = _mgr(_app(tmp_path, pkg, {"proxy": 18189, "app": 13000}))
    with patch("core.companion.manager.SingletonLock") as lock, \
            patch("core.companion.manager.time.sleep"), \
            patch.object(m, "_start", return_value={"ok": True}):
        lock.return_value.acquire.side_effect = (False, True)
        assert m.start()["ok"]
        assert lock.return_value.acquire.call_count == 2


@pytest.mark.parametrize("port", [8188, 18288])
def test_openjutsu_commands_share_comfyui_target(tmp_path, port):
    pkg = _mk_pkg(tmp_path)
    app = _app(tmp_path, pkg, {"proxy": 18189, "app": 13000})
    app.config["launch_options"] = {"default_port": port}
    m = _mgr(app)
    _, proxy, web = m._build_steps(m._paths(), m._ports())
    url = f"http://127.0.0.1:{port}"
    assert proxy["cmd"][proxy["cmd"].index("--comfyui") + 1] == url
    assert web["env"]["COMFYUI_URL"] == url
    assert web["env"]["COMFY_BASE_URL"] == "http://127.0.0.1:18189"


def test_openjutsu_python_is_relative_to_selected_package(tmp_path):
    a = _mk_pkg(tmp_path / "a")
    b = _mk_pkg(tmp_path / "b")
    python_rel = "python_embeded/python.exe"
    for root in (a, b):
        (root / python_rel).parent.mkdir()
        (root / python_rel).touch()
    app = _app(tmp_path, a, {"proxy": 18189, "app": 13000})
    app.config["environments"].append(
        {"id": "env_b", "comfyui_root": str(b), "python_path": python_rel})
    from core.companion.openjutsu_runtime import resolve_paths
    with patch("utils.paths.stable_project_root", return_value=a):
        assert resolve_paths(app, "env_b")["py"] == b / python_rel


def test_openjutsu_uses_running_comfyui_port_for_selected_environment(tmp_path):
    from core.cli import pidfile

    pkg = _mk_pkg(tmp_path)
    app = _app(tmp_path, pkg, {"proxy": 18189, "app": 13000})
    app.config["launch_options"] = {"default_port": 8188}
    pidfile.write(pidfile.default_path(app._cwd), 1234, 18288, None, env_id="env_a")
    m = _mgr(app)
    with patch.object(pidfile, "is_alive", return_value=True), \
            patch("core.companion.proctree.is_service_pid", return_value=True), \
            patch("core.probe.find_pids_by_port_safe", return_value=[1234]) as listeners, \
            patch("core.probe.is_http_reachable", return_value=True) as probe:
        assert m._comfyui_running()
        listeners.assert_called_once_with("18288")
        probe.assert_called_once_with(app, port=18288)
        _, proxy, web = m._build_steps(m._paths(), m._ports())
        assert "http://127.0.0.1:18288" in proxy["cmd"]
        assert web["env"]["COMFYUI_URL"] == "http://127.0.0.1:18288"


@pytest.mark.parametrize("entry,cwd,belongs", [
    ("ComfyUI/main.py", ".", True),
    ("main.py", "ComfyUI", True),
    ("ComfyUI/main.py", "../another_package", False),
])
def test_openjutsu_checks_comfyui_package_for_manual_launch(tmp_path, entry, cwd, belongs):
    pkg = _mk_pkg(tmp_path)
    app = _app(tmp_path, pkg, {"proxy": 18189, "app": 13000})
    with patch("core.companion.proctree._pid_context",
               return_value=(f"python -s {entry}".lower(), str((pkg / cwd).resolve()).lower())), \
            patch("core.probe.find_pids_by_port_safe", return_value=[1234]), \
            patch("core.probe.is_http_reachable", return_value=True):
        assert _mgr(app)._comfyui_running(18288) is belongs


def test_status_ghost_pidstore_selfheals(tmp_path):
    """pidstore 指向死 PID → status 判未跑 + 顺手清 pidfile (幽灵自愈)."""
    pkg = _mk_pkg(tmp_path)
    app = _app(tmp_path, pkg, {"proxy": 18189, "app": 13000})
    m = _mgr(app)
    from core.companion import pidstore
    p = m._pidfile_path()
    pidstore.write(p, "openjutsu", [{"pid": 999999, "role": "proxy"}],
                   {"proxy": 18189, "app": 13000}, None, env_id="env_a")
    with patch("core.companion.manager._port_listening", return_value=False):
        s = m.status()
    assert s["running"] is False
    assert not p.exists()  # 幽灵清理


def test_status_adoption_when_ports_owned_by_service(tmp_path):
    """pidstore 失联 + 端口被身份校验过的进程占 → 收养重写 pidstore."""
    pkg = _mk_pkg(tmp_path)
    app = _app(tmp_path, pkg, {"proxy": 18189, "app": 13000})
    m = _mgr(app)
    fake_pids = {18189: [4321], 13000: [4322]}  # 两端口各自的身份校验过占用者
    with patch("core.probe.find_pids_by_port_safe",
               side_effect=lambda port: fake_pids.get(int(port), [])), \
            patch("core.companion.proctree.is_our_pid", return_value=True), \
            patch("core.companion.proctree.is_service_pid", return_value=True), \
            patch("core.companion.pidstore.is_alive", return_value=True), \
            patch("core.companion.manager._port_listening", return_value=True):
        s = m.status()
    assert s["running"] is True
    assert s["ready"] is True
    raw = m._raw_store()
    assert raw is not None
    assert [e["pid"] for e in raw["processes"]] == [4321, 4322]


def test_status_no_adoption_when_port_foreign(tmp_path):
    """端口被无关节程占 → 不收养, 不误报 running."""
    pkg = _mk_pkg(tmp_path)
    app = _app(tmp_path, pkg, {"proxy": 18189, "app": 13000})
    m = _mgr(app)
    with patch("core.probe.find_pids_by_port_safe",
               side_effect=lambda port: [4321]), \
            patch("core.companion.proctree.is_our_pid", return_value=False):
        s = m.status()
    assert s["running"] is False
    assert m._raw_store() is None


# ---------------- stop / status 基线 ----------------

def test_stop_idempotent_when_not_running(tmp_path):
    pkg = _mk_pkg(tmp_path)
    app = _app(tmp_path, pkg, {"proxy": 18189, "app": 13000})
    m = _mgr(app)
    res = m.stop()
    assert res["ok"] is True
    assert res["residual_ports"] == []


def test_status_shape_not_running(tmp_path):
    pkg = _mk_pkg(tmp_path)
    app = _app(tmp_path, pkg, {"proxy": 18189, "app": 13000})
    m = _mgr(app)
    s = m.status()
    assert s["service_id"] == "openjutsu"
    assert s["running"] is False
    assert s["ready"] is False
    assert s["ports"]["proxy"]["port"] == 18189
    assert s["ports"]["app"]["port"] == 13000
    assert s["url"] == "http://127.0.0.1:13000"  # browser_url_role=app


def test_manager_rejects_webui_legacy():
    from core.companion.manager import CompanionServiceManager
    with pytest.raises(ValueError, match="webui 老五件套"):
        CompanionServiceManager(SimpleNamespace(_cwd=".", config={}), "webui")
