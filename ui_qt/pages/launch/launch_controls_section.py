"""
启动控制区块
从 launch_page.py 提取的 LaunchControlsSection 类
"""

from core.i18n import tr
from PyQt5 import QtWidgets, QtCore, QtGui
from PyQt5.QtCore import Qt
from ui_qt.widgets.cards import refresh_section_shadow
from ui_qt.widgets.custom import NoWheelComboBox


class LaunchControlsSection(QtWidgets.QWidget):
    """
    启动控制区块控件
    
    包含：GPU/CPU模式、端口设置、局域网访问、显存策略、
    注意力优化、浏览器选择、FP16/API/插件选项、额外启动参数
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
        lbl_style = f"color: {self._get_label_color()}; font-weight: bold;"

        # 主布局
        main_layout = QtWidgets.QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 表单组
        form_group = QtWidgets.QGroupBox(tr("launch.controls"))
        form_layout = QtWidgets.QGridLayout(form_group)
        form_layout.setColumnStretch(1, 1)
        form_layout.setColumnStretch(3, 1)
        form_layout.setColumnMinimumWidth(0, self._px(78))
        form_layout.setHorizontalSpacing(self._px(12))
        form_layout.setVerticalSpacing(8)
        form_layout.setContentsMargins(8, 12, 8, 12)

        main_layout.addWidget(form_group)

        # 阴影效果：DPI 变化时需重建（见 _apply_shadow / update_theme）。
        self._form_group = form_group
        self._apply_shadow()

        # ============== 运行模式 ==============
        mode_label = QtWidgets.QLabel(tr("launch_controls.mode"))
        mode_label.setStyleSheet(lbl_style)
        mode_container = QtWidgets.QWidget()
        mode_layout = QtWidgets.QHBoxLayout(mode_container)
        mode_layout.setContentsMargins(0, 0, 0, 0)
        mode_layout.setSpacing(15)

        modes = [("GPU", "gpu"), ("CPU", "cpu")]
        for label, val in modes:
            rb = QtWidgets.QRadioButton(label)
            if hasattr(self.app, 'compute_mode'):
                rb.setChecked(self.app.compute_mode.get() == val)
                rb.toggled.connect(lambda c, v=val: (self.app.compute_mode.set(v) if c else None, self._save_config()))
            rb.setToolTip(tr("launch_controls.choose_gpu_recommended_or_cpu"))
            mode_layout.addWidget(rb)
        mode_layout.addStretch(1)

        form_layout.addWidget(mode_label, 0, 0)
        form_layout.addWidget(mode_container, 0, 1)

        # ============== 端口号 + 局域网访问 ==============
        port_label = QtWidgets.QLabel(tr("launch_controls.port"))
        port_label.setStyleSheet(lbl_style)
        self._port_edit = port_edit = QtWidgets.QLineEdit()
        port_edit.setObjectName("LaunchPort")
        port_edit.setAlignment(Qt.AlignCenter)
        port_edit.setStyleSheet(self._get_input_style() + self._PORT_PADDING)
        port_edit.setFixedWidth(self._px(60))
        if hasattr(self.app, 'custom_port'):
            port_edit.setText(self.app.custom_port.get())
            port_edit.textChanged.connect(lambda v: (self.app.custom_port.set(v), self._save_config()))
        port_edit.setToolTip(tr("launch_controls.comfyui_web_server_port_default_8188"))

        listen_chk = QtWidgets.QCheckBox(tr("launch_controls.allow_lan_access"))
        if hasattr(self.app, 'listen_all'):
            listen_chk.setChecked(self.app.listen_all.get())
            listen_chk.toggled.connect(lambda v: (self.app.listen_all.set(v), self._save_config()))
        listen_chk.setToolTip(tr("launch_controls.let_other_devices_on_the_lan"))

        hbox_port = QtWidgets.QHBoxLayout()
        hbox_port.setContentsMargins(0, 0, 0, 0)
        hbox_port.setSpacing(15)
        hbox_port.addWidget(port_label)
        hbox_port.addWidget(port_edit)
        hbox_port.addWidget(listen_chk)
        hbox_port.addStretch(1)
        form_layout.addLayout(hbox_port, 0, 2, 1, 2)

        # ============== 显存策略 ==============
        opt_label = QtWidgets.QLabel(tr("launch_controls.vram"))
        opt_label.setStyleSheet(lbl_style)
        opt_widget = NoWheelComboBox()
        opt_widget.addItems([
            tr("launch_controls.auto_recommended"),
            tr("launch_controls.high_vram"),
            tr("launch_controls.low_vram"),
            tr("launch_controls.no_vram"),
        ])
        opt_widget.setStyleSheet(self._get_input_style())

        if hasattr(self.app, 'vram_mode'):
            # 第 0 项为空字符串，表示不加任何 --*vram 参数，让 ComfyUI 自己选择
            # 注：ComfyUI 自 #13922 (2026-05-15) 起已移除 --normalvram，故此处不再提供该选项；
            # 存量 config 中残留的 --normalvram 在 qt_app/headless_app 加载时已归一化为 ""。
            vram_map_vals = ["", "--highvram", "--lowvram", "--novram"]
            cur_vram = (self.app.vram_mode.get() or "").strip()
            if cur_vram in vram_map_vals:
                opt_widget.setCurrentIndex(vram_map_vals.index(cur_vram))
            else:
                # 未设置或未知值时，默认让 ComfyUI 决定
                opt_widget.setCurrentIndex(0)
            opt_widget.currentIndexChanged.connect(
                lambda i: (self.app.vram_mode.set(vram_map_vals[i]), self._save_config())
            )
        opt_widget.setToolTip(tr("launch_controls.let_comfyui_manage_vram_unless_you"))

        # ============== 注意力优化 ==============
        attn_label = QtWidgets.QLabel(tr("launch_controls.attention"))
        attn_label.setStyleSheet(lbl_style)
        attn_combo = NoWheelComboBox()
        attn_combo.setStyleSheet(self._get_input_style())

        attn_opts = [
            (tr("launch_controls.default"), ""),
            ("PyTorch (SDPA)", "--use-pytorch-cross-attention"),
            ("Flash Attention", "--use-flash-attention"),
            ("Sage Attention", "--use-sage-attention"),
            (tr("launch_controls.kitchen_attention_built_in"), "--use-ck-attention"),
            ("Split Attention", "--use-split-cross-attention"),
            ("Quad Attention", "--use-quad-cross-attention"),
        ]
        for name, val in attn_opts:
            attn_combo.addItem(name, val)

        if hasattr(self.app, 'attention_mode'):
            cur_attn = self.app.attention_mode.get() or ""
            found_attn = False
            for i, (name, val) in enumerate(attn_opts):
                if val == cur_attn:
                    attn_combo.setCurrentIndex(i)
                    found_attn = True
                    break
            if not found_attn:
                attn_combo.setCurrentIndex(0)
            attn_combo.currentIndexChanged.connect(lambda i: (self.app.attention_mode.set(attn_opts[i][1]), self._save_config()))
        attn_combo.setToolTip(tr("launch_controls.choose_an_attention_implementation_to_speed"))

        form_layout.addWidget(opt_label, 1, 0)
        form_layout.addWidget(opt_widget, 1, 1)
        form_layout.addWidget(attn_label, 1, 2)
        form_layout.addWidget(attn_combo, 1, 3)

        # ============== 显卡 ==============
        gpu_label = QtWidgets.QLabel(tr("launch_controls.gpu"))
        gpu_label.setStyleSheet(lbl_style)

        gpu_combo = NoWheelComboBox()
        gpu_combo.setMinimumWidth(self._px(220))
        gpu_combo.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        # 让 popup 按最长项自适应宽度，避免下拉里 GPU 名称被裁
        gpu_combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToContents)
        gpu_combo.setStyleSheet(self._get_input_style())
        # data=-1 表示默认（不传 --cuda-device）；>=0 表示 --cuda-device N
        gpu_combo.addItem(tr("common.default"), -1)
        gpu_combo.setToolTip(tr("launch_controls.choose_a_gpu_index_default_lets"))

        def _refresh_gpu_combo(inventory=None):
            """根据 GPU 库存刷新下拉项。inventory 为 None 时主动拉取。"""
            try:
                if inventory is None and hasattr(self.app, "get_gpu_inventory"):
                    inventory = self.app.get_gpu_inventory()
            except Exception:
                inventory = []
            current_data = -1
            try:
                current_data = int(self.app.gpu_device.get())
            except Exception:
                current_data = -1
            try:
                _summary = [(g.get("index"), g.get("name"), g.get("memory_mb")) for g in (inventory or [])]
                if hasattr(self.app, "logger"):
                    self.app.logger.info(
                        "gpu: 刷新下拉 inventory=%d 项 %s current_data=%s",
                        len(_summary), _summary, current_data,
                    )
            except Exception:
                pass
            # 阻断信号，避免重建时触发保存
            try:
                gpu_combo.blockSignals(True)
            except Exception:
                pass
            gpu_combo.clear()
            gpu_combo.addItem(tr("common.default"), -1)
            if not inventory:
                # 没检测到卡：禁用下拉，保持默认项
                gpu_combo.setEnabled(False)
                if current_data != -1:
                    try:
                        self.app.gpu_device.set(-1)
                    except Exception:
                        pass
                gpu_combo.setCurrentIndex(0)
                try:
                    gpu_combo.blockSignals(False)
                except Exception:
                    pass
                return
            # CPU 模式置灰，否则启用
            try:
                is_cpu = (self.app.compute_mode.get() == "cpu")
            except Exception:
                is_cpu = False
            gpu_combo.setEnabled(not is_cpu)
            available_indexes = set()
            for gpu in inventory:
                idx = gpu.get("index", -1)
                if idx < 0:
                    continue
                name = (gpu.get("name") or "Unknown GPU").strip() or "Unknown GPU"
                # 裁掉冗长的 vendor 前缀，让下拉能显示全名
                for prefix in ("NVIDIA GeForce ", "NVIDIA ", "AMD Radeon ", "AMD ", "Intel "):
                    if name.startswith(prefix):
                        name = name[len(prefix):]
                        break
                mem_mb = int(gpu.get("memory_mb") or 0)
                if mem_mb > 0:
                    mem_gb = mem_mb / 1024.0
                    if mem_gb >= 10:
                        mem_text = f"{mem_gb:.0f} GB"
                    else:
                        mem_text = f"{mem_gb:.1f} GB"
                    display = f"GPU {idx}: {name} ({mem_text})"
                else:
                    display = f"GPU {idx}: {name}"
                # 把完整信息放到 tooltip，方便查看
                raw_name = (gpu.get("name") or "").strip()
                mem_part = mem_text if mem_mb > 0 else tr("launch_controls.vram_unknown")
                full_info = f"GPU {idx}: {raw_name} ({mem_part})"
                gpu_combo.addItem(display, idx)
                # 设置 item 的 tooltip：取最后一个 item 即可，因为下拉关闭后能看到
                item_idx = gpu_combo.count() - 1
                try:
                    gpu_combo.setItemData(item_idx, full_info, Qt.ToolTipRole)
                except Exception:
                    pass
                available_indexes.add(idx)
            # 选回当前值；若当前值不在库存中则回退 -1
            if current_data in available_indexes:
                for i in range(gpu_combo.count()):
                    if gpu_combo.itemData(i) == current_data:
                        gpu_combo.setCurrentIndex(i)
                        break
            else:
                gpu_combo.setCurrentIndex(0)
                if current_data != -1:
                    try:
                        self.app.gpu_device.set(-1)
                    except Exception:
                        pass
            try:
                _rows = [(i, gpu_combo.itemText(i), gpu_combo.itemData(i)) for i in range(gpu_combo.count())]
                if hasattr(self.app, "logger"):
                    self.app.logger.info(
                        "gpu: 下拉框已重建 共 %d 行 %s; currentIndex=%d",
                        len(_rows), _rows, gpu_combo.currentIndex(),
                    )
            except Exception:
                pass
            try:
                gpu_combo.blockSignals(False)
            except Exception:
                pass

        def _on_gpu_combo_changed(idx):
            try:
                data = gpu_combo.itemData(idx)
                if data is None:
                    data = -1
                self.app.gpu_device.set(int(data))
                self._save_config()
                try:
                    if hasattr(self.app, "logger"):
                        self.app.logger.info(
                            "gpu: 用户选择 row=%d text=%r userData=%s -> app.gpu_device=%s (已保存)",
                            idx, gpu_combo.itemText(idx), data, self.app.gpu_device.get(),
                        )
                except Exception:
                    pass
            except Exception:
                pass

        gpu_combo.currentIndexChanged.connect(_on_gpu_combo_changed)
        if hasattr(self.app, "register_gpu_inventory_listener"):
            try:
                self._gpu_unregister = self.app.register_gpu_inventory_listener(_refresh_gpu_combo)
            except Exception:
                pass
        # 计算模式联动：CPU 模式下置灰
        def _sync_gpu_enabled():
            try:
                is_cpu = (self.app.compute_mode.get() == "cpu")
            except Exception:
                is_cpu = False
            try:
                inv = self.app.get_gpu_inventory() if hasattr(self.app, "get_gpu_inventory") else []
                gpu_combo.setEnabled(bool(inv) and not is_cpu)
            except Exception:
                pass
        if hasattr(self.app, "compute_mode"):
            try:
                self.app.compute_mode.bind(_sync_gpu_enabled)
            except Exception:
                pass

        # 初始化下拉（已有库存时立即生效）
        _refresh_gpu_combo()

        form_layout.addWidget(gpu_label, 2, 0)
        form_layout.addWidget(gpu_combo, 2, 1)
        self._gpu_label = gpu_label
        self._gpu_combo = gpu_combo

        # ============== 自动打开浏览器 ==============
        open_label = QtWidgets.QLabel(tr("launch_controls.browser"))
        open_label.setStyleSheet(lbl_style)
        open_combo = NoWheelComboBox()
        open_combo.setStyleSheet(self._get_input_style())

        open_opts = [
            (tr("companion.do_not_open"), "disable"),
            (tr("companion.default_browser"), "default"),
            (tr("companion.custom_browser"), "webbrowser"),
        ]
        for name, val in open_opts:
            open_combo.addItem(name, val)

        if hasattr(self.app, 'browser_open_mode'):
            cur_open = self.app.browser_open_mode.get()
            for i, (name, val) in enumerate(open_opts):
                if val == cur_open:
                    open_combo.setCurrentIndex(i)
                    break
            open_combo.currentIndexChanged.connect(lambda i: (self.app.browser_open_mode.set(open_opts[i][1]), self._save_config()))
        open_combo.setToolTip(tr("launch_controls.open_the_web_interface_after_startup"))

        self._cpath_btn = cpath_btn = QtWidgets.QPushButton()
        cpath_btn.setCursor(Qt.PointingHandCursor)
        cpath_btn.setFixedWidth(self._px(32))
        cpath_btn.setStyleSheet(self._get_input_style())
        # 图标按钮没有文字，靠 objectName 定位（测试与样式表都用得上）
        cpath_btn.setObjectName("browserPathButton")
        # 用一个紧凑的目录图标代替原来的"选择浏览器…"长文本按钮
        try:
            cpath_btn.setIcon(self.style().standardIcon(QtWidgets.QStyle.SP_DirOpenIcon))
            cpath_btn.setIconSize(QtCore.QSize(14, 14))
        except Exception:
            cpath_btn.setText("…")
        initial_path = ""
        try:
            if hasattr(self.app, "custom_browser_path"):
                initial_path = (self.app.custom_browser_path.get() or "").strip()
        except Exception:
            initial_path = ""
        if initial_path:
            cpath_btn.setToolTip(tr("launch_controls.selected", initial_path=initial_path))
        else:
            cpath_btn.setToolTip(tr("launch_controls.choose_browser_executable"))

        def _select_browser():
            from PyQt5.QtWidgets import QFileDialog
            file_path, _ = QFileDialog.getOpenFileName(
                self,
                tr("launch_controls.choose_browser_executable"),
                "",
                tr("common.executables_exe_all_files"),
            )
            if not file_path:
                return
            try:
                if hasattr(self.app, "custom_browser_path"):
                    self.app.custom_browser_path.set(file_path)
                try:
                    cpath_btn.setToolTip(tr("launch_controls.selected", initial_path=file_path))
                except Exception:
                    pass
                self._save_config()
            except Exception:
                pass

        try:
            cpath_btn.clicked.connect(_select_browser)
        except Exception:
            pass

        row2_container = QtWidgets.QWidget()
        row2_layout = QtWidgets.QHBoxLayout(row2_container)
        row2_layout.setContentsMargins(0, 0, 0, 0)
        row2_layout.setSpacing(15)
        row2_layout.addWidget(open_combo)
        row2_layout.addWidget(cpath_btn)

        row2_layout.addStretch(1)
        try:
            h = max(open_combo.sizeHint().height(), cpath_btn.sizeHint().height())
            row2_container.setFixedHeight(h)
        except Exception:
            pass

        def _update_cpath_vis():
            try:
                is_custom = (open_combo.currentData() == "webbrowser")
                cpath_btn.setVisible(is_custom)
            except Exception:
                try:
                    cpath_btn.setVisible(False)
                except Exception:
                    pass

        try:
            open_combo.currentIndexChanged.connect(lambda _: _update_cpath_vis())
        except Exception:
            pass
        _update_cpath_vis()

        form_layout.addWidget(open_label, 2, 2)
        form_layout.addWidget(row2_container, 2, 3)

        # ============== 复选框 ==============
        hbox_opts = QtWidgets.QHBoxLayout()
        hbox_opts.setContentsMargins(0, 0, 0, 0)
        hbox_opts.setSpacing(25)

        cb_fast = QtWidgets.QCheckBox(tr("launch_controls.fast_fp16"))
        if hasattr(self.app, 'use_fast_mode'):
            cb_fast.setChecked(self.app.use_fast_mode.get())
            cb_fast.toggled.connect(lambda v: (self.app.use_fast_mode.set(v), self._save_config()))
        cb_fast.setToolTip(tr("launch_controls.use_fp16_accumulation_for_faster_calculations"))

        cb_api = QtWidgets.QCheckBox(tr("launch_controls.disable_api_nodes"))
        if hasattr(self.app, 'disable_api_nodes'):
            cb_api.setChecked(self.app.disable_api_nodes.get())
            cb_api.toggled.connect(lambda v: (self.app.disable_api_nodes.set(v), self._save_config()))
        cb_api.setToolTip(tr("launch_controls.disable_comfyui_api_nodes_to_reduce"))

        cb_dynamic_vram = QtWidgets.QCheckBox(tr("launch_controls.no_dynamic_vram"))
        if hasattr(self.app, 'disable_dynamic_vram'):
            cb_dynamic_vram.setChecked(self.app.disable_dynamic_vram.get())
            cb_dynamic_vram.toggled.connect(lambda v: (self.app.disable_dynamic_vram.set(v), self._save_config()))
        cb_dynamic_vram.setToolTip(tr("launch_controls.disable_dynamic_vram_management_try_this"))

        cb_fast_disk = QtWidgets.QCheckBox(tr("launch_controls.fast_disk_loading"))
        if hasattr(self.app, 'fast_disk'):
            cb_fast_disk.setChecked(self.app.fast_disk.get())
            cb_fast_disk.toggled.connect(lambda v: (self.app.fast_disk.set(v), self._save_config()))
        cb_fast_disk.setToolTip(tr("launch_controls.prefer_nvme_over_unpinned_ram_for"))

        cb_disable_pinned_memory = QtWidgets.QCheckBox(tr("launch_controls.no_pinned_ram"))
        if hasattr(self.app, 'disable_pinned_memory'):
            cb_disable_pinned_memory.setChecked(self.app.disable_pinned_memory.get())
            cb_disable_pinned_memory.toggled.connect(lambda v: (self.app.disable_pinned_memory.set(v), self._save_config()))
        cb_disable_pinned_memory.setToolTip(tr("launch_controls.disable_cuda_page_locked_host_memory"))

        cb_nodes = QtWidgets.QCheckBox(tr("launch_controls.disable_all_nodes"))
        if hasattr(self.app, 'disable_all_custom_nodes'):
            cb_nodes.setChecked(self.app.disable_all_custom_nodes.get())
            cb_nodes.toggled.connect(lambda v: (self.app.disable_all_custom_nodes.set(v), self._save_config()))
        cb_nodes.setToolTip(tr("launch_controls.disable_all_custom_nodes_for_troubleshooting"))

        cb_console = QtWidgets.QCheckBox(tr("launch_controls.show_console"))
        if hasattr(self.app, 'show_console'):
            cb_console.setChecked(self.app.show_console.get())
            cb_console.toggled.connect(lambda v: (
                self.app.show_console.set(v),
                self._save_config()
            ))
        cb_console.setToolTip(tr("launch_controls.show_the_comfyui_console_window_otherwise"))

        # ComfyUI 资源系统（Assets）。默认不勾 = 关闭。
        # 之所以要显式给 --disable-assets：启动器一直带 --windows-standalone-build，
        # 而那个开关会让 Assets 默认开启（ComfyUI 核心默认是关的）。实测代价：
        # NAS / 网络盘模型库首次扫描要几分钟、硬盘狂响；同一目录第二个 ComfyUI
        # 实例会因共用数据库直接退出。所以默认关、要用再勾。
        cb_assets = QtWidgets.QCheckBox(tr("launch_controls.enable_assets"))
        if hasattr(self.app, 'enable_assets'):
            cb_assets.setChecked(self.app.enable_assets.get())
            cb_assets.toggled.connect(lambda v: (
                self.app.enable_assets.set(v),
                self._save_config()
            ))
        cb_assets.setToolTip(
            tr("launch_controls.comfyui_0_40_can_index_models")
        )

        # 同一行 checkbox 起始点对齐：setMinimumWidth 不够（QCheckBox 内部 indicator 不一定严格左对齐）。
        # 改成把 cb 包到 fixed-width 容器 + AlignLeft，强制 indicator 落在容器左边缘。
        # 每列容器宽度由 _recompute_option_box_widths() 按 QSS 渲染字体计算，
        # 构造时一次 + update_theme（主题切换 / set_scale）时重算。
        self._option_checkboxes = [
            cb_fast, cb_fast_disk, cb_disable_pinned_memory,
            cb_dynamic_vram, cb_api, cb_nodes, cb_assets, cb_console,
        ]

        def _align_wrap(cb):
            box = QtWidgets.QWidget()
            lay = QtWidgets.QHBoxLayout(box)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(0)
            lay.addWidget(cb, 0, Qt.AlignLeft | Qt.AlignVCenter)
            return box

        self._option_boxes = [_align_wrap(cb) for cb in self._option_checkboxes]
        self._recompute_option_box_widths()

        hbox_opts_row1 = QtWidgets.QHBoxLayout()
        for box in self._option_boxes[:4]:
            hbox_opts_row1.addWidget(box)
        hbox_opts_row1.addStretch(1)

        hbox_opts_row2 = QtWidgets.QHBoxLayout()
        for box in self._option_boxes[4:]:
            hbox_opts_row2.addWidget(box)
        hbox_opts_row2.addStretch(1)

        form_layout.addLayout(hbox_opts_row1, 4, 0, 1, 4)
        form_layout.addLayout(hbox_opts_row2, 5, 0, 1, 4)

        # ============== 额外选项（左）==============
        extra_label = QtWidgets.QLabel(tr("launch_controls.extra_args"))
        extra_label.setStyleSheet(lbl_style)
        extra_edit = QtWidgets.QLineEdit()
        extra_edit.setPlaceholderText(tr("launch_controls.example_disable_smart_memory_fp16_vae"))
        extra_edit.setStyleSheet(self._get_input_style())

        if hasattr(self.app, 'extra_launch_args'):
            extra_edit.setText(self.app.extra_launch_args.get())
            extra_edit.textChanged.connect(lambda v: (self.app.extra_launch_args.set(v), self._save_config()))
        extra_edit.setToolTip(tr("launch_controls.extra_comfyui_arguments_separated_by_spaces"))

        # ============== 环境变量（右列,与端口号/注意力优化/自动打开浏览器对齐）==============
        env_label = QtWidgets.QLabel(tr("launch_controls.env_vars"))
        env_label.setStyleSheet(lbl_style)
        env_edit = QtWidgets.QLineEdit()
        env_edit.setPlaceholderText("POLARS_SKIP_CPU_CHECK=1, HF_HUB_OFFLINE=1")
        env_edit.setStyleSheet(self._get_input_style())

        if hasattr(self.app, 'user_env_vars'):
            env_edit.setText(self.app.user_env_vars.get())
            env_edit.textChanged.connect(lambda v: (self.app.user_env_vars.set(v), self._save_config()))
        env_edit.setToolTip(
            tr("launch_controls.environment_variables_for_comfyui_key_value")
        )

        # 行 3: 左 = 额外选项(col 0-1),右 = 环境变量(col 2-3)
        # 与上面端口号/注意力优化/自动打开浏览器 竖直对齐
        form_layout.addWidget(extra_label, 3, 0)
        form_layout.addWidget(extra_edit, 3, 1)
        form_layout.addWidget(env_label, 3, 2)
        form_layout.addWidget(env_edit, 3, 3)

        # DPI 相关尺寸：DPI 变化时需重算（见 _reapply_dpi_sizes / update_theme）。
        # 元素：(widget, setter_name, base_int_or_tuple)；setter_name 为原生 Qt setter（getattr 分发）。
        self._dpi_sized_widgets = [
            (self._port_edit, "setFixedWidth", 60),
            (self._gpu_combo, "setMinimumWidth", 220),
            (self._cpath_btn, "setFixedWidth", 32),
        ]

    # 与全局 QSS（qt_app._apply_theme / theme_styles.content_style_*）中
    # QRadioButton/QCheckBox 的字体保持同源；QSS 改字体时这里要一起动。
    # Reserve room for all five digits even when the UI is scaled down.
    _PORT_PADDING = "QLineEdit#LaunchPort { padding-left: 1px; padding-right: 1px; }"
    _OPT_FONT_FAMILY = "Microsoft YaHei UI"

    def _recompute_option_box_widths(self):
        """对齐两行的勾选项，每列按该列最长文字留宽。"""
        cbs = getattr(self, "_option_checkboxes", None)
        boxes = getattr(self, "_option_boxes", None)
        if not cbs or not boxes:
            return
        font = QtGui.QFont(self._OPT_FONT_FAMILY)
        font.setPointSize(self._pt(10))
        metrics = QtGui.QFontMetrics(font)
        indicator_space = max(38, self._px(38))
        row_size = len(cbs) // 2
        for column in range(row_size):
            indices = (column, column + row_size)
            widths = [max(cbs[i].sizeHint().width(),
                          metrics.horizontalAdvance(cbs[i].text()) + indicator_space)
                      for i in indices]
            for i in indices:
                boxes[i].setFixedWidth(max(widths))

    def _get_label_color(self):
        """获取标签颜色"""
        try:
            if self.theme_manager and hasattr(self.theme_manager, 'colors'):
                return self.theme_manager.colors.get('label_muted', '#9CA3AF')
        except Exception:
            pass
        return '#9CA3AF'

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
        """重算所有用 _px() 设定的 DPI 相关尺寸（DPI 变化时调用）。"""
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

    def update_theme(self, theme_styles=None):
        """更新主题"""
        # 重新设置标签样式
        lbl_style = f"color: {self._get_label_color()}; font-weight: bold;"
        
        # 找到所有 QLabel 并更新样式（标签，不含组标题）
        for label in self.findChildren(QtWidgets.QLabel):
            # 跳过 GroupBox 的标题
            if label.parent() and isinstance(label.parent(), QtWidgets.QGroupBox):
                parent_title = label.parent().title()
                if parent_title == tr("launch.controls") and label.text() in [tr("launch_controls.mode"), tr("launch_controls.port"), tr("launch_controls.vram"), tr("launch_controls.attention"), tr("launch_controls.gpu"), tr("launch_controls.browser"), tr("launch_controls.extra_args"), tr("launch_controls.env_vars")]:
                    label.setStyleSheet(lbl_style)
        
        # 更新输入框样式
        input_style = self._get_input_style()
        for widget in self.findChildren((QtWidgets.QLineEdit, QtWidgets.QComboBox, QtWidgets.QPushButton)):
            try:
                widget.setStyleSheet(input_style + self._PORT_PADDING if widget is self._port_edit else input_style)
            except Exception:
                pass

        # DPI 变化时重算尺寸 + 重建阴影（消除 QGraphicsDropShadowEffect 缓存残影）
        # + 重算 checkbox 对齐容器宽度（scale 变化 → QSS 字体变大）
        self._reapply_dpi_sizes()
        self._recompute_option_box_widths()
        self._apply_shadow()
