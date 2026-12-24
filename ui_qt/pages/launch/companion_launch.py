"""Home-page selector for the installed advanced services."""

from core.i18n import tr
from PyQt5 import QtCore, QtGui, QtWidgets

from config.migrations import find_env, update_active_env
from ui_qt.widgets.frameless_draggable_dialog import FramelessDraggableDialog
from ui_qt.widgets.dialog_helper import DialogHelper
from .action_buttons import style_small_action


_SERVICE_NAMES = {
    "openjutsu": "OpenJutsu",
    "h3-engine": tr("common.h3_drama_studio"),
    "webui": tr("common.webui_studio"),
}
_STARTABLE = ("ready", "partial")
_STATE_LABELS = {
    "ready": tr("companion_launch.ready"),
    "no_deps": tr("companion_launch.needs_repair"),
    "partial": tr("companion_launch.needs_recovery"),
    "running": tr("common.running"),
    "starting": tr("common.starting"),
    "stopping": tr("common.stopping"),
    "updating": tr("common.updating"),
}


class _ServiceCheckBox(QtWidgets.QCheckBox):
    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.isChecked():
            return
        option = QtWidgets.QStyleOptionButton()
        self.initStyleOption(option)
        box = self.style().subElementRect(QtWidgets.QStyle.SE_CheckBoxIndicator, option, self)
        x, y, w, h = box.x(), box.y(), box.width(), box.height()
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.setPen(QtGui.QPen(QtCore.Qt.white, max(1.5, w / 9), cap=QtCore.Qt.RoundCap,
                                 join=QtCore.Qt.RoundJoin))
        painter.drawPolyline(QtGui.QPolygonF([
            QtCore.QPointF(x + w * 0.25, y + h * 0.5),
            QtCore.QPointF(x + w * 0.43, y + h * 0.68),
            QtCore.QPointF(x + w * 0.75, y + h * 0.34),
        ]))


