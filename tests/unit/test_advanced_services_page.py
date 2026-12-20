"""AdvancedServicesPage tab 条单测（2026-11-10「WebUI 工作台 尾字被切」防回归）。

根因: QTabBar::tab 的 QSS `font:` 简写只参与渲染、不进 tab 的 sizeHint ——
hint 用 tab bar 的 widget 字体（Windows 默认 Segoe UI 9pt），比 QSS 渲染的
10pt YaHei 窄 ~10%，tab 被排得比文字短，ElideNone 下尾字硬切半个。

修复: 字体走 tabBar.setFont（API 字体 hint 与渲染同源），QSS 只留颜色；
elide 改 ElideRight；去掉 min-width（它授权 QTabBar 把 tab 压到 96px 再硬裁）；
显隐按 indexOf(widget) 反查。

骨架照抄 test_pip_page.py：offscreen + session QApplication + autouse 销毁
清理（勿引 pytest-qt）。
"""
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5 import QtCore, QtGui, QtWidgets  # noqa: E402


@pytest.fixture(params=["webui", "openjutsu", "h3"])
def service_page(request, qt_app, monkeypatch):
    from types import SimpleNamespace
    from ui_qt.pages.h3_page import H3Page
    from ui_qt.pages.openjutsu_page import OpenjutsuPage
    from ui_qt.pages.webui_page import WebuiPage
    from ui_qt.theme_manager import ThemeManager

    page_cls = {"webui": WebuiPage, "openjutsu": OpenjutsuPage, "h3": H3Page}[request.param]
    monkeypatch.setattr(page_cls, "_refresh_state", lambda *args, **kwargs: None)
    monkeypatch.setattr(page_cls, "_start_log_tail", lambda self: None)
    app = SimpleNamespace(config={}, logger=MagicMock())
    page = page_cls(app, ThemeManager(dark=True))
    page._state_check_timer.stop()
    return page, request.param


def test_service_pages_use_the_same_layout(service_page):
    page, _ = service_page
    sections = [page.layout().itemAt(i).widget() for i in range(3)]
    assert [section.title() for section in sections] == ["启动控制", "版本与更新", "实时日志"]
    assert sections[0].isAncestorOf(page._btn_open)
    assert sections[1].isAncestorOf(page._btn_update)
    assert page._btn_update.text() == "更新"
    assert not page._btn_update.icon().isNull()
    assert sections[1].isAncestorOf(page._btn_remove)
    assert page._btn_remove.text() == "移除"
    grid = page._version_info_card.layout()
    assert grid.itemAtPosition(0, 0).widget() is page._version_item
    assert grid.itemAtPosition(0, 1).widget() is page._config_status_item
    assert grid.itemAtPosition(0, 2).widget().isAncestorOf(page._btn_remove)
    assert sections[2].isAncestorOf(page._log_view)
    assert page._log_view.lineWrapMode() == QtWidgets.QPlainTextEdit.NoWrap


def test_mounting_service_tab_preserves_its_section_styles(service_page):
    from ui_qt.pages.advanced_services_page import AdvancedServicesPage

    page, _ = service_page
    original = page.styleSheet()
    tabs = AdvancedServicesPage(None, page.theme_manager, page, QtWidgets.QWidget())
    assert tabs.isAncestorOf(page)
    assert page.styleSheet() == original


def test_service_sections_match_launch_shadow_and_rebuild_on_scale(service_page, monkeypatch):
    from ui_qt.pages.launch.launch_controls_section import LaunchControlsSection

    monkeypatch.delenv("LAUNCHER_SAFE_UI", raising=False)
    page, _ = service_page
    launch = LaunchControlsSection(page.app, page.theme_manager)
    reference = launch._form_group.graphicsEffect()
    sections = [page.layout().itemAt(i).widget() for i in range(3)]
    effects = [section.graphicsEffect() for section in sections]
    for effect in effects:
        assert isinstance(effect, QtWidgets.QGraphicsDropShadowEffect)
        assert (effect.blurRadius(), effect.offset(), effect.color()) == (
            reference.blurRadius(), reference.offset(), reference.color())
    page.theme_manager.set_scale(1.25)
    assert all(section.graphicsEffect() is not previous for section, previous in zip(sections, effects))

    monkeypatch.setenv("LAUNCHER_SAFE_UI", "1")
    page.update_theme()
    assert all(section.graphicsEffect() is None for section in sections)


