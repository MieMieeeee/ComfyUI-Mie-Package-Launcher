"""
版本与更新区块
从 launch_page.py 提取的 VersionSection 类
"""

from core.i18n import tr
from PyQt5 import QtWidgets, QtCore
from PyQt5.QtCore import Qt
from ui_qt.theme_styles import ThemeColors, ThemeStyles
from ui_qt.visual_icons import icon_accent, line_icon
from ui_qt.widgets.cards import refresh_section_shadow
from ui_qt.widgets.custom import NoWheelComboBox


class VersionSection(QtWidgets.QWidget):
    """
    版本与更新区块控件
    
    包含：版本信息网格、内核升级策略选项、刷新按钮、更新按钮
    """

    def __init__(self, app_context, theme_manager=None, parent=None):
        super().__init__(parent)
        self.app = app_context
        self.theme_manager = theme_manager
        self._setup_ui()

        # 注册主题监听
        if self.theme_manager:
            self.theme_manager.register_listener(self._on_theme_changed)

    # DPI 缩放 helper —— 每次调用读 self.theme_manager.styles 的【当前】实例。
    # set_scale 会新建 ThemeStyles 替换 self.styles（theme_manager.py）；若像旧
    # 代码那样在 __init__ 把 self._px 绑定到当时实例的 _px 方法，DPI 变化后
    # self._px 永远停在首次 scale（与 qt_app.self._sp 同族 bug，见
    # test_sp_reads_live_scale）。改成方法后所有 self._px(x)/self._pt(x)
    # 调用点零改动（属性→方法，调用语法一致）。
    def _px(self, base):
        styles = getattr(self.theme_manager, "styles", None) if self.theme_manager else None
        return styles._px(base) if styles else base

    def _pt(self, base):
        styles = getattr(self.theme_manager, "styles", None) if self.theme_manager else None
        return styles._pt(base) if styles else base

    def _setup_ui(self):
        """设置 UI"""
        _pt = self._pt
        lbl_style = f"color: {self._get_label_color()}; font: {_pt(10)}pt 'Microsoft YaHei UI';"

        # 主布局
        main_layout = QtWidgets.QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 表单组
        form_group = QtWidgets.QGroupBox(tr("companion.version_updates"))
        form_layout = QtWidgets.QVBoxLayout(form_group)
        form_layout.setContentsMargins(8, 8, 8, 8)
        form_layout.setSpacing(0)

        main_layout.addWidget(form_group)

        # 版本信息网格
        grid = self._version_grid = QtWidgets.QGridLayout()
        self._size_version_grid()
        form_layout.addLayout(grid)

        self._version_label_refs = []
        try:
            self._version_title_refs = []
            self._version_value_refs = []
        except Exception:
            pass

        self._version_icons = []
        version_items = [
            (tr("version.core"), getattr(self.app, 'comfyui_version', None), "chip", "violet"),
            (tr("version.frontend"), getattr(self.app, 'frontend_version', None), "browser", "blue"),
            (tr("version.templates"), getattr(self.app, 'template_version', None), "layers", "amber"),
            ("Python", getattr(self.app, 'python_version', None), "terminal", "mint"),
            ("Torch", getattr(self.app, 'torch_version', None), "flame", "rose"),
            ("Git", getattr(self.app, 'git_status', None), "commit", "mint"),
            (tr("common.gpu_driver"), getattr(self.app, 'gpu_driver_status', None), "screen", "blue"),
        ]

        for index, (title, source, icon, accent) in enumerate(version_items):
            item = self._create_version_item(title, source or tr("version.loading"), icon, accent)
            row, column = divmod(index, 4)
            span = 2 if title == tr("common.gpu_driver") else 1
            grid.addLayout(item, row, column, 1, span)

        for column in range(4):
            grid.setColumnStretch(column, 1)

        opts_row = QtWidgets.QHBoxLayout()
        opts_row.setContentsMargins(0, 0, 0, 0)
        opts_row.setSpacing(12)

        lbl_st = QtWidgets.QLabel(tr("version.core_updates"))
        lbl_st.setStyleSheet(lbl_style)

        self.cb_stable = QtWidgets.QCheckBox(tr("version.stable_only"))
        try:
            self.cb_stable.setChecked(self.app.stable_only_var.get())
            self.cb_stable.toggled.connect(lambda c: (self.app.stable_only_var.set(c), self._save_config()))
        except Exception:
            pass

        self.cb_deps = QtWidgets.QCheckBox(tr("version.update_dependencies"))
        try:
            self.cb_deps.setChecked(self.app.auto_update_deps_var.get())
            self.cb_deps.toggled.connect(lambda c: (self.app.auto_update_deps_var.set(c), self._save_config()))
        except Exception:
            pass

        self.btn_update = QtWidgets.QPushButton(tr("common.update"))
        self.btn_update.setCursor(Qt.PointingHandCursor)
        self.btn_update.setStyleSheet(self._get_primary_button_style())
        try:
            w1 = self.btn_update.sizeHint().width()
            self.btn_update.setText(tr("common.updating"))
            w2 = self.btn_update.sizeHint().width()
            self.btn_update.setText(tr("common.update"))
            self.btn_update.setMinimumWidth(max(w1, w2))
        except Exception:
            pass
        self.btn_update.clicked.connect(self._on_update_clicked)

        # 刷新按钮
        self.btn_refresh = QtWidgets.QPushButton(tr("common.refresh"))
        self.btn_refresh.setCursor(Qt.PointingHandCursor)
        self.btn_refresh.setStyleSheet(self._secondary_button_style())
        try:
            w1 = self.btn_refresh.sizeHint().width()
            self.btn_refresh.setText(tr("common.refreshing"))
            w2 = self.btn_refresh.sizeHint().width()
            self.btn_refresh.setText(tr("common.refresh"))
            self.btn_refresh.setMinimumWidth(max(w1, w2))
        except Exception:
            pass
        self.btn_refresh.clicked.connect(self._on_refresh_clicked)

        # 超时选择器
        lbl_timeout = QtWidgets.QLabel(tr("version.timeout"))
        lbl_timeout.setStyleSheet(lbl_style)

        self.timeout_combo = NoWheelComboBox()
        for seconds in (60, 120, 180, 300, 600):
            self.timeout_combo.addItem(tr(f"version.{seconds}s"), seconds)
        self.timeout_combo.setFixedWidth(self._px(85))
        self.timeout_combo.setStyleSheet(self._get_input_style())

        try:
            current_timeout = self.app.update_timeout_var.get()
            timeout_map = {60: 0, 120: 1, 180: 2, 300: 3, 600: 4}
            self.timeout_combo.setCurrentIndex(timeout_map.get(current_timeout, 1))

            def _timeout_changed(index):
                try:
                    seconds = self.timeout_combo.itemData(index)
                    self.app.update_timeout_var.set(seconds)
                    self._save_config()
                except Exception:
                    pass

            self.timeout_combo.currentIndexChanged.connect(_timeout_changed)
        except Exception:
            pass

        opts_row.addWidget(lbl_st)
        opts_row.addWidget(self.cb_stable)
        opts_row.addSpacing(12)
        opts_row.addWidget(self.cb_deps)
        opts_row.addSpacing(12)
        opts_row.addWidget(lbl_timeout)
        opts_row.addWidget(self.timeout_combo)
        opts_row.addStretch(1)
        opts_row.addWidget(self.btn_refresh)
        opts_row.addSpacing(8)
        opts_row.addWidget(self.btn_update)
        form_layout.addLayout(opts_row)

        # 阴影效果：DPI 变化时需重建（见 _apply_shadow / update_theme）。
        self._form_group = form_group
        self._apply_shadow()

        # DPI 相关尺寸：DPI 变化时需重算（见 _reapply_dpi_sizes / update_theme）。
        # 元素：(widget, setter_name, base_int_or_tuple)；setter_name 为原生 Qt setter（getattr 分发）。
        self._dpi_sized_widgets = [
            (self.timeout_combo, "setFixedWidth", 85),
        ]

    def _create_version_item(self, title, value_source, icon, accent):
        """创建版本信息条目"""
        hb = QtWidgets.QHBoxLayout()
        hb.setContentsMargins(0, 0, 0, 0)
        hb.setSpacing(self._px(7))
        hb.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        icon_lbl = QtWidgets.QLabel()
        self._version_icons.append((icon_lbl, icon, accent))
        self._set_metric_icon(icon_lbl, icon, accent)
        hb.addWidget(icon_lbl)

        t = QtWidgets.QLabel(f"{title} :")
        t.setStyleSheet(f'color: {self._get_label_color()}; font: {self._pt(9)}pt "Microsoft YaHei UI"; background: transparent;')
        hb.addWidget(t)
        try:
            self._version_title_refs.append(t)
        except Exception:
            pass

        v_text = str(value_source.get() if hasattr(value_source, "get") else value_source)
        v = QtWidgets.QLabel(v_text)
        v.setProperty("driverVersion", title == tr("common.gpu_driver"))
        v.setTextFormat(Qt.PlainText)
        v.setWordWrap(True)
        v.setToolTip(v_text)

        self._style_version_value(v)
        hb.addWidget(v, 1)

        if hasattr(value_source, "bind"):
            def _update_v(val, vv=v):
                vv.setText(str(val))
                vv.setToolTip(str(val))
                self._style_version_value(vv)
            value_source.bind(_update_v)
        try:
            self._version_value_refs.append(v)
        except Exception:
            pass

        return hb

    def _size_version_grid(self):
        grid = self._version_grid
        grid.setHorizontalSpacing(self._px(16))
        grid.setVerticalSpacing(self._px(9))
        grid.setContentsMargins(self._px(10), self._px(7), self._px(10), self._px(11))

    def _style_version_value(self, label):
        driver_error = label.property("driverVersion") and tr("version.cpu_only") in label.text()
        color = self._get_error_color() if driver_error else self._get_text_color()
        label.setStyleSheet(f'font: bold {self._pt(10)}pt "Segoe UI", "Microsoft YaHei UI"; color: {color}; background: transparent;')

    def _set_metric_icon(self, label, name, accent):
        size = self._px(17)
        dark = getattr(getattr(self.theme_manager, "colors", None), "dark", True)
        color = icon_accent(accent, dark)
        label.setPixmap(line_icon(name, size, color).pixmap(size))

    def _secondary_button_style(self):
        styles = self.theme_manager.styles if self.theme_manager else ThemeStyles(ThemeColors())
        return styles.secondary_button_style()

    def _on_update_clicked(self):
        """点击更新时，按钮显示"更新中..."，禁用并变灰，完成后恢复"""
        btn = self.btn_update
        if getattr(self.app, "_update_running", False):
            return
        if btn:
            try:
                btn.setText(tr("version.updating"))
                btn.setEnabled(False)
                QtWidgets.QApplication.processEvents()
            except Exception:
                pass
        try:
            stable_only = self.app.stable_only_var.get() if hasattr(self.app, 'stable_only_var') else True
            self.app.start_update(
                stable_only,
                on_done=lambda: (btn.setText(tr("common.update")), btn.setEnabled(True)) if btn else None,
            )
        except Exception:
            if btn:
                try:
                    btn.setText(tr("common.update"))
                    btn.setEnabled(True)
                except Exception:
                    pass

    def _on_refresh_clicked(self):
        """刷新版本信息"""
        btn = self.btn_refresh
        if btn:
            try:
                btn.setText(tr("common.refreshing"))
                btn.setEnabled(False)
                QtWidgets.QApplication.processEvents()
            except Exception:
                pass
        try:
            self.app.get_version_info("all")
        except Exception:
            pass
        # 延迟恢复按钮状态
        def _restore():
            if btn:
                try:
                    btn.setText(tr("common.refresh"))
                    btn.setEnabled(True)
                except Exception:
                    pass
        QtCore.QTimer.singleShot(1500, _restore)

    def _get_label_color(self):
        """获取标签颜色"""
        try:
            if self.theme_manager and hasattr(self.theme_manager, 'colors'):
                return self.theme_manager.colors.get('label_muted', '#9CA3AF')
        except Exception:
            pass
        return '#9CA3AF'

    def _get_text_color(self):
        """获取文本颜色"""
        try:
            if self.theme_manager and hasattr(self.theme_manager, 'colors'):
                return self.theme_manager.colors.get('text', '#E5E7EB')
        except Exception:
            pass
        return '#E5E7EB'

    def _get_error_color(self):
        """获取错误颜色"""
        try:
            if self.theme_manager and hasattr(self.theme_manager, 'colors'):
                return self.theme_manager.colors.get('error', '#EF4444')
        except Exception:
            pass
        return '#EF4444'

    def _get_input_style(self):
        """获取输入框样式"""
        try:
            if self.theme_manager and hasattr(self.theme_manager, 'styles'):
                return self.theme_manager.styles.input_style()
        except Exception:
            pass
        # 返回默认样式
        return """
        QComboBox, QLineEdit, QPushButton {
            min-height: 28px;
            border: 1px solid #4B5563;
            border-radius: 6px;
            padding: 2px 8px;
            color: #E5E7EB;
            background-color: rgba(0, 0, 0, 0.3);
        }
        """

    def _get_primary_button_style(self):
        """获取主要按钮样式"""
        try:
            if self.theme_manager and hasattr(self.theme_manager, 'styles'):
                return self.theme_manager.styles.primary_button_style()
        except Exception:
            pass
        return """
        QPushButton {
            min-height: 28px;
            border: 1px solid #4B5563;
            border-radius: 6px;
            padding: 2px 12px;
            color: #E5E7EB;
            background-color: rgba(75, 85, 99, 0.5);
        }
        QPushButton:hover {
            background-color: rgba(75, 85, 99, 0.8);
        }
        """

    def _save_config(self):
        """保存配置"""
        try:
            if hasattr(self.app, 'save_config'):
                self.app.save_config()
        except Exception:
            pass

    def _on_theme_changed(self, theme_styles):
        """主题变更回调"""
        self.update_theme(theme_styles)

    def _apply_shadow(self):
        group = getattr(self, "_form_group", None)
        if group is not None:
            refresh_section_shadow(group)

    def _reapply_dpi_sizes(self):
        """重算所有用 _px() / sizeHint() 设定的 DPI 相关尺寸（DPI 变化时调用）。"""
        _px = self._px
        for w, setter_name, base in getattr(self, "_dpi_sized_widgets", []):
            try:
                setter = getattr(w, setter_name)
                if isinstance(base, tuple):
                    setter(_px(base[0]), _px(base[1]))
                else:
                    setter(_px(base))
            except Exception:
                pass
        # btn_update / btn_refresh 的 minWidth 按文本 sizeHint 算，DPI 变化后字体重测，
        # 需重走一遍 _setup_ui 里的临时 setText 测量法。
        self._reapply_btn_min_width(getattr(self, "btn_update", None), tr("common.updating"), tr("common.update"))
        self._reapply_btn_min_width(getattr(self, "btn_refresh", None), tr("common.refreshing"), tr("common.refresh"))

    def _reapply_btn_min_width(self, btn, transient_text, final_text):
        if btn is None:
            return
        try:
            w1 = btn.sizeHint().width()
            btn.setText(transient_text)
            w2 = btn.sizeHint().width()
            btn.setText(final_text)
            btn.setMinimumWidth(max(w1, w2))
        except Exception:
            pass

    def update_theme(self, theme_styles=None):
        """更新主题"""
        label_muted = self._get_label_color()
        for label in self._version_title_refs:
            label.setStyleSheet(f'color: {label_muted}; font: {self._pt(9)}pt "Microsoft YaHei UI"; background: transparent;')
        for label in self._version_value_refs:
            self._style_version_value(label)

        self._size_version_grid()
        for index, (label, icon, accent) in enumerate(self._version_icons):
            self._version_grid.itemAt(index).layout().setSpacing(self._px(7))
            self._set_metric_icon(label, icon, accent)

        # 更新按钮样式
        if hasattr(self, 'btn_update'):
            self.btn_update.setStyleSheet(self._get_primary_button_style())
        if hasattr(self, 'btn_refresh'):
            self.btn_refresh.setStyleSheet(self._secondary_button_style())
        
        # 更新输入框样式
        input_style = self._get_input_style()
        if hasattr(self, 'timeout_combo'):
            self.timeout_combo.setStyleSheet(input_style)

        # DPI 变化时重算尺寸 + 重建阴影（消除 QGraphicsDropShadowEffect 缓存残影）
        self._reapply_dpi_sizes()
        self._apply_shadow()
