"""伴生服务页的状态轮询**不能在 UI 线程**做端口探测。

2026-11-19（issue: 连续切页十多次会卡一下才响应）：stall_probe 抓到主线程
栈顶是

    h3_page._poll_status → _detect_state → manager.is_running → _try_adopt
      → h3_runtime.owned_listener → probe.find_pids_by_port_safe
        → subprocess.run(netstat)          ← 同步子进程，几百 ms

即：三个伴生服务页（h3 / openjutsu / webui）的 5 秒轮询定时器在 **UI 主线程**
做端口探测 → 每 5 秒把主线程堵一次 → 用户点切换时点击事件排在队列后面。

修法：探测放后台线程，算好状态后 invokeMethod 回主线程应用。这里锁住
「_detect_state 不在 UI 线程跑」+「结果回到 UI 线程应用」两个行为。
"""
import os
import sys
import threading
import time
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from PyQt5 import QtWidgets  # noqa: E402


@pytest.mark.parametrize("target, jobs, accepted", [(None, None, False),
                                                   (("active", 42, 8188), True, False),
                                                   (("active", 42, 8188), None, False),
                                                   (("active", 42, 8188), False, False),
                                                   (("active", 42, 8188), False, True)])
def test_h3_engine_completion_prompt(target, jobs, accepted, monkeypatch):
    from ui_qt.pages.h3_page import H3Page, DialogHelper

    page = MagicMock()
    page.app.config = {"active_env_id": "active"}
    info, confirm = MagicMock(), MagicMock(return_value=accepted)
    monkeypatch.setattr(DialogHelper, "show_info", info)
    monkeypatch.setattr(DialogHelper, "show_confirmation", confirm)
    H3Page._prompt_engine_reload(page, (target, jobs), "H3 Engine 已安装。")

    if target is None:
        assert "下次启动 ComfyUI 时将加载 H3 节点" in info.call_args.args[2]
    elif jobs is True:
        assert "任务结束后再重启" in info.call_args.args[2]
    elif jobs is None:
        assert "无法确认" in info.call_args.args[2]
    else:
        assert "重启后即可在短剧工作台制作视频" in confirm.call_args.args[2]
        assert confirm.call_args.kwargs["yes_text"] == "重启 ComfyUI"
        assert confirm.call_args.kwargs["no_text"] == "稍后"

    if accepted:
        page.app.process_manager.restart_comfyui_when_idle.assert_called_once()
    else:
        page.app.process_manager.restart_comfyui_when_idle.assert_not_called()
    if target is None or jobs is not False:
        confirm.assert_not_called()


@pytest.mark.parametrize("action, result, state, message", [
    ("install", {"ok": True}, "ready", "H3 Engine 已安装。"),
    ("install", {"ok": True}, "no_deps", None),
    ("install", {"ok": False}, "not_installed", None),
    ("setup", {"ok": True}, "ready", "H3 Engine 已安装。"),
    ("update", {"ok": True, "updated": True}, "ready", "H3 Engine 已更新。"),
    ("update", {"ok": True, "updated": False}, "ready", None),
])
def test_h3_maintenance_invokes_reload_prompt(action, result, state, message):
    from ui_qt.pages.h3_page import H3Page

    page = MagicMock()
    page._is_busy.return_value = False
    page._availability.return_value = {"available": True}
    page._env_paths.return_value = {}
    page._state = state
    page.app.process_manager.inspect_comfyui_queue.return_value = (None, None)
    page._check_engine_reload.side_effect = lambda changed: H3Page._check_engine_reload(page, changed)
    page._run_with_progress.side_effect = lambda title, runner, done: done(runner(None))
    getattr(page._mgr.return_value, action).return_value = result

    with patch("ui_qt.pages.h3_page.DialogHelper.show_info") as info:
        {"install": H3Page._download_h3, "setup": H3Page._setup_deps,
         "update": H3Page._on_update_clicked}[action](page)
        if action == "update" and not result["updated"]:
            assert "已是最新" in info.call_args.args[1]

    if message:
        page._prompt_engine_reload.assert_called_once_with((None, None), message)
    else:
        page._prompt_engine_reload.assert_not_called()


@pytest.fixture(scope="module")
def qt_app():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    yield app


def _pump(seconds=1.5):
    app = QtWidgets.QApplication.instance()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)


def _stub_theme():
    tm = MagicMock()
    tm.register_listener = lambda *_a, **_k: None
    styles = MagicMock()
    styles.c.dark = False
    styles._px = lambda b: b
    styles._pt = lambda b: b
    styles.content_style_light.return_value = ""
    styles.content_style_dark.return_value = ""
    for name in ("primary_button_style", "secondary_button_style",
                 "destructive_button_style", "destructive_outline_button_style",
                 "link_button_style", "input_style"):
        getattr(styles, name).return_value = ""
    tm.styles = styles
    tm.colors = {}
    return tm


def _build_page(cls, qt_app):
    """真构造页面（invokeMethod 需要有效的 QObject），把探测换成记录线程的替身。"""
    page = cls(app=None, theme_manager=_stub_theme())
    main_thread = threading.get_ident()
    seen = {}

    def _fake_detect_state():
        seen["thread"] = threading.get_ident()
        return "ready"

    page._detect_state = _fake_detect_state
    page._is_busy = lambda: False
    page._poll_inflight = False
    page._state = "init"
    return page, main_thread, seen


@pytest.mark.parametrize("module_name,cls_name", [
    ("ui_qt.pages.h3_page", "H3Page"),
    ("ui_qt.pages.openjutsu_page", "OpenjutsuPage"),
    ("ui_qt.pages.webui_page", "WebuiPage"),
])
def test_poll_status_runs_detection_off_ui_thread(qt_app, module_name, cls_name):
    import importlib
    mod = importlib.import_module(module_name)
    cls = getattr(mod, cls_name)
    page, main_thread, seen = _build_page(cls, qt_app)

    with patch.object(cls, "_start_log_tail", lambda self: None):
        page._poll_status()
    _pump(1.5)

    assert "thread" in seen, "探测没跑起来"
    assert seen["thread"] != main_thread, \
        "状态探测跑在 UI 主线程上了（会阻塞界面：切页卡一下才响应）"


@pytest.mark.parametrize("module_name,cls_name", [
    ("ui_qt.pages.h3_page", "H3Page"),
    ("ui_qt.pages.openjutsu_page", "OpenjutsuPage"),
    ("ui_qt.pages.webui_page", "WebuiPage"),
])
def test_poll_status_applies_state_on_ui_thread(qt_app, module_name, cls_name):
    """后台算出的状态要回到 UI 线程应用（invokeMethod 投递）。"""
    import importlib
    mod = importlib.import_module(module_name)
    cls = getattr(mod, cls_name)
    page, main_thread, seen = _build_page(cls, qt_app)

    with patch.object(cls, "_start_log_tail", lambda self: None):
        page._poll_status()
    _pump(1.5)

    assert getattr(page, "_state", None) == "ready", "探测结果没被应用"
