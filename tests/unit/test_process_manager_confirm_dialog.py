"""ProcessManager 启动中/端口占用确认框走 DialogHelper(统一弹窗风格)."""
# 本测试验证:
#   1. _ask_yes_no 走 DialogHelper.show_confirmation, 不再调 QMessageBox.question.
#   2. default=True / False 透传 DialogHelper 返回值.
#   3. destructive / yes_text / no_text 显式传参时透传 DialogHelper.
#   4. ProcessEvent 在 dialog 调用前 emit (保持事件总线契约).
#   5. headless 模式直接返回 default, 不调 dialog 也不调 QMessageBox.
#   6. DialogHelper 不可用时 (import 失败) 走 default 兜底.
from unittest.mock import MagicMock, patch

import pytest

from core.process_manager import ProcessManager


def _make_pm(headless=False):
    app = MagicMock()
    app.headless = headless
    app.big_btn = MagicMock()
    app.root = MagicMock(name="RootWindow")
    return app, ProcessManager(app)


@pytest.mark.parametrize("data, jobs", [
    ({"queue_running": [], "queue_pending": []}, False),
    ({"queue_running": [[0, "running"]], "queue_pending": []}, True),
    ({"queue_running": [], "queue_pending": [[1, "pending"]]}, True),
    ({"queue_running": []}, None),
])
def test_comfyui_queue_requires_both_job_lists(monkeypatch, data, jobs):
    import io
    import json
    from core import probe

    opener = MagicMock()
    opener.open.return_value = io.BytesIO(json.dumps(data).encode())
    monkeypatch.setattr(probe, "build_opener", lambda proxy: opener)
    assert probe.comfyui_queue_has_jobs(8192) is jobs
    opener.open.assert_called_once_with("http://127.0.0.1:8192/queue", timeout=2)


def test_inspect_comfyui_queue_excludes_other_environment_pid(monkeypatch, tmp_path):
    from core import process_manager, probe
    from core.cli import pidfile

    app, pm = _make_pm()
    app._cwd = tmp_path
    app.config = {"active_env_id": "active"}
    app.get_active_paths.return_value = {"comfyui_root": str(tmp_path)}
    app.custom_port.get.return_value = "8188"
    monkeypatch.setattr(pidfile, "read", lambda _: {"pid": 42, "env_id": "other", "port": 8188})
    monkeypatch.setattr(process_manager, "find_pids_by_port_safe", lambda _: [42])
    monkeypatch.setattr(probe, "owns_comfyui_pid", lambda root, pid: True)
    queue = MagicMock()
    monkeypatch.setattr(probe, "comfyui_queue_has_jobs", queue)

    assert pm.inspect_comfyui_queue() == (None, None)
    queue.assert_not_called()


@pytest.mark.parametrize("jobs, changed, restarts, from_home", [
    (True, False, False, False), (None, False, False, False),
    (False, True, False, False), (False, False, True, False),
    (False, False, True, True), (True, False, False, True),
])
def test_restart_rechecks_instance_and_queue_before_stopping(monkeypatch, jobs, changed, restarts, from_home):
    from core import process_manager
    from core.cli import pidfile
    from core.companion import proctree

    app, pm = _make_pm()
    app._launching = False
    app._shutting_down = False
    app.config = {"active_env_id": "active"}
    app.ui_post.side_effect = lambda fn: fn()
    target = ("active", 42, 8188)
    checked_target = ("active", 43, 8188) if changed else target
    pm.inspect_comfyui_queue = MagicMock(return_value=(checked_target, jobs))
    pm.start_comfyui = MagicMock()
    pm.on_process_ended = MagicMock()
    pm.refresh_running_status_async = MagicMock()
    stop = MagicMock()
    monkeypatch.setattr(proctree, "kill_tree", stop)
    monkeypatch.setattr(pidfile, "is_alive", lambda pid: False)
    monkeypatch.setattr(process_manager.threading, "Thread",
                        lambda *, target, daemon: type("Worker", (), {"start": staticmethod(target)})())
    refused = MagicMock()

    status = MagicMock()
    pm.restart_comfyui_when_idle(None if from_home else target, refused, on_status=status)

    if restarts:
        refused.assert_not_called()
        stop.assert_called_once_with(42)
        pm.start_comfyui.assert_called_once()
        status.assert_called_once_with("starting", "")
        pm.on_start_success()
        status.assert_called_with("ready", "")
    else:
        refused.assert_called_once()
        status.assert_not_called()
        stop.assert_not_called()
        pm.start_comfyui.assert_not_called()


@pytest.mark.parametrize("phase", ["ready", "timeout", "failed", "cancelled"])
def test_service_launch_reports_only_its_own_result(phase):
    app, pm = _make_pm()
    app._launching = False
    status = MagicMock()
    pm.start_comfyui = MagicMock()
    pm.start_comfyui_for_service(status)
    pm.start_comfyui.assert_called_once_with(check_port=True)
    app._launching = True
    if phase == "cancelled":
        pm.stop_comfyui_sync()
    elif phase == "failed":
        pm.on_start_failed("进程意外退出")
    else:
        pm.on_start_success(ready=phase == "ready")
    pm.on_start_success()  # An unrelated launch must not replace the restart result.
    status.assert_called_once_with(phase, "进程意外退出" if phase == "failed" else "")