def test_service_version_rows_show_the_card_background(service_page, qt_app, monkeypatch):
    monkeypatch.setenv("LAUNCHER_SAFE_UI", "1")
    page, _ = service_page
    page.update_theme()
    root = QtWidgets.QWidget()
    root.setStyleSheet(page.theme_manager.styles.root_style())
    QtWidgets.QVBoxLayout(root).addWidget(page)
    root.resize(900, 640)
    root.show()
    qt_app.processEvents()
    card = page._version_info_card
    row = page._version_item
    position = row.mapTo(card, QtCore.QPoint(4, row.height() // 2))
    image = card.grab().toImage()
    scale = image.devicePixelRatio()
    assert image.pixelColor(int(position.x() * scale), int(position.y() * scale)) == QtGui.QColor(
        page.theme_manager.colors.get("card_bg"))


def test_service_pages_share_theme_scaling_and_keep_status_colors(service_page):
    page, _ = service_page
    page._set_version_item_value(page._config_status_item, "依赖缺失", is_error=True)
    before = page._log_view.styleSheet()
    page.theme_manager.set_theme(False)
    page.theme_manager.set_scale(1.25)
    styles = page.theme_manager.styles
    assert page._log_view.styleSheet() != before
    assert page._btn_primary.minimumHeight() == styles._px(60)
    assert page._btn_open.minimumHeight() == styles._px(40)
    assert page._btn_update.minimumHeight() == styles._px(36)
    assert page._btn_update.styleSheet() == styles.secondary_button_style()
    status = page._config_status_item.layout().itemAt(2).widget()
    assert page.theme_manager.colors.get("error") in status.styleSheet()


def test_service_version_status_has_room_for_the_full_value(service_page):
    page, _ = service_page
    value = "已安装 · 已停止"
    page._set_version_item_value(page._config_status_item, value)
    label = page._config_status_item.layout().itemAt(2).widget()
    assert label.minimumWidth() >= label.fontMetrics().horizontalAdvance(value)
    assert page._config_status_item.minimumWidth() >= page._config_status_item.layout().minimumSize().width()


def test_specifying_browser_immediately_reveals_path_picker(service_page):
    page, service = service_page
    assert page._cpath_btn.isHidden()
    page._open_combo.setCurrentIndex(page._open_combo.findData("webbrowser"))
    assert not page._cpath_btn.isHidden()
    options = page._webui_options() if service == "webui" else page._svc_options()
    assert options["browser_open_mode"] == "webbrowser"
    page._open_combo.setCurrentIndex(page._open_combo.findData("default"))
    assert page._cpath_btn.isHidden()


@pytest.mark.parametrize("service_page", ["h3"], indirect=True)
@pytest.mark.parametrize("phase, expected", [
    ("ready", "已重启，服务已就绪"), ("timeout", "等待就绪超时"),
    ("failed", "重启失败"), ("cancelled", "已取消重启"),
    ("refused", "本次未重启"), ("switch", "更新引擎后"),
])
def test_h3_shows_restart_progress_and_result(service_page, monkeypatch, phase, expected):
    from ui_qt.pages.h3_page import DialogHelper

    page, _ = service_page
    page.app.config["active_env_id"] = "active"
    page.app.process_manager = MagicMock()
    monkeypatch.setattr(DialogHelper, "show_confirmation", lambda *a, **kw: True)
    monkeypatch.setattr(DialogHelper, "show_warning", MagicMock())
    monkeypatch.setattr(page, "_availability", lambda: {"available": True})
    monkeypatch.setattr(page, "_env_paths", lambda: {})
    page._set_state("ready")
    page._prompt_engine_reload((("active", 42, 8188), False), "H3 Engine 已更新。")
    note = page._restart_note
    assert "正在重启 ComfyUI" in note.text()
    assert not page._btn_update.isEnabled() and not page._btn_remove.isEnabled()
    call = page.app.process_manager.restart_comfyui_when_idle.call_args
    status = call.kwargs["on_status"]
    if phase == "refused":
        call.args[1]("队列非空")
        assert note.toolTip() == "队列非空"
    else:
        status("starting", "")
        page._apply_polled_state("ready")  # H3 readiness is independent of ComfyUI.
        assert "等待服务就绪" in note.text() and "已用" in note.text()
        assert not page._btn_update.isEnabled()
        if phase == "switch":
            page.app.config["active_env_id"] = "other"
            page.refresh_after_env_switch()
            status("ready", "")
        else:
            status(phase, "")
    page.theme_manager.set_theme(False)
    assert expected in note.text()
    assert not page._restart_timer.isActive()
    assert page._btn_update.isEnabled() and page._btn_remove.isEnabled()


@pytest.mark.parametrize("service_page", ["h3"], indirect=True)
@pytest.mark.parametrize("running, choice", [(True, None), (False, None), (False, 0),
                                            (False, 1), (False, 2)])
def test_h3_start_checks_comfyui_and_offers_offline_mode(service_page, monkeypatch, running, choice):
    from queue import Queue
    from threading import current_thread, main_thread
    from ui_qt.pages import h3_page

    page, _ = service_page
    page.app.config = {"active_env_id": "active", "launch_options": {"default_port": "8288"}}
    page.app.process_manager = MagicMock()
    callbacks = Queue()
    page.app.ui_post = callbacks.put
    monkeypatch.setattr(page, "_availability", lambda: {"available": True})
    monkeypatch.setattr(page, "_env_paths", lambda: {})
    start = MagicMock()
    monkeypatch.setattr(page, "_start_service", start)
    page._set_state("ready")
    threads = []

    def probe(*args, **kwargs):
        threads.append(current_thread())
        return running

    with patch("core.probe.is_http_reachable", side_effect=probe) as check, \
         patch("ui_qt.widgets.custom_confirm_dialog.CustomConfirmDialog") as dialog:
        dialog.return_value.get_result.return_value = choice
        page._btn_primary.click()
        assert page._state == "checking" and not page._btn_primary.isEnabled()
        callbacks.get(timeout=3)()
        check.assert_called_once_with(page.app, _log=False, port=8288)
        assert threads[0] is not main_thread()
        if running:
            dialog.assert_not_called()
        else:
            assert dialog.call_args.kwargs["default_index"] == 2
            assert "同时启动" in dialog.call_args.kwargs["buttons"][2]["text"]
    joint = page.app.process_manager.start_comfyui_for_service
    if choice == 2:
        joint.assert_called_once()
        start.assert_not_called()
        assert page._state == h3_page.STATE_WAITING_COMFYUI
        assert "ComfyUI" in page._btn_primary.text()
        page._apply_polled_state("ready")
        assert not page._btn_primary.isEnabled()
        joint.call_args.args[0]("ready", "")
        start.assert_called_once_with()
    else:
        joint.assert_not_called()
        assert start.call_count == int(running or choice == 1)
        if not running and choice != 1:
            assert page._state == "ready" and page._btn_primary.isEnabled()


@pytest.mark.parametrize("service_page", ["h3"], indirect=True)
@pytest.mark.parametrize("phase", ["failed", "timeout", "cancelled", "busy", "switch"])
def test_h3_joint_launch_stops_when_comfyui_is_not_ready(service_page, monkeypatch, phase):
    from ui_qt.pages.h3_page import DialogHelper, STATE_WAITING_COMFYUI

    page, _ = service_page
    page.app.config["active_env_id"] = "active"
    monkeypatch.setattr(page, "_availability", lambda: {"available": True})
    monkeypatch.setattr(page, "_env_paths", lambda: {})
    monkeypatch.setattr(page, "_start_service", MagicMock())
    monkeypatch.setattr(DialogHelper, "show_info", MagicMock())
    page._set_state(STATE_WAITING_COMFYUI)
    page._set_restart_phase("launching")
    if phase == "switch":
        page.app.config["active_env_id"] = "other"
        page.refresh_after_env_switch()
        page._after_comfyui_start("active", "ready", "")
    else:
        page._after_comfyui_start("active", phase, "detail")
        assert page._state == "ready" and page._btn_primary.isEnabled()
    assert not page._restart_timer.isActive()
    page._start_service.assert_not_called()


@pytest.mark.parametrize("service_page", ["openjutsu", "h3"], indirect=True)
def test_companion_remove_requires_confirmation(service_page, tmp_path, monkeypatch):
    from ui_qt.pages import companion_service_page as shared

    page, _ = service_page
    manager = MagicMock()
    manager.remove.return_value = {"ok": True, "backup_path": str(tmp_path / "backup")}
    monkeypatch.setattr(page, "_mgr", lambda: manager)
    monkeypatch.setattr(page, "_availability", lambda: {"available": False, "root": str(tmp_path)})
    monkeypatch.setattr(page, "_run_with_progress", lambda title, run, done: done(run(None)))
    page._btn_remove.setEnabled(True)

    with patch.object(shared, "CustomConfirmDialog") as confirm, patch.object(shared.DialogHelper, "show_info") as info:
        confirm.return_value.get_result.side_effect = [0, 1]
        page._btn_remove.click()
        manager.remove.assert_not_called()
        page._btn_remove.click()
        manager.remove.assert_called_once_with(expected_root=tmp_path)
        assert str(tmp_path / "backup") in info.call_args.args[-1]


@pytest.mark.parametrize("service_page", ["openjutsu"], indirect=True)
@pytest.mark.parametrize("running", [False, True])
def test_openjutsu_install_reminds_about_restart_only_when_comfyui_running(service_page, running, monkeypatch):
    from types import SimpleNamespace
    from ui_qt.pages import openjutsu_page as module

    page, _ = service_page
    manager = MagicMock()
    manager.install.return_value = {"ok": True}
    manager._comfyui_running.return_value = running
    monkeypatch.setattr(page, "_mgr", lambda: manager)
    monkeypatch.setattr(page, "_refresh_state", lambda **_: None)
    monkeypatch.setattr(page, "_run_with_progress", lambda title, run, done: done(run(None)))
    monkeypatch.setattr(module, "sys", SimpleNamespace(platform="win32"))
    with patch.object(module.DialogHelper, "show_info") as info:
        page._install_or_repair(repair=False)
    assert info.called == running
    if running:
        assert "重启 ComfyUI" in info.call_args.args[-1]


@pytest.fixture(scope="session")
def qt_app():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    yield app


@pytest.fixture(autouse=True)
def _destroy_leftover_widgets(qt_app):
    """每个用例结束后确定性销毁遗留的顶层 widget（仿 qtbot 的托管清理）。

    背景见 test_plugins_page.py 同名 fixture：offscreen PyQt5/Py3.12 组合下
    迟到析构的 widget + 仍挂着的事件会腐蚀堆（0xc0000374）。
    """
    yield
    import gc

    app = QtWidgets.QApplication.instance()
    if app is None:
        return
    gc.collect()
    for w in list(app.topLevelWidgets()):
        try:
            w.close()
        except Exception:
            pass
    for w in list(app.topLevelWidgets()):
        w.deleteLater()
    try:
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)
    except Exception:
        pass
    app.processEvents()
    gc.collect()


def _stub_theme():
    """BasePage / AdvancedServicesPage 构造需要的最小 theme_manager 替身。

    _px/_pt 用真 lambda（进 QSS 的数值要能做整数算术）。
    """
    tm = MagicMock()
    tm.register_listener = lambda *_a, **_k: None
    styles = MagicMock()
    styles.c.dark = False
    styles._px = lambda b: b
    styles._pt = lambda b: b
    styles.content_style_light.return_value = ""
    styles.content_style_dark.return_value = ""
    styles.primary_button_style.return_value = ""
    styles.secondary_button_style.return_value = ""
    styles.destructive_button_style.return_value = ""
    styles.destructive_outline_button_style.return_value = ""
    styles.input_style.return_value = ""
    tm.styles = styles
    tm.colors = {}
    styles.c.get.side_effect = tm.colors.get
    return tm


def _make_page(qt_app):
    from ui_qt.pages.advanced_services_page import AdvancedServicesPage

    page = AdvancedServicesPage(
        app=None, theme_manager=_stub_theme(),
        webui_page=QtWidgets.QWidget(), openjutsu_page=QtWidgets.QWidget(),
        h3_page=QtWidgets.QWidget())
    page.resize(900, 400)
    page.show()
    qt_app.processEvents()
    return page


def _segoe_default(qt_app):
    """把应用字体压回 Windows 默认 Segoe UI 9pt（复现真机 bug 条件），用完还原。

    offscreen 默认字体（Helvetica 12pt）比 10pt YaHei 宽，旧代码在该默认下
    恰好不裁字 —— 不压成 Segoe 9pt 这组回归测试就测不出旧 bug。
    """
    old = QtGui.QGuiApplication.font()
    seg = QtGui.QFont("Segoe UI")
    seg.setPointSize(9)
    QtWidgets.QApplication.setFont(seg)
    yield
    QtWidgets.QApplication.setFont(old)


# ---------------------------------------------------------------------------
# 核心：tab 宽度 hint 必须罩住 QSS 渲染出来的文字
# ---------------------------------------------------------------------------

def test_tab_wider_than_rendered_text(qt_app):
    """tab 实宽 ≥ 选中态（bold 10pt YaHei）文字 + padding/border —— 不裁字。

    这是 2026-11-10 真机 bug 的直接断言：旧实现 hint 用 Segoe UI 9pt 算
    （147px 可用 < 154px 所需），「🧪 WebUI 工作台」尾字被切半个。
    """
    for _ in _segoe_default(qt_app):
        page = _make_page(qt_app)
        bar = page._tabs.tabBar()
        f = QtGui.QFont()
        f.setFamily("Microsoft YaHei UI")
        f.setPointSize(10)
        f.setBold(True)  # 选中态 QSS 渲染为 bold，取最宽变体
        need = QtGui.QFontMetrics(f).horizontalAdvance("🧪 WebUI 工作台")
        # QSS padding 8/14 + border 1px×2
        avail = bar.tabRect(0).width() - 30
        assert avail >= need, (
            f"tab 内容区 {avail}px < 渲染所需 {need}px，尾字会被硬切")


def test_bar_font_is_api_font_not_qss(qt_app):
    """tab bar 的 widget 字体 = YaHei 10pt bold（hint 与渲染同源）。"""
    page = _make_page(qt_app)
    f = page._tabs.tabBar().font()
    assert f.family() == "Microsoft YaHei UI"
    assert f.pointSize() == 10
    assert f.bold()


def test_no_qss_font_shorthand_or_min_width(qt_app):
    """QSS 里不允许再出现 `font:` 简写 / min-width（各自的坑见模块 docstring）。"""
    page = _make_page(qt_app)
    qss = page._tabs.styleSheet()
    assert "font:" not in qss and "font-weight: bold" in qss
    assert "min-width" not in qss


def test_elide_right_not_hard_clip(qt_app):
    """放不下时省略号（ElideRight），绝不硬裁（ElideNone）。"""
    page = _make_page(qt_app)
    assert page._tabs.elideMode() == QtCore.Qt.ElideRight


# ---------------------------------------------------------------------------
# 多 tab 溢出：压缩 + ◀▶ 滚动按钮
# ---------------------------------------------------------------------------

def test_overflow_shows_scroller_buttons(qt_app):
    """tab 多到放不下 → QTabBar 出滚动箭头，所有 tab 仍可到达。"""
    page = _make_page(qt_app)
    for i in range(8):
        page._tabs.addTab(QtWidgets.QWidget(), f"🧪 服务{i}号工作台")
    page.resize(380, 300)
    page.show()
    QtWidgets.QApplication.processEvents()
    bar = page._tabs.tabBar()
    scrollers = [b for b in bar.findChildren(QtWidgets.QToolButton) if b.isVisible()]
    assert len(scrollers) >= 1, "溢出时应有 ◀▶ 滚动按钮"
    # tab 没被丢掉 (滚出视口的 tab tabRect 宽度可为 0, 靠箭头滚回来)
    # 基数 = 三个内置 tab (WebUI / openjutsu / H3) + 本用例加的 8 个
    assert bar.count() == 11
    assert bar.tabRect(bar.currentIndex()).width() > 0


# ---------------------------------------------------------------------------
# openjutsu tab 显隐：按 widget 反查 index
# ---------------------------------------------------------------------------

def test_all_service_tabs_visible_in_empty_environment(qt_app):
    page = _make_page(qt_app)
    assert page._tabs.count() == 3
    assert all(page._tabs.isTabVisible(idx) for idx in range(3))


@pytest.mark.parametrize("tab", ["_openjutsu_scroll", "_h3_scroll"])
def test_service_tab_stays_selected_when_environment_changes(qt_app, tab):
    page = _make_page(qt_app)
    idx = page._tabs.indexOf(getattr(page, tab))
    page._tabs.setCurrentIndex(idx)
    page.refresh_after_env_switch()
    assert page._tabs.isTabVisible(idx)
    assert page._tabs.currentIndex() == idx

def test_h3_tab_title_present(qt_app):
    """H3 tab 标题固定 (代理 grep tab 文案).

    带 (Beta) 标识: 工作台还在持续打磨, 明确标出来 (2026-11-19 用户拍板).
    """
    page = _make_page(qt_app)
    idx = page._tabs.indexOf(page._h3_scroll)
    assert page._tabs.tabText(idx) == "H3 短剧工作台 (Beta)"


# ---------------------------------------------------------------------------
# background_task_panel 同源雷：tab bar 字体同样必须走 API
# ---------------------------------------------------------------------------

def test_background_task_panel_tab_font(qt_app):
    from ui_qt.widgets.background_task_panel import BackgroundTasksPage

    reg = MagicMock()
    reg.get_all.return_value = []
    panel = BackgroundTasksPage(reg, theme_manager=_stub_theme())
    f = panel._tabs.tabBar().font()
    assert f.family() == "Microsoft YaHei UI"
    assert f.pointSize() == 10
    assert f.bold()
    assert panel._tabs.elideMode() == QtCore.Qt.ElideRight


@pytest.mark.parametrize("service_page", ["h3"], indirect=True)
@pytest.mark.parametrize("state, choice, count", [
    ("ready", 1, 2), ("no_deps", 1, 2), ("running", 1, 1), ("ready", 0, 1),
])
def test_h3_update_retry_only_repeats_update(service_page, monkeypatch, state, choice, count):
    page, _ = service_page
    manager = MagicMock()
    manager.update.side_effect = [{"ok": False, "error": "fetch failed"},
                                  {"ok": True, "updated": True}]
    monkeypatch.setattr(page, "_mgr", lambda: manager)
    monkeypatch.setattr(page, "_availability", lambda: {"available": True})
    monkeypatch.setattr(page, "_env_paths", lambda: {})
    monkeypatch.setattr(page, "_detect_state", lambda: state)
    monkeypatch.setattr(page, "_run_with_progress", lambda title, run, done: done(run(None)))
    monkeypatch.setattr(page, "_start_with_prompt", MagicMock())
    monkeypatch.setattr(page, "_stop_service", MagicMock())
    monkeypatch.setattr(page, "_prompt_engine_reload", MagicMock())
    page.app.process_manager = MagicMock()
    page._set_state("ready")
    with patch("ui_qt.widgets.custom_confirm_dialog.CustomConfirmDialog") as dialog, \
         patch("ui_qt.pages.h3_page.DialogHelper.show_info"):
        dialog.return_value.get_result.return_value = choice
        page._btn_update.click()
        assert dialog.call_args.kwargs["buttons"][1]["text"] == "重试更新"
    assert manager.update.call_count == count
    assert page._prompt_engine_reload.call_count == count - 1
    page._start_with_prompt.assert_not_called()
    page._stop_service.assert_not_called()
    manager.setup.assert_not_called()


@pytest.mark.parametrize("service_page", ["h3"], indirect=True)
@pytest.mark.parametrize("accept", [False, True])
def test_h3_linked_update_only_replaces_confirmed_package_link(service_page, tmp_path, monkeypatch, accept):
    page, _ = service_page
    source = tmp_path / "source"
    link = tmp_path / "package" / "H3"
    manager = MagicMock()
    manager.update.return_value = {"ok": True, "updated": True}
    monkeypatch.setattr(page, "_mgr", lambda: manager)
    monkeypatch.setattr(page, "_availability", lambda: {"available": True, "root": source})
    monkeypatch.setattr(page, "_env_paths", lambda: {"root": link})
    monkeypatch.setattr(page, "_detect_state", lambda: "ready")
    monkeypatch.setattr(page, "_run_with_progress", lambda title, run, done: done(run(None)))
    monkeypatch.setattr(page, "_start_with_prompt", MagicMock())
    monkeypatch.setattr(page, "_prompt_engine_reload", MagicMock())
    page.app.process_manager = MagicMock()
    page._set_state("ready")
    with patch("core.companion.h3_runtime.is_directory_link", return_value=True), \
         patch("ui_qt.pages.h3_page.DialogHelper.show_confirmation", return_value=accept) as dialog:
        page._btn_update.click()
        assert dialog.call_args.kwargs["yes_text"] == "强制更新"
        assert str(link) in dialog.call_args.args[2] and str(source) not in dialog.call_args.args[2]
    if accept:
        manager.update.assert_called_once_with(on_progress=None, replace_link=link)
        page._prompt_engine_reload.assert_called_once()
    else:
        manager.update.assert_not_called()
        page._prompt_engine_reload.assert_not_called()
    page._start_with_prompt.assert_not_called()
    assert page._state == "ready" and page._btn_update.isEnabled()


def test_h3_download_can_retry_and_switch_to_setup_or_start(qt_app, tmp_path):
    from ui_qt.pages.h3_page import H3Page

    (tmp_path / "main.py").touch()
    manager = MagicMock()
    manager.is_running.return_value = False
    installed = False
    deps_ready = False

    def download(on_progress=None):
        nonlocal installed
        installed = manager.install.call_count == 2
        return {"ok": installed, "error": "mirror unavailable"}

    def run_task(self, title, runner, done):
        done(runner(None))

    manager.install.side_effect = download
    with patch.object(H3Page, "_start_log_tail"), \
         patch.object(H3Page, "_check_engine_reload", return_value=None), \
         patch.object(H3Page, "_mgr", return_value=manager), \
         patch.object(H3Page, "_env_paths", return_value={"comfyui_root": tmp_path}), \
         patch.object(H3Page, "_availability", lambda self: {"available": installed}), \
         patch.object(H3Page, "_deps_cached", lambda self: {"ok": deps_ready}), \
         patch.object(H3Page, "_run_with_progress", run_task), \
         patch("ui_qt.widgets.custom_confirm_dialog.CustomConfirmDialog") as dialog:
        dialog.return_value.get_result.return_value = 1
        page = H3Page(app=None, theme_manager=_stub_theme())
        assert "下载 H3 引擎" in page._btn_primary.text()
        page._btn_primary.click()
        assert manager.install.call_count == 2
        assert "安装依赖" in page._btn_primary.text()
        deps_ready = True
        page._refresh_state()
        assert "一键启动" in page._btn_primary.text()
        manager.is_running.return_value = True
        page._refresh_state()
        assert "停止" in page._btn_primary.text()
