"""Shared launcher UI for companion service management."""

from pathlib import Path

from PyQt5 import QtCore, QtGui, QtWidgets

from .base_page import BasePage
from ui_qt.widgets.buttons import DestructiveButton
from ui_qt.widgets.cards import refresh_section_shadow
from ui_qt.widgets.custom import NoWheelComboBox
from ui_qt.widgets.custom_confirm_dialog import CustomConfirmDialog
from ui_qt.widgets.dialog_helper import DialogHelper


_BROWSER_MODES = (
    ("不自动打开", "disable"),
    ("使用默认浏览器", "default"),
    ("使用指定浏览器", "webbrowser"),
)


class CompanionServicePage(BasePage):
    service_state_changed = QtCore.pyqtSignal()
    home_start_failed = QtCore.pyqtSignal(str, str)

    def _set_state(self, state):
        self._state = state
        self._update_ui_for_state()
        self.service_state_changed.emit()

    def is_installed(self):
        from core.companion import registry

        return registry.availability(self.app, registry.get(self.SERVICE_ID))["available"]

    def start_from_home(self, *, auto_open):
        if self._is_busy() or self._state not in ("ready", "partial"):
            return
        self._home_start_error = ""
        registry = getattr(self.app, "_bg_task_registry", None)
        task_id = registry.register(f"启动 {self._service_name}") if registry else None
        self._home_start = (registry, task_id)
        state = self._state
        try:
            self._start_home_service(auto_open)
        except Exception as exc:
            self._finish_home_start(False, str(exc))
            self._set_state(state)

    def _finish_home_start(self, ok, error):
        task = getattr(self, "_home_start", None)
        if task is None:
            return False
        self._home_start = None
        self._home_start_error = "" if ok else (error or "启动失败，请查看日志。")
        registry, task_id = task
        if task_id is not None:
            registry.complete(task_id, error=not ok)
        if not ok:
            self.home_start_failed.emit(self.SERVICE_ID, self._home_start_error)
        return True

    def open_from_home(self):
        if self._state != "running":
            return
        if self._should_auto_open():
            self._on_open_browser()
        else:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl(self._browser_url()))

    def _setup_service_ui(self, name, options, save_option):
        self._service_name = name
        self._inputs = []
        self._form_labels = []
        self._version_rows = []
        self._version_notes = []
        self._sections = []

        page = QtWidgets.QVBoxLayout(self)
        page.setContentsMargins(12, 12, 12, 12)
        page.setSpacing(8)
        launch = self._add_section(page, "启动控制", QtWidgets.QHBoxLayout, 15)
        form = self._layout_surface(QtWidgets.QWidget())
        self._settings = QtWidgets.QGridLayout(form)
        self._settings.setContentsMargins(0, 0, 0, 0)
        self._settings.setHorizontalSpacing(20)
        self._settings.setVerticalSpacing(8)
        self._settings.setColumnStretch(1, 1)
        launch.addWidget(form, 1)
        self._ports = QtWidgets.QHBoxLayout()
        self._ports.setSpacing(12)
        self._ports.addStretch()
        self._settings.addLayout(self._ports, 0, 0, 1, 2)
        self._setup_port_fields()
        self._setup_browser_settings(name, options, save_option)

        self._btn_container = self._layout_surface(QtWidgets.QWidget())
        self._dpi_sized_widgets.append((self._btn_container, "setFixedWidth", 180))
        actions = QtWidgets.QVBoxLayout(self._btn_container)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(8)
        launch.addWidget(self._btn_container)
        self._btn_primary = self._button("", self._on_primary_clicked, 60)
        self._btn_open = self._button("🌐 打开网页", self._on_open_browser, 40)
        for button, stretch in ((self._btn_primary, 4), (self._btn_open, 1)):
            button.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
            actions.addWidget(button, stretch)

        version = self._add_section(page, "版本与更新", QtWidgets.QHBoxLayout, 12)
        self._version_info_card = QtWidgets.QFrame()
        self._version_info_card.setObjectName("companionVersionCard")
        self._version_info_card.setAttribute(QtCore.Qt.WA_StyledBackground, True)
        self._version_grid = QtWidgets.QGridLayout(self._version_info_card)
        self._version_grid.setContentsMargins(10, 8, 10, 8)
        self._version_grid.setHorizontalSpacing(12)
        self._version_grid.setVerticalSpacing(2)
        self._version_grid.setColumnStretch(0, 1)
        self._version_grid.setColumnStretch(1, 1)
        version.addWidget(self._version_info_card, 1)
        self._version_item = self._add_version_item("版本", "🏷️", 0, 0)
        self._config_status_item = self._add_version_item("状态", "🔎", 0, 1)
        update_actions = self._layout_surface(QtWidgets.QWidget())
        self._dpi_sized_widgets.append((update_actions, "setFixedWidth", 120))
        self._version_actions = QtWidgets.QVBoxLayout(update_actions)
        self._version_actions.setContentsMargins(0, 0, 0, 0)
        self._version_actions.setSpacing(6)
        version.addWidget(update_actions, alignment=QtCore.Qt.AlignTop)
        self._btn_update = self._button("🔄 更新", self._on_update_clicked, 36)
        self._version_actions.addWidget(self._btn_update)
        self._btn_remove = DestructiveButton("🗑 移除", self.theme_manager.styles)
        self._btn_remove.setCursor(QtCore.Qt.PointingHandCursor)
        self._btn_remove.clicked.connect(self._on_remove_clicked)
        self._btn_remove.setEnabled(False)
        self._btn_remove.setToolTip("停止服务后可移除，安装目录会完整保留到备份位置。")
        self._dpi_sized_widgets.append((self._btn_remove, "setMinimumHeight", 36))
        self._version_actions.addWidget(self._btn_remove)
        self._setup_log_view(page)

    def _remove_companion_service(self, manager, removing_state):
        if not self._btn_remove.isEnabled() or self._is_busy():
            return
        root = self._availability().get("root")
        if not root or not Path(root).is_dir():
            DialogHelper.show_warning(self, "无法移除", "当前环境没有可移除的安装目录。")
            return
        name = self._service_name
        dialog = CustomConfirmDialog(
            parent=self, title=f"移除 {name}",
            content=(f"将从当前环境移除以下目录：\n\n{root}\n\n"
                     "安装目录及其中的用户数据会完整移到整合包的 launcher/removed-services。"),
            buttons=[{"text": "取消", "role": "normal"}, {"text": "确认移除", "role": "destructive"}],
            default_index=0, theme_manager=self.theme_manager,
        )
        dialog.exec_()
        if dialog.get_result() != 1 or not self._btn_remove.isEnabled():
            return
        self._set_state(removing_state)

        def on_done(result):
            self._reset_deps_cache()
            self._refresh_state(force=True)
            if result.get("ok"):
                DialogHelper.show_info(self, "已移除", f"{name} 已移除。备份位置：\n{result['backup_path']}")
            else:
                DialogHelper.show_warning(self, "移除失败", result.get("error") or "操作失败，请查看启动器日志。")

        self._run_with_progress(f"移除 {name}", lambda _: manager.remove(expected_root=Path(root)), on_done)

    def _start_status_polling(self):
        self._state_check_timer = QtCore.QTimer(self)
        self._state_check_timer.timeout.connect(self._poll_status)
        self._state_check_timer.start(5000)

    def _add_section(self, page, title, layout_type, spacing, *, stretch=0):
        group = QtWidgets.QGroupBox(title)
        layout = layout_type(group)
        layout.setContentsMargins(8, 12, 8, 12)
        layout.setSpacing(spacing)
        page.addWidget(group, stretch)
        self._sections.append(group)
        return layout

    @staticmethod
    def _layout_surface(widget):
        # The root window gives every QWidget an opaque background unless overridden.
        widget.setProperty("companionLayout", True)
        widget.setAttribute(QtCore.Qt.WA_StyledBackground, True)
        widget.setStyleSheet('QWidget[companionLayout="true"] { background: transparent; }')
        return widget

    def _setup_log_view(self, page):
        logs = self._add_section(page, "实时日志", QtWidgets.QVBoxLayout, 6, stretch=1)
        self._log_view = QtWidgets.QPlainTextEdit()
        self._log_view.setReadOnly(True)
        self._log_view.setLineWrapMode(QtWidgets.QPlainTextEdit.NoWrap)
        self._log_view.setMaximumBlockCount(5000)
        logs.addWidget(self._log_view, 1)
        toolbar = QtWidgets.QHBoxLayout()
        toolbar.setSpacing(4)
        self._btn_log_clear = self._button("🧹 清空", self._on_clear_log)
        self._btn_log_open = self._button("📂 打开日志文件", self._open_log_file)
        toolbar.addWidget(self._btn_log_clear)
        toolbar.addWidget(self._btn_log_open)
        toolbar.addStretch()
        logs.addLayout(toolbar)

    def _button(self, label, callback, min_height=None):
        button = QtWidgets.QPushButton(label)
        button.setCursor(QtCore.Qt.PointingHandCursor)
        button.clicked.connect(callback)
        if min_height is not None:
            self._dpi_sized_widgets.append((button, "setMinimumHeight", min_height))
        return button

    def _setup_browser_settings(self, name, options, save_option):
        self._open_combo = NoWheelComboBox()
        for label, mode in _BROWSER_MODES:
            self._open_combo.addItem(label, mode)
        index = self._open_combo.findData(options().get("browser_open_mode"))
        self._open_combo.setCurrentIndex(index if index >= 0 else self._open_combo.findData("default"))
        self._open_combo.setToolTip(f"启动后自动打开浏览器访问 {name}")

        def choose_browser():
            path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "选择浏览器", options().get("custom_browser_path") or "",
                "可执行文件 (*.exe);;所有文件 (*)",
            )
            if path:
                save_option("custom_browser_path", path)

        self._cpath_btn = self._button("", choose_browser)
        self._cpath_btn.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_DirOpenIcon))
        self._cpath_btn.setIconSize(QtCore.QSize(14, 14))
        self._cpath_btn.setToolTip("选择浏览器可执行文件")
        self._cpath_btn.setAccessibleName("选择浏览器可执行文件")
        self._dpi_sized_widgets.append((self._cpath_btn, "setFixedWidth", 32))
        self._add_setting_row(1, "自动打开浏览器", self._open_combo, self._cpath_btn)

        def update_browser_mode():
            mode = self._open_combo.currentData() or "default"
            save_option("browser_open_mode", mode)
            self._cpath_btn.setVisible(mode == "webbrowser")

        self._open_combo.currentIndexChanged.connect(update_browser_mode)
        self._cpath_btn.setVisible(self._open_combo.currentData() == "webbrowser")

    def _setting_label(self, title, buddy):
        label = QtWidgets.QLabel(title + "：")
        label.setBuddy(buddy)
        self._form_labels.append(label)
        return label

    def _add_setting_row(self, row, title, *widgets):
        self._settings.addWidget(self._setting_label(title, widgets[0]), row, 0)
        fields = QtWidgets.QHBoxLayout()
        fields.setSpacing(8)
        for widget in widgets:
            fields.addWidget(widget)
        fields.addStretch()
        self._settings.addLayout(fields, row, 1)
        self._inputs.extend(widgets)

    def _add_port(self, title, key, default, tooltip, options, save_option):
        edit = QtWidgets.QLineEdit(str(options().get(key) or default))
        edit.setToolTip(tooltip)
        edit.textChanged.connect(lambda value: save_option(key, value.strip() or str(default)))
        self._dpi_sized_widgets.append((edit, "setFixedWidth", 60))
        self._inputs.append(edit)
        self._add_port_widget(self._setting_label(title, edit))
        self._add_port_widget(edit)
        return edit

    def _add_port_widget(self, widget):
        self._ports.insertWidget(self._ports.count() - 1, widget)

    def _add_version_item(self, title, icon, row, column, *, detail=False):
        item = self._layout_surface(QtWidgets.QFrame())
        cells = QtWidgets.QHBoxLayout(item)
        cells.setContentsMargins(5, 2, 5, 2)
        cells.setSpacing(8)
        if not detail:
            cells.setAlignment(QtCore.Qt.AlignCenter)
        icon_label = QtWidgets.QLabel(icon)
        title_label = QtWidgets.QLabel(title + " :")
        value = QtWidgets.QLabel("—")
        value.setTextFormat(QtCore.Qt.PlainText)
        if detail:
            value.setWordWrap(True)
            value.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
            value.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        cells.addWidget(icon_label)
        cells.addWidget(title_label)
        cells.addWidget(value, int(detail))
        self._version_rows.append((icon_label, title_label, value))
        self._version_grid.addWidget(item, row, column, 1, 2 if detail else 1)
        return item

    def _add_version_note(self, text, row):
        note = QtWidgets.QLabel(text)
        note.setWordWrap(True)
        self._version_notes.append(note)
        self._version_grid.addWidget(note, row, 0, 1, 2)

    def _set_version_item_value(self, item, text, is_error=False):
        value = item.layout().itemAt(2).widget()
        value.setText(str(text))
        value.setToolTip(str(text))
        value.setProperty("serviceError", is_error)
        self._style_version_value(value, self.theme_manager.styles)

    @staticmethod
    def _style_version_value(label, styles):
        token, fallback = ("error", "#EF4444") if label.property("serviceError") else ("text", "#E5E7EB")
        color = styles.c.get(token, fallback)
        label.setStyleSheet(
            f'font: bold {styles._pt(10)}pt "Segoe UI", "Microsoft YaHei UI";'
            f' color: {color}; background: transparent;'
        )

    def _on_theme_changed(self, theme_styles):
        self.update_theme(theme_styles)

    def update_theme(self, theme_styles=None):
        styles = theme_styles or self.theme_manager.styles
        super().update_theme(styles)
        primary = styles.primary_button_style()
        secondary = styles.secondary_button_style()
        input_style = styles.input_style()
        muted = styles.c.get("label_muted", "#9CA3AF")
        for button in (self._btn_primary, self._btn_open, self._btn_update):
            button.setStyleSheet(primary)
        self._btn_remove.update_theme(styles)
        for button in (self._btn_log_clear, self._btn_log_open):
            button.setStyleSheet(secondary)
        for widget in self._inputs:
            widget.setStyleSheet(input_style)
        for label in self._form_labels:
            label.setStyleSheet(f"color: {muted}; font-weight: bold;")
        for icon, title, value in self._version_rows:
            icon.setStyleSheet(f"font-size: {styles._pt(14)}pt; background: transparent;")
            title.setStyleSheet(
                f'color: {muted}; font: bold {styles._pt(9)}pt "Microsoft YaHei UI";'
                ' background: transparent;'
            )
            self._style_version_value(value, styles)
        for note in self._version_notes:
            note.setStyleSheet(f"color: {muted}; background: transparent;")
        self._version_info_card.setStyleSheet(
            "QFrame#companionVersionCard {"
            f" background-color: {styles.c.get('card_bg', '#1F2937')};"
            f" border: 1px solid {styles.c.get('card_border', '#374151')};"
            " border-radius: 6px; }"
        )
        self._log_view.setStyleSheet(
            "QPlainTextEdit {"
            f" background-color: {styles.c.get('input_readonly_bg', '#1F2937')};"
            f" color: {styles.c.get('input_readonly_text', '#9CA3AF')};"
            f" font: {styles._pt(9)}pt 'Consolas';"
            f" border: 1px solid {styles.c.get('input_border', '#4B5563')};"
            " border-radius: 6px; }"
        )
        for section in self._sections:
            refresh_section_shadow(section)