@pytest.mark.parametrize("ready", [True, False])
def test_service_launch_rechecks_port_after_prompt(monkeypatch, ready):
    app, pm = _make_pm()
    app._launching = False
    app.custom_port.get.return_value = "8288"
    app.ui_post.side_effect = lambda fn: fn()
    status = MagicMock()
    monkeypatch.setattr(pm, "_show_error", MagicMock())
    with patch("core.process_manager.is_http_reachable", return_value=ready), \
         patch("core.process_manager.find_pids_by_port_safe", return_value=[42]), \
         patch("core.launcher_cmd.build_launch_params") as build:
        pm.start_comfyui_for_service(status)
        pm._prepare_thread.join(3)
        build.assert_not_called()
    assert status.call_args.args[0] == ("ready" if ready else "failed")
    assert not app._launching


@pytest.mark.parametrize("state", ["launching", "stopping", "running"])
def test_service_launch_never_toggles_or_duplicates_comfyui(state):
    app, pm = _make_pm()
    app._launching = state == "launching"
    pm._stopping = state == "stopping"
    if state == "running":
        pm.comfyui_process = MagicMock()
        pm.comfyui_process.poll.return_value = None
    pm.start_comfyui = MagicMock()
    status = MagicMock()
    pm.start_comfyui_for_service(status)
    pm.start_comfyui.assert_not_called()
    assert status.call_args.args[0] == "busy"


@patch("PyQt5.QtWidgets.QMessageBox.question")
@patch("core.process_manager.DialogHelper.show_confirmation")
def test_ask_yes_no_uses_dialog_helper(mock_confirm, mock_qmb_question):
    """_ask_yes_no 必须走 DialogHelper, 不能直接调 QMessageBox.question."""
    _, pm = _make_pm()
    mock_confirm.return_value = True
    result = pm._ask_yes_no(
        "启动中", "是否取消本次启动?", default=False, destructive=True,
        yes_text="取消启动", no_text="继续启动",
    )
    assert result is True
    mock_confirm.assert_called_once()
    args, kwargs = mock_confirm.call_args
    # parent 来自 app.root / big_btn / main_window 之一 (MagicMock 自动 mock)
    assert args[1] == "启动中"
    assert "是否取消本次启动?" in args[2]
    assert kwargs["destructive"] is True
    assert kwargs["yes_text"] == "取消启动"
    assert kwargs["no_text"] == "继续启动"
    # 关键: 不再走 QMessageBox.question
    mock_qmb_question.assert_not_called()


@patch("core.process_manager.DialogHelper.show_confirmation", return_value=True)
def test_ask_yes_no_default_true_returns_user_yes(mock_confirm):
    """default=True 路径: DialogHelper 返回 True, _ask_yes_no 透传."""
    _, pm = _make_pm()
    assert pm._ask_yes_no("端口被占用", "直接打开网页?", default=True) is True
    args, kwargs = mock_confirm.call_args
    # parent 取的是 app.root (fallback chain 第一个非 None 的)
    assert args[0] is not None
    # default=True 时不传 destructive, 走 DialogHelper 默认值 (False)
    assert kwargs.get("destructive", False) is False


@patch("core.process_manager.DialogHelper.show_confirmation", return_value=False)
def test_ask_yes_no_default_false_returns_user_no(mock_confirm):
    """default=False 路径: DialogHelper 返回 False, _ask_yes_no 透传."""
    _, pm = _make_pm()
    result = pm._ask_yes_no("启动中", "是否取消本次启动?", default=False)
    assert result is False
    # 调用方 (toggle_comfyui) 显式传 destructive=True, 这里模拟调用方约定:
    # 见 toggle_comfyui 改造后 _ask_yes_no(..., destructive=True, yes_text=取消启动)
    args, kwargs = mock_confirm.call_args
    # 不传 destructive 时, 走 DialogHelper 默认 False (调用方按需显式开)
    assert kwargs.get("destructive", False) is False


@patch("core.process_manager.emit_event")
@patch("core.process_manager.DialogHelper.show_confirmation", return_value=False)
def test_ask_yes_no_emits_event_before_dialog(mock_confirm, mock_emit):
    """ProcessEvent 在 dialog 调用前 emit, 保持事件总线契约."""
    from core.process_events import ProcessEvent
    _, pm = _make_pm()
    pm._ask_yes_no("端口被占用", "停止并重启?", default=False, event=ProcessEvent.STARTING)
    mock_emit.assert_called_once_with(ProcessEvent.STARTING)
    assert mock_confirm.call_count == 1


@patch("PyQt5.QtWidgets.QMessageBox.question")
@patch("core.process_manager.DialogHelper.show_confirmation")
def test_headless_short_circuits_to_default(mock_confirm, mock_qmb_question):
    """headless 模式直接返回 default, 不调 dialog 也不调 QMessageBox."""
    app, pm = _make_pm(headless=True)
    assert pm._ask_yes_no("x", "y", default=True) is True
    assert pm._ask_yes_no("x", "y", default=False) is False
    mock_confirm.assert_not_called()
    mock_qmb_question.assert_not_called()


@patch("core.process_manager.DialogHelper", None)
def test_dialog_helper_unavailable_falls_back_to_default():
    """DialogHelper import 失败 (PyQt5 未就绪) 时, 走 default 兜底, 不抛."""
    _, pm = _make_pm()
    # 显式传 True/False 验证 default 透传
    assert pm._ask_yes_no("x", "y", default=True) is True
    assert pm._ask_yes_no("x", "y", default=False) is False


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
