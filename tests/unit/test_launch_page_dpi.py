"""PR #3-RED launch_page 尺寸跟随失败测试。

目标：
- right_container 固定宽 200 → 1.25x → 250
- quick dir 按钮 minHeight 32 → 1.25x → 40
- 内部级联：launch_controls_section._port_edit(60→75) / _gpu_combo(min 220→275) / _cpath_btn(32→40)
- environment_section 级联 _min/_fixed 跟随
- version_section 级联 timeout_combo(85→106)
- btn_toggle / btn_action 内部 QLabel 字号变更
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt5 import QtCore, QtTest, QtWidgets

from ui_qt.theme_manager import ThemeManager
from ui_qt.theme_styles import ThemeStyles


class FakeApp:
    """最小化的 fake app，避免启动 LaunchPage 时触发数据库/后台服务等真实依赖。"""
    def __init__(self, tm: ThemeManager):
        self.tm = tm
        self.config = {
            "paths": {"comfyui_root": ".", "python_path": "python"},
            "environments": [
                {"id": "env_default", "name": "默认环境",
                 "comfyui_root": ".", "python_path": "python"}
            ],
            "active_env_id": "env_default",
            "launch_options": {"default_port": 8188},
        }

    def get_active_paths(self):
        from config.migrations import resolve_active_paths
        try:
            return resolve_active_paths(self.config)
        except Exception:
            return {"comfyui_root": ".", "python_path": "python"}

    def save_config(self):
        pass

    @property
    def services(self):
        class _S:
            class _P:
                def toggle(self):
                    pass
                def probe(self, *a, **kw):
                    return {}
            process = _P()

            class _C:
                def save(self, cfg):
                    return cfg
            config = _C()
        return _S()

    class logger:
        @staticmethod
        def info(*a, **kw):
            pass


@pytest.fixture
def qapp():
    app = QtWidgets.QApplication.instance()
    if app is None:
        app = QtWidgets.QApplication(sys.argv)
    yield app


def _px(styles: ThemeStyles, base: int) -> int:
    return styles._px(base)


def _pt(styles: ThemeStyles, base: int) -> int:
    return styles._pt(base)


class _Companion(QtCore.QObject):
    service_state_changed = QtCore.pyqtSignal()
    home_start_failed = QtCore.pyqtSignal(str, str)

    def __init__(self):
        super().__init__()
        self._state = "not_installed"
        self._home_start_error = ""
        self.starts = []

    def is_installed(self):
        return self._state != "not_installed"

    def start_from_home(self, *, auto_open):
        self.starts.append(auto_open)

    def stop_from_home(self):
        self._state = "stopping"


@pytest.mark.parametrize("scale", [0.75, 1.0, 1.25])
def test_restart_piece_fits_into_stop_button_only_while_running(qapp, qtbot, scale):
    from unittest.mock import Mock
    from ui_qt.pages.launch_page import LaunchPage
    from ui_qt.qt_app import BigBtnProxy

    theme = ThemeManager(dark=True, scale=scale)
    app = FakeApp(theme)
    app.big_btn = BigBtnProxy()
    app.process_manager = Mock()
    page = LaunchPage(app, theme)
    restart = page.btn_restart
    toggle = page.btn_toggle
    app.big_btn.attach(toggle, toggle.status_label, toggle.action_label)
    companion = _Companion()
    companion._state = "idle"
    page.bind_companion_services({"openjutsu": companion})
    stop = Mock()
    page.btn_toggle.clicked.connect(stop)
    page.resize(1050, 720)
    page.show()
    qapp.processEvents()
    original_size = page.btn_toggle.size()
    assert not restart.isVisible()
    assert toggle.status_label.text() == "一键启动"
    assert not toggle.hitButton(toggle.rect().topRight())
    assert toggle.hitButton(QtCore.QPoint(toggle.width() - 3, toggle.height() // 4))
    idle_corner = QtCore.QPoint(14, toggle.height() - 10)
    assert toggle.hitButton(idle_corner)

    app.big_btn.set_state("running")
    assert restart.isVisible()
    assert restart.y() >= toggle.height()
    assert not restart.isEnabled()
    qtbot.waitUntil(restart.isEnabled, timeout=1000)
    assert restart.x() == 0
    assert toggle.rect().bottom() - restart.geometry().bottom() == _px(theme.styles, 4)
    center = restart.rect().center()
    mid_y = restart.y() + center.y()
    gap = _px(theme.styles, 6)
    gutter = QtCore.QPoint(restart.width() + gap // 2, mid_y)
    stop_side = QtCore.QPoint(restart.width() + gap + 3, mid_y)
    assert 0.50 <= restart.width() / toggle.width() <= 0.52
    assert restart.height() == _px(theme.styles, 42)
    option = QtWidgets.QStyleOptionButton()
    restart.initStyleOption(option)
    contents = restart.style().subElementRect(QtWidgets.QStyle.SE_PushButtonContents, option, restart)
    label_width = restart.fontMetrics().horizontalAdvance(restart.text())
    label_width += restart.iconSize().width() + _px(theme.styles, 4)
    assert contents.width() - label_width >= 2 * _px(theme.styles, 8)
    assert restart.hitButton(center)
    assert not restart.hitButton(restart.rect().topLeft())
    assert toggle.childAt(restart.mapToParent(center)) is restart
    assert not toggle.hitButton(restart.mapToParent(center))
    assert not toggle.hitButton(gutter)
    assert toggle.hitButton(stop_side)
    assert page.btn_toggle.size() == original_size
    QtTest.QTest.mouseClick(toggle, QtCore.Qt.LeftButton, pos=gutter)
    stop.assert_not_called()
    QtTest.QTest.mouseClick(restart, QtCore.Qt.LeftButton, pos=center)
    app.process_manager.restart_comfyui_when_idle.assert_called_once()
    assert app.process_manager.restart_comfyui_when_idle.call_args.args[0] is None
    stop.assert_not_called()
    restart.setFocus(QtCore.Qt.TabFocusReason)
    QtTest.QTest.keyClick(restart, QtCore.Qt.Key_Space)
    assert app.process_manager.restart_comfyui_when_idle.call_count == 2
    stop.assert_not_called()
    QtTest.QTest.mouseClick(toggle, QtCore.Qt.LeftButton, pos=stop_side)
    stop.assert_called_once()

    app.big_btn.set_state("starting")
    assert not restart.isEnabled()
    qtbot.waitUntil(restart.isHidden, timeout=1000)
    assert toggle.hitButton(idle_corner)
    page.close()


def test_safe_render_mode_switches_launch_geometry_without_animation(qapp, monkeypatch):
    from ui_qt.pages.launch.action_buttons import LaunchBlockButton

    monkeypatch.setenv("LAUNCHER_SAFE_UI", "1")
    toggle = LaunchBlockButton(ThemeManager(dark=True).styles)
    toggle.show()
    qapp.processEvents()
    toggle.set_launch_state("running")
    assert toggle.restart.isEnabled()
    assert toggle.rect().bottom() - toggle.restart.geometry().bottom() == toggle._restart_bottom_gap
    toggle.set_launch_state("idle")
    assert toggle.restart.isHidden()
    toggle.close()


@pytest.mark.parametrize("safe_ui", [False, True])
def test_loading_ring_rotates_only_while_visible_and_busy(qtbot, monkeypatch, safe_ui):
    from ui_qt.pages.launch.action_buttons import LaunchBlockButton

    monkeypatch.setenv("LAUNCHER_SAFE_UI", "1" if safe_ui else "0")
    toggle = LaunchBlockButton(ThemeManager(dark=True).styles)
    qtbot.addWidget(toggle)
    toggle.show()
    toggle.set_launch_state("starting")
    mark = toggle._mark
    before = mark.grab().toImage()
    qtbot.waitUntil(lambda: mark._spinner.currentValue() > 60, timeout=1200)
    assert mark.grab().toImage() != before

    toggle.hide()
    assert mark._spinner.state() == QtCore.QAbstractAnimation.Stopped
    toggle.show()
    assert mark._spinner.state() == QtCore.QAbstractAnimation.Running
    toggle.set_launch_state("running")
    assert mark._spinner.state() == QtCore.QAbstractAnimation.Stopped


def test_starting_explicitly_offers_stop(qtbot):
    from ui_qt.pages.launch.action_buttons import LaunchBlockButton

    toggle = LaunchBlockButton(ThemeManager(dark=True).styles)
    qtbot.addWidget(toggle)
    toggle.set_launch_state("starting")
    assert toggle.accessibleName() == "停止正在启动的 ComfyUI"
    assert "background: #" in toggle.action_label.styleSheet()


@pytest.mark.parametrize("scale", [0.75, 1.0, 1.25])
def test_restart_bottom_outline_is_visible_at_each_scale(qtbot, monkeypatch, scale):
    from ui_qt.pages.launch.action_buttons import LaunchBlockButton

    monkeypatch.setenv("LAUNCHER_SAFE_UI", "1")
    styles = ThemeManager(dark=True, scale=scale).styles
    toggle = LaunchBlockButton(styles)
    qtbot.addWidget(toggle)
    toggle.resize(_px(styles, 210), _px(styles, 240))
    toggle.show()
    toggle.set_launch_state("running")
    restart = toggle.restart
    assert toggle.rect().bottom() - restart.geometry().bottom() >= _px(styles, 3)
    assert restart.graphicsEffect() is None

    screenshot = toggle.grab().toImage()
    ratio = screenshot.devicePixelRatio()
    x = round(restart.geometry().center().x() * ratio)
    y = round((restart.geometry().bottom() + 1) * ratio) - 1
    edge = screenshot.pixelColor(x, y)
    fill = screenshot.pixelColor(x, y - max(2, round(2 * ratio)))
    assert edge.lightness() - fill.lightness() >= 28


def test_running_block_is_lighter_than_its_restart_key(qapp, qtbot, monkeypatch):
    from ui_qt.pages.launch.action_buttons import LaunchBlockButton

    monkeypatch.setenv("LAUNCHER_SAFE_UI", "1")
    toggle = LaunchBlockButton(ThemeManager(dark=True).styles)
    qtbot.addWidget(toggle)
    toggle.resize(210, 240)
    toggle.show()
    toggle.set_launch_state("running")
    main = toggle.grab().toImage().pixelColor(20, 20)
    key = toggle.restart.grab().toImage().pixelColor(15, 15)
    assert main.lightness() - key.lightness() > 55


def test_restart_slide_can_reverse_midway(qtbot):
    from ui_qt.pages.launch.action_buttons import LaunchBlockButton

    toggle = LaunchBlockButton(ThemeManager(dark=True).styles)
    qtbot.addWidget(toggle)
    toggle.resize(200, 178)
    toggle.show()
    toggle.set_launch_state("running")
    qtbot.waitUntil(lambda: toggle.restart.y() < toggle.height(), timeout=1000)
    assert not toggle.restart.isEnabled()
    toggle.set_launch_state("idle")
    qtbot.waitUntil(toggle.restart.isHidden, timeout=1000)
    assert toggle.hitButton(QtCore.QPoint(15, toggle.height() - 8))

def test_companion_dialog_visibility_and_preference_follow_active_environment(qapp):
    from ui_qt.pages.launch_page import LaunchPage

    theme = ThemeManager(dark=True, scale=1.25)
    app = FakeApp(theme)
    app.config["environments"].append({"id": "second", "name": "另一个环境", "comfyui_root": "."})
    page = LaunchPage(app, theme)
    openjutsu = _Companion()
    page.bind_companion_services({"openjutsu": openjutsu})
    page.resize(1050, 720)
    page.show()
    qapp.processEvents()
    controls = page._companion_launch
    baseline = page.sizeHint().height()
    baseline_height = page.height()
    assert controls.isHidden()

    openjutsu._state = "ready"
    openjutsu.service_state_changed.emit()
    assert not controls.isHidden()
    assert not controls._dialog.isVisible()
    controls.click()
    qapp.processEvents()
    assert controls._dialog.isVisible()
    assert page.sizeHint().height() == baseline
    assert page.height() == baseline_height

    controls._checks["openjutsu"].setChecked(True)
    assert controls.selected() == ("openjutsu",)
    app.config["active_env_id"] = "second"
    page.refresh_companion_launch()
    assert not controls._dialog.isVisible()
    assert controls.selected() == ()
    app.config["active_env_id"] = "env_default"
    page.refresh_companion_launch()
    assert controls.selected() == ("openjutsu",)
    openjutsu._state = "not_installed"
    openjutsu.service_state_changed.emit()
    assert controls.isHidden()
    page.close()


@pytest.mark.parametrize("height,safe_ui", [(360, False), (200, False), (200, True)])
def test_companion_dialog_fits_inside_visible_parent_at_screen_edge(qapp, monkeypatch, height, safe_ui):
    from ui_qt.pages.launch_page import LaunchPage

    monkeypatch.setenv("LAUNCHER_SAFE_UI", str(int(safe_ui)))
    theme = ThemeManager(dark=True, scale=1.25)
    owner = QtWidgets.QWidget()
    owner.resize(640, height)
    page = LaunchPage(FakeApp(theme), theme, parent=owner)
    page.resize(900, 750)
    services = {key: _Companion() for key in ("openjutsu", "h3-engine", "webui")}
    services["openjutsu"]._state = "running"
    services["h3-engine"]._state = "ready"
    services["webui"]._state = "no_deps"
    page.bind_companion_services(services)
    screen = owner.screen().availableGeometry()
    owner.move(screen.right() - owner.width() + 70, screen.top() + 40)
    owner.show()
    qapp.processEvents()

    controls = page._companion_launch
    dialog = controls.findChild(QtWidgets.QDialog)
    assert dialog is not None
    controls.click()
    qapp.processEvents()
    frame = dialog.frameGeometry()
    visible_parent = owner.frameGeometry().intersected(screen)
    assert dialog.isVisible() and dialog.isModal()
    assert visible_parent.contains(frame), (visible_parent, frame)
    assert abs(frame.center().x() - visible_parent.center().x()) <= 3
    assert dialog.width() <= theme.styles._px(300)
    assert controls._scroll.horizontalScrollBar().maximum() == 0
    if height == 200:
        assert controls._scroll.verticalScrollBar().maximum() > 0
    dialog.reject()
    owner.close()


def test_companion_selection_updates_footer_and_restores_parent_after_close(qapp, qtbot):
    from ui_qt.pages.launch_page import LaunchPage

    theme = ThemeManager(dark=True, scale=1.25)
    owner = QtWidgets.QWidget()
    qtbot.addWidget(owner)
    owner.resize(760, 600)
    page = LaunchPage(FakeApp(theme), theme, parent=owner)
    page.resize(900, 750)
    h3, webui = _Companion(), _Companion()
    h3._state = webui._state = "ready"
    page.bind_companion_services({"h3-engine": h3, "webui": webui})
    owner.show()
    qapp.processEvents()

    controls = page._companion_launch
    controls.click()
    qapp.processEvents()
    shade = owner.findChild(QtWidgets.QWidget, "CompanionLaunchShade")
    assert shade is not None and shade.isVisible()
    assert shade.geometry() == owner.rect()
    assert controls._selected_count.text() == "未选择服务"

    checkbox = controls._checks["h3-engine"]
    qtbot.mouseClick(checkbox, QtCore.Qt.LeftButton, pos=checkbox.rect().topRight() + QtCore.QPoint(-3, 8))
    assert controls.selected() == ("h3-engine",)
    assert controls._selected_count.text() == "已选 1 项"

    owner.resize(780, 610)
    qapp.processEvents()
    assert shade.geometry() == owner.rect()
    dialog = controls._dialog
    done_center = dialog.mapFromGlobal(controls._done.mapToGlobal(controls._done.rect().center()))
    assert dialog.childAt(done_center) is controls._done
    QtTest.QTest.mouseClick(dialog.windowHandle(), QtCore.Qt.LeftButton, QtCore.Qt.NoModifier, done_center)
    assert not controls._dialog.isVisible()
    assert not shade.isVisible()
    assert controls.selected() == ("h3-engine",)

    controls.click()
    qtbot.keyClick(controls._dialog, QtCore.Qt.Key_Escape)
    assert not controls._dialog.isVisible()
    assert not shade.isVisible()


def test_companion_start_failures_open_warning_even_with_selector_open(qapp, qtbot, monkeypatch):
    from ui_qt.pages.launch_page import LaunchPage
    from ui_qt.widgets.dialog_helper import DialogHelper

    theme = ThemeManager(dark=True)
    page = LaunchPage(FakeApp(theme), theme)
    qtbot.addWidget(page)
    openjutsu, h3 = _Companion(), _Companion()
    openjutsu._state = h3._state = "ready"
    page.bind_companion_services({"openjutsu": openjutsu, "h3-engine": h3})
    page.show()
    controls = page._companion_launch
    controls.click()
    calls = []
    monkeypatch.setattr(DialogHelper, "show_warning", lambda *args: calls.append(args))
    openjutsu.home_start_failed.emit("openjutsu", "监听配置读取失败")
    h3.home_start_failed.emit("h3-engine", "端口已占用")
    # Each warning is queued by a zero-delay timer. Pump the events directly
    # because earlier tests can quit the shared QApplication event loop.
    qapp.processEvents()
    qapp.processEvents()
    assert len(calls) == 2
    assert calls[0][0] is controls._dialog
    assert "OpenJutsu" in calls[0][1] and "监听配置读取失败" in calls[0][2]
    assert "H3" in calls[1][1] and "端口已占用" in calls[1][2]


def test_home_launch_waits_for_comfyui_and_respects_selected_services(qapp):
    from types import SimpleNamespace
    from ui_qt.pages.launch_page import LaunchPage

    theme = ThemeManager(dark=True)
    callbacks = []

    class AppWithProcess(FakeApp):
        services = SimpleNamespace(process=SimpleNamespace(toggle=lambda **kw: callbacks.append(kw)),
                                   config=SimpleNamespace(save=lambda cfg: cfg))
    app = AppWithProcess(theme)
    app.big_btn = SimpleNamespace(_state="idle")
    page = LaunchPage(app, theme)
    openjutsu, h3 = _Companion(), _Companion()
    openjutsu._state = h3._state = "ready"
    page.bind_companion_services({"openjutsu": openjutsu, "h3-engine": h3})
    page._companion_launch._checks["openjutsu"].setChecked(True)
    page._on_toggle_launch()
    assert not openjutsu.starts and not h3.starts
    callbacks[0]["on_ready"]()
    assert openjutsu.starts == [True] and not h3.starts

    page._companion_launch._checks["h3-engine"].setChecked(True)
    page._on_toggle_launch()
    app.config["active_env_id"] = "moved"
    callbacks[1]["on_ready"]()
    assert openjutsu.starts == [True] and not h3.starts

    app.config["active_env_id"] = "env_default"
    app.big_btn._state = "running"
    page.refresh_companion_launch()
    page._companion_launch._start_selected.click()
    assert openjutsu.starts == [True, False] and h3.starts == [False]
    assert len(callbacks) == 2
    page.close()


def test_home_stop_confirms_openjutsu_and_leaves_independent_services_running(qapp, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from ui_qt.pages.launch_page import LaunchPage
    from ui_qt.widgets.dialog_helper import DialogHelper

    theme = ThemeManager(dark=True)
    toggle = Mock()

    class AppWithProcess(FakeApp):
        services = SimpleNamespace(process=SimpleNamespace(toggle=toggle))

    app = AppWithProcess(theme)
    app.big_btn = SimpleNamespace(_state="running")
    launch = LaunchPage(app, theme)
    openjutsu, h3, webui = _Companion(), _Companion(), _Companion()
    for service in (openjutsu, h3, webui):
        service._state = "running"
    launch.bind_companion_services({"openjutsu": openjutsu, "h3-engine": h3, "webui": webui})
    confirm = Mock(side_effect=[False, True])
    monkeypatch.setattr(DialogHelper, "show_confirmation", confirm)

    launch._on_toggle_launch()
    toggle.assert_not_called()
    assert openjutsu._state == "running"
    launch._on_toggle_launch()
    toggle.assert_called_once_with()
    assert openjutsu._state == "stopping"
    assert h3._state == webui._state == "running"


def test_launchpage_right_container_fixed_width_follows_scale(qapp):
    tm = ThemeManager(dark=True, scale=1.0)
    app = FakeApp(tm)
    from ui_qt.pages.launch_page import LaunchPage
    page = LaunchPage(app, tm)
    tm.register_listener(page.update_theme)
    assert page.right_container.width() == _px(tm.styles, 200)

    tm.set_scale(1.25)
    assert page.right_container.width() == _px(tm.styles, 200), \
        f"right_container 1.25x 宽应为 {_px(tm.styles,200)}，实 {page.right_container.width()}"


def test_launchpage_quickdir_min_height_follows_scale(qapp):
    tm = ThemeManager(dark=True, scale=1.0)
    app = FakeApp(tm)
    from ui_qt.pages.launch_page import LaunchPage
    page = LaunchPage(app, tm)
    tm.register_listener(page.update_theme)
    buttons = getattr(page, "_quick_dir_buttons", [])
    assert len(buttons) > 0
    assert buttons[0].minimumHeight() == _px(tm.styles, 32)

    tm.set_scale(1.25)
    target = _px(tm.styles, 32)  # 40
    for b in buttons:
        assert b.minimumHeight() == target, \
            f"quick dir 按钮 1.25x 最小高应为 {target}，实 {b.minimumHeight()}"


def test_quick_directories_keep_their_colors_and_resting_style_after_theme_change(qapp):
    from ui_qt.pages.launch_page import LaunchPage

    theme = ThemeManager(dark=True)
    page = LaunchPage(FakeApp(theme), theme)
    folder, logs = page._quick_dir_buttons[:2]
    for dark in (True, False):
        theme.set_theme(dark)
        folder_icon = folder.icon().pixmap(folder.iconSize()).toImage()
        logs_icon = logs.icon().pixmap(logs.iconSize()).toImage()
        assert folder_icon != logs_icon
        for button, icon in ((folder, folder_icon), (logs, logs_icon)):
            colors = [icon.pixelColor(x, y) for y in range(icon.height()) for x in range(icon.width())]
            assert any(pixel.alpha() > 180 and abs(pixel.red() - pixel.blue()) > 20 for pixel in colors)
            assert "background: transparent" in button.styleSheet()
            assert "border: 1px solid transparent" in button.styleSheet()
            assert button.iconSize().width() > button.iconSize().height()


def test_launchpage_controls_cascade_port_edit(qapp):
    tm = ThemeManager(dark=True, scale=1.0)
    app = FakeApp(tm)
    from ui_qt.pages.launch_page import LaunchPage
    page = LaunchPage(app, tm)
    tm.register_listener(page.update_theme)
    port = page.launch_controls_section._port_edit
    assert port.width() == _px(tm.styles, 60)

    tm.set_scale(1.25)
    assert port.width() == _px(tm.styles, 60), \
        f"port_edit 1.25x 宽应为 {_px(tm.styles,60)}，实 {port.width()}"


def test_launchpage_controls_cascade_gpu_combo_min(qapp):
    tm = ThemeManager(dark=True, scale=1.0)
    app = FakeApp(tm)
    from ui_qt.pages.launch_page import LaunchPage
    page = LaunchPage(app, tm)
    tm.register_listener(page.update_theme)
    combo = page.launch_controls_section._gpu_combo
    assert combo.minimumWidth() == _px(tm.styles, 220)

    tm.set_scale(1.25)
    assert combo.minimumWidth() == _px(tm.styles, 220), \
        f"gpu_combo 1.25x minWidth 应为 {_px(tm.styles,220)}，实 {combo.minimumWidth()}"