class CompanionLaunchButton(QtWidgets.QPushButton):
    changed = QtCore.pyqtSignal()

    def __init__(self, app, theme_manager, parent=None):
        super().__init__(parent)
        self.app = app
        self.theme_manager = theme_manager
        self.pages = {}
        self._rows = {}
        self._checks = {}
        self._env_id = None
        self._manage = None
        self._shade = None
        self._start_failures = []

        self.setText(tr("companion_launch.start_with"))
        self.setAccessibleName(tr("companion_launch.choose_services_to_start_with_comfyui"))
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self._dialog = FramelessDraggableDialog(self)
        self._dialog.theme_manager = theme_manager
        self._dialog.setWindowTitle(tr("common.start_additional_services"))
        self._dialog.installEventFilter(self)
        dialog_layout = QtWidgets.QVBoxLayout(self._dialog)
        dialog_layout.setContentsMargins(0, 0, 0, 0)
        self._card = QtWidgets.QFrame()
        self._card.setObjectName("CompanionLaunchDialog")
        dialog_layout.addWidget(self._card)
        self._dialog_content = QtWidgets.QVBoxLayout(self._card)
        self._title = QtWidgets.QLabel(tr("common.start_additional_services"))
        self._title.setWordWrap(True)
        self._subtitle = QtWidgets.QLabel(tr("companion_launch.select_the_services_to_start_with"))
        self._subtitle.setWordWrap(True)
        self._header = QtWidgets.QVBoxLayout()
        self._header.addWidget(self._title)
        self._header.addWidget(self._subtitle)
        self._dialog_content.addLayout(self._header)

        self._panel = QtWidgets.QWidget()
        self._panel.setObjectName("CompanionLaunchPanel")
        self._panel.setAttribute(QtCore.Qt.WA_StyledBackground)
        self._layout = QtWidgets.QVBoxLayout(self._panel)
        self._layout.setAlignment(QtCore.Qt.AlignTop)
        self._scroll = QtWidgets.QScrollArea()
        self._scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self._scroll.setWidget(self._panel)
        self._dialog_content.addWidget(self._scroll, 1)

        self._start_selected = QtWidgets.QPushButton(tr("companion_launch.start_selected_services"))
        self._start_selected.setAutoDefault(False)
        self._start_selected.clicked.connect(self._start_while_running)
        done_box = QtWidgets.QDialogButtonBox()
        self._done = done_box.addButton(tr("common.done_2"), QtWidgets.QDialogButtonBox.AcceptRole)
        self._done.setDefault(True)
        done_box.accepted.connect(self._dialog.accept)
        self._selected_count = QtWidgets.QLabel()
        self._footer = QtWidgets.QFrame()
        self._footer.setObjectName("CompanionLaunchFooter")
        footer_layout = QtWidgets.QHBoxLayout(self._footer)
        footer_layout.setContentsMargins(0, 0, 0, 0)
        footer_layout.addWidget(self._start_selected)
        footer_layout.addWidget(self._selected_count)
        footer_layout.addStretch(1)
        footer_layout.addWidget(done_box)
        self._dialog_content.addWidget(self._footer)
        self.clicked.connect(self._open_dialog)
        self.hide()

    def bind(self, pages, manage=None):
        self.pages = pages
        self._manage = manage
        for service_id, name in _SERVICE_NAMES.items():
            page = pages.get(service_id)
            if page is None:
                continue
            row = QtWidgets.QFrame(self._panel)
            row.setObjectName("CompanionServiceRow")
            layout = QtWidgets.QVBoxLayout(row)
            heading = QtWidgets.QHBoxLayout()
            check = _ServiceCheckBox(name)
            check.toggled.connect(lambda checked, key=service_id: self._save_selection(key, checked))
            status = QtWidgets.QLabel()
            status.setObjectName("CompanionServiceStatus")
            primary = QtWidgets.QPushButton()
            primary.setAutoDefault(False)
            primary.clicked.connect(lambda _, key=service_id: self._row_action(key))
            stop = QtWidgets.QPushButton(tr("launch.stop"))
            stop.setAutoDefault(False)
            stop.clicked.connect(lambda _, key=service_id: self._stop_row(key))
            heading.addWidget(check, 1)
            heading.addWidget(status)
            layout.addLayout(heading)
            action_group = QtWidgets.QWidget()
            actions = QtWidgets.QHBoxLayout(action_group)
            actions.setContentsMargins(0, 0, 0, 0)
            actions.addStretch(1)
            actions.addWidget(primary)
            actions.addWidget(stop)
            layout.addWidget(action_group)
            self._layout.addWidget(row)
            self._rows[service_id] = row, status, primary, stop, action_group
            self._checks[service_id] = check
            page.service_state_changed.connect(self.refresh)
            page.home_start_failed.connect(self._queue_start_failure)

        self.update_theme()
        self.refresh()

    def _active_env(self):
        config = self.app.config
        active = config.get("active_env_id")
        return find_env(config, active) or {}

    def _queue_start_failure(self, service_id, error):
        self._start_failures.append((service_id, error))
        if len(self._start_failures) == 1:
            QtCore.QTimer.singleShot(0, self._show_next_start_failure)

    def _show_next_start_failure(self):
        service_id, error = self._start_failures[0]
        parent = self._dialog if self._dialog.isVisible() else self.window()
        try:
            DialogHelper.show_warning(
                parent, tr("companion_launch.failed_to_start", value0=_SERVICE_NAMES[service_id]),
                tr("companion_launch.log_launcher_log", error=error, service_id=service_id),
            )
        finally:
            self._start_failures.pop(0)
            if self._start_failures:
                QtCore.QTimer.singleShot(0, self._show_next_start_failure)

    def selected(self):
        env = self._active_env()
        saved = env.get("companion_autostart", [])
        if not isinstance(saved, list):
            return ()
        return tuple(key for key in self._rows if key in saved and not self._rows[key][0].isHidden())

    def startable(self, selection):
        return tuple(key for key in selection if self.pages[key]._state in _STARTABLE)

    def start_selected(self, selection=None):
        keys = self.startable(self.selected() if selection is None else selection)
        for key in keys:
            self.pages[key].start_from_home(auto_open=len(keys) == 1)

    def _comfyui_running(self):
        return getattr(getattr(self.app, "big_btn", None), "_state", "") == "running"

    def _start_while_running(self):
        if self._comfyui_running():
            self.start_selected()

    def idle_hint(self):
        pending = self.startable(self.selected())
        if len(pending) == 1:
            names = {"openjutsu": "OpenJutsu", "h3-engine": "H3", "webui": "WebUI"}
            return tr("companion_launch.start_with_2") + names[pending[0]]
        return tr("companion_launch.start_with_3", value1=len(pending)) if pending else ""

    def _save_selection(self, key, checked):
        env = self._active_env()
        saved = env.get("companion_autostart", [])
        keys = {key for key in self.pages if key in saved} if isinstance(saved, list) else set()
        if checked:
            keys.add(key)
        else:
            keys.discard(key)
        if update_active_env(self.app.config, companion_autostart=sorted(keys)):
            self.app.save_config()
        self.refresh()

    def _row_action(self, key):
        page = self.pages[key]
        state = page._state
        self._dialog.accept()
        if state == "running":
            page.open_from_home()
        elif state == "no_deps" and self._manage:
            self._manage(key)
        else:
            page._open_log_file()

    def _stop_row(self, key):
        self._dialog.accept()
        self.pages[key].stop_from_home()

    def refresh(self):
        if not self._rows:
            return
        env = self._active_env()
        if self._env_id != env.get("id"):
            self._env_id = env.get("id")
            self._dialog.reject()
            for page in self.pages.values():
                page._home_start_error = ""
        saved = env.get("companion_autostart", [])
        if not isinstance(saved, list):
            saved = []
        for key, (row, status, action, stop, action_group) in self._rows.items():
            page = self.pages[key]
            row.setVisible(page.is_installed())
            state = page._state
            error = getattr(page, "_home_start_error", "")
            check = self._checks[key]
            with QtCore.QSignalBlocker(check):
                check.setChecked(key in saved)
            check.setEnabled(bool(env) and state != "no_deps")
            failed = bool(error and state != "running")
            status.setText(tr("companion_launch.startup_failed") if failed else _STATE_LABELS.get(state, tr("companion_launch.working")))
            status.setToolTip(error)
            show_action = state in ("running", "no_deps") or failed
            action.setVisible(show_action)
            action.setText({"running": tr("common.open_in_browser"), "no_deps": tr("companion_launch.repair")}.get(state, tr("companion_launch.view_log")))
            stop.setVisible(state == "running")
            action_group.setVisible(show_action)
            tone = "failure" if failed else state
            for widget, name, value in ((row, "selected", check.isChecked()), (status, "tone", tone)):
                if widget.property(name) != value:
                    widget.setProperty(name, value)
                    widget.style().unpolish(widget)
                    widget.style().polish(widget)
                    widget.update()
        self.setVisible(any(not row.isHidden() for row, *_ in self._rows.values()))
        selection = self.selected()
        if self.isHidden():
            self._dialog.reject()
        else:
            self.setToolTip(tr("common.start_additional_services") + (
                tr("companion_launch.selected") + "、".join(_SERVICE_NAMES[k] for k in selection) if selection else ""))
        running = self._comfyui_running()
        self._selected_count.setText(tr("companion_launch.selected_2", value1=len(selection)) if selection else tr("companion_launch.no_services_selected"))
        self._selected_count.setVisible(not running)
        self._start_selected.setVisible(running)
        self._start_selected.setEnabled(bool(self.startable(selection)))
        self.changed.emit()

    def _open_dialog(self):
        self.refresh()
        if self.isHidden():
            return
        owner = self.window()
        available = owner.screen().availableGeometry()
        bounds = owner.frameGeometry().intersected(available)
        if bounds.isEmpty():
            bounds = available

        dialog = self._dialog
        dialog.ensurePolished()
        frame_extra = dialog.frameSize() - dialog.size()
        self._place_dialog(bounds, frame_extra)
        if self._shade is None:
            self._shade = QtWidgets.QWidget(owner)
            self._shade.setObjectName("CompanionLaunchShade")
            self._shade.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
            self._shade.setAttribute(QtCore.Qt.WA_StyledBackground)
        owner.installEventFilter(self)
        dim = "rgba(9, 13, 23, 155)" if self.theme_manager.is_dark else "rgba(15, 23, 42, 75)"
        self._shade.setStyleSheet(f"#CompanionLaunchShade {{ background-color: {dim}; }}")
        self._shade.setGeometry(owner.rect())
        self._shade.raise_()
        self._shade.show()
        dialog.open()
        actual_extra = dialog.frameSize() - dialog.size()
        if actual_extra != frame_extra:
            self._place_dialog(bounds, actual_extra)

    def _place_dialog(self, bounds, frame_extra):
        dialog = self._dialog
        width = min(self.theme_manager.styles._px(300), max(1, bounds.width() - frame_extra.width()))
        margins = self._dialog_content.contentsMargins() + self._card.contentsMargins()
        title_width = max(1, width - margins.left() - margins.right())
        header_height = (self._title.heightForWidth(title_width) + self._subtitle.heightForWidth(title_width)
                         + self._header.spacing())
        chrome_height = (margins.top() + margins.bottom() + 2 * self._dialog_content.spacing()
                         + header_height + self._footer.sizeHint().height())
        height = min(chrome_height + self._panel.sizeHint().height(),
                     max(1, bounds.height() - frame_extra.height()))
        dialog.setFixedSize(width, height)
        frame = dialog.frameGeometry()
        frame.moveCenter(bounds.center())
        dialog.move(frame.topLeft())

    def eventFilter(self, watched, event):
        if self._shade is not None:
            owner = self._shade.parentWidget()
            if watched is self._dialog and event.type() == QtCore.QEvent.Hide:
                self._shade.hide()
                owner.removeEventFilter(self)
            elif watched is owner and event.type() == QtCore.QEvent.Resize:
                self._shade.setGeometry(owner.rect())
        return super().eventFilter(watched, event)

    def update_theme(self):
        styles = self.theme_manager.styles
        border = styles.c.get("btn_secondary_border")
        style_small_action(self, styles, "layers")
        panel_background = styles.c.get("content_bg")
        radius = 0 if self._dialog._safe_ui else styles._px(10)
        px = styles._px
        pt = styles._pt
        colors = styles.c
        accent = colors.get("btn_primary_bg")
        muted = colors.get("label_muted")
        self._dialog_content.setContentsMargins(px(15), px(13), px(15), px(13))
        self._dialog_content.setSpacing(px(10))
        self._header.setSpacing(px(3))
        self._layout.setContentsMargins(0, 0, px(3), 0)
        self._layout.setSpacing(px(5))
        self._card.setStyleSheet(
            f"QFrame#CompanionLaunchDialog {{ background:{panel_background};"
            f" border:1px solid {border}; border-radius:{radius}px; }}"
        )
        self._title.setStyleSheet(
            f'color:{colors.get("label")}; font:bold {pt(11)}pt "Microsoft YaHei UI";'
        )
        caption = f'color:{muted}; font:{pt(9)}pt "Microsoft YaHei UI";'
        self._subtitle.setStyleSheet(caption)
        self._selected_count.setStyleSheet(caption)
        self._footer.setStyleSheet(
            f"QFrame#CompanionLaunchFooter {{ border-top:1px solid {colors.get('divider')}; }}"
        )
        self._footer.layout().setContentsMargins(0, px(7), 0, 0)
        self._scroll.setStyleSheet(styles.scroll_area_style())
        running = "#86EFAC" if colors.dark else "#166534"
        self._panel.setStyleSheet(
            f"""
            QWidget#CompanionLaunchPanel {{ background:{panel_background}; }}
            QFrame#CompanionServiceRow {{
                background:{colors.get('root_bg')}; border:1px solid {colors.get('divider')};
                border-radius:{px(7)}px;
            }}
            QFrame#CompanionServiceRow:hover {{ border-color:{border}; }}
            QFrame#CompanionServiceRow[selected="true"] {{
                background:rgba(127, 86, 217, 35); border-color:rgba(127, 86, 217, 170);
            }}
            QCheckBox {{
                color:{colors.get('label')}; background:transparent; spacing:{px(8)}px;
                font:{pt(10)}pt "Microsoft YaHei UI";
            }}
            QCheckBox:disabled {{ color:{muted}; }}
            QCheckBox::indicator {{
                width:{px(13)}px; height:{px(13)}px; border:1px solid {border};
                border-radius:{px(3)}px; background:{panel_background};
            }}
            QCheckBox::indicator:hover {{ border-color:{accent}; }}
            QCheckBox::indicator:checked {{ image:none; background:{accent}; border-color:{accent}; }}
            QLabel#CompanionServiceStatus {{
                background:{colors.get('badge_bg')}; border-radius:{px(6)}px;
                padding:{px(1)}px {px(6)}px; color:{muted}; font:{pt(8)}pt "Microsoft YaHei UI";
            }}
            QLabel#CompanionServiceStatus[tone="running"] {{ color:{running}; }}
            QLabel#CompanionServiceStatus[tone="no_deps"] {{ color:{colors.get('warning')}; }}
            QLabel#CompanionServiceStatus[tone="failure"] {{ color:{colors.get('error')}; }}
            """
        )
        for row, _, action, stop, _ in self._rows.values():
            row.layout().setContentsMargins(px(9), px(6), px(9), px(6))
            row.layout().setSpacing(px(3))
            for button in (action, stop):
                button.setStyleSheet(styles.secondary_button_style())
        self._start_selected.setStyleSheet(styles.secondary_button_style())
        self._done.setStyleSheet(styles.primary_button_style())
