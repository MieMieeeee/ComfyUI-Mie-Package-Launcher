
from core.i18n import tr
from PyQt5 import QtWidgets, QtCore, QtGui
from ui_qt.theme_manager import ThemeManager
from ui_qt.widgets.frameless_draggable_dialog import FramelessDraggableDialog

class CustomConfirmDialog(FramelessDraggableDialog):
    """
    一个美观的确认弹窗，支持自定义标题、内容和多个操作按钮
    """
    def __init__(self, parent=None, title=tr("models.confirm"), content="", buttons=None, default_index=0, theme_manager=None, min_width=480, remember_checkbox_text=None, remember_checked=False, show_input=False, input_text="", input_placeholder=""):
        # 默认 modal=True, window_type=Qt.Dialog，flags / 透明背景 / 拖拽 都在基类
        super().__init__(parent=parent)
        self.theme_manager = theme_manager
        self._result = None
        self._input_widget = None  # 仅 show_input=True 时创建
        # DPI 缩放 helper（theme_manager 缺失时退化为 1.0）
        _styles = theme_manager.styles if theme_manager else None
        _px = _styles._px if _styles else (lambda b: b)
        _pt = _styles._pt if _styles else (lambda b: b)
        
        # UI Setup
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        
        self.container = QtWidgets.QFrame()
        self.container.setObjectName("ConfirmContainer")
        
        # 默认样式
        bg = "#1F2937"
        border = "#374151"
        text = "#E5E7EB"
        title_color = "#F3F4F6"
        btn_bg = "#374151"
        btn_hover = "#4B5563"
        accent = "#6366F1"
        accent_hover = "#818CF8"
        
        label_muted_color = '#9CA3AF'
        input_bg = 'rgba(0, 0, 0, 0.3)'
        if self.theme_manager:
            c = self.theme_manager.colors
            bg = c.get('content_bg', bg)
            border = c.get('group_border', border)
            text = c.get('text', text)
            title_color = c.get('label', title_color)
            btn_bg = c.get('btn_secondary_bg', btn_bg)
            btn_hover = c.get('btn_ghost_bg', btn_hover)
            accent = c.get('btn_primary_bg', accent)
            accent_hover = c.get('btn_primary_hover', accent_hover)
            label_muted_color = c.get('label_muted', label_muted_color)
            input_bg = c.get('input_bg', input_bg)
            
        # 记住选择复选框的样式模板，在上面动态插入
        REMEMBER_STYLESHEET = f'''
QCheckBox {{ color: {label_muted_color}; font: {_pt(9)}pt "Microsoft YaHei UI"; background: transparent; spacing: 6px; padding: 2px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {border}; border-radius: 4px; background-color: {input_bg}; }}
QCheckBox::indicator:hover {{ border: 1px solid {accent}; }}
QCheckBox::indicator:checked {{ background-color: {accent}; border: 1px solid {accent}; image: none; }}
QCheckBox::indicator:checked:hover {{ background-color: {accent_hover}; border: 1px solid {accent_hover}; }}
'''

        self.container.setStyleSheet(f"""
            QFrame#ConfirmContainer {{
                background-color: {bg};
                border: 1px solid {border};
                border-radius: {_px(16)}px;
            }}
            QLabel {{
                background: transparent;
            }}
            QPushButton {{
                background-color: {btn_bg};
                color: {text};
                border: none;
                border-radius: {_px(8)}px;
                padding: {_px(10)}px {_px(20)}px;
                font: bold {_pt(10)}pt "Microsoft YaHei UI";
            }}
            QPushButton:hover {{
                background-color: {btn_hover};
            }}
            QPushButton#PrimaryBtn {{
                background-color: {accent};
                color: #FFFFFF;
            }}
            QPushButton#PrimaryBtn:hover {{
                background-color: {accent_hover};
            }}
            QPushButton#DestructiveBtn {{
                background-color: #EF4444;
                color: #FFFFFF;
            }}
            QPushButton#DestructiveBtn:hover {{
                background-color: #DC2626;
            }}
        """)
        
        inner_layout = QtWidgets.QVBoxLayout(self.container)
        inner_layout.setContentsMargins(24, 24, 24, 24)
        inner_layout.setSpacing(20)
        
        # 标题
        self.lbl_title = QtWidgets.QLabel(title)
        self.lbl_title.setStyleSheet(f"font: bold {_pt(14)}pt 'Microsoft YaHei UI'; color: {title_color};")
        self.lbl_title.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        inner_layout.addWidget(self.lbl_title)

        # 内容
        self.lbl_content = QtWidgets.QLabel(content)
        self.lbl_content.setStyleSheet(f"font: {_pt(10)}pt 'Microsoft YaHei UI'; color: {text}; line-height: 1.5;")
        self.lbl_content.setWordWrap(True)
        self.lbl_content.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop)
        inner_layout.addWidget(self.lbl_content)

        # 可选的输入框（show_input=True 时显示，如让用户输入 git URL / CNR id）
        if show_input:
            try:
                from ui_qt.widgets.inputs import StyledLineEdit
                # StyledLineEdit 需要 ThemeStyles 对象（不是 theme_manager）
                styles = getattr(theme_manager, "styles", None)
                self._input_widget = StyledLineEdit(input_text, styles, self)
                if input_placeholder:
                    self._input_widget.setPlaceholderText(input_placeholder)
                inner_layout.addWidget(self._input_widget)
            except Exception:
                # 测试 stub 的 theme_manager.styles 是 MagicMock，StyledLineEdit 会崩；
                # 退化成原生 QLineEdit 保证输入能力不丢
                self._input_widget = QtWidgets.QLineEdit(input_text, self)
                if input_placeholder:
                    self._input_widget.setPlaceholderText(input_placeholder)
                self._input_widget.setStyleSheet(
                    f"QLineEdit {{ background-color: {input_bg}; color: {text};"
                    f" border: 1px solid {border}; border-radius: 6px; padding: 6px 10px;"
                    f" font: {_pt(10)}pt 'Microsoft YaHei UI'; }}")
                inner_layout.addWidget(self._input_widget)

        # 可选的「记住我的选择」复选框
        self._remember_checkbox = None
        if remember_checkbox_text:
            self._remember_checkbox = QtWidgets.QCheckBox(remember_checkbox_text)
            self._remember_checkbox.setChecked(bool(remember_checked))
            self._remember_checkbox.setCursor(QtCore.Qt.PointingHandCursor)
            self._remember_checkbox.setStyleSheet(REMEMBER_STYLESHEET)
            inner_layout.addWidget(self._remember_checkbox)
        
        inner_layout.addSpacing(10)
        
        # 按钮区域
        btn_layout = QtWidgets.QHBoxLayout()
        btn_layout.setSpacing(12)
        btn_layout.addStretch(1)
        
        if not buttons:
            buttons = [{"text": tr("common.ok"), "role": "accept"}]
            
        self.button_widgets = []
        for i, btn_cfg in enumerate(buttons):
            text = btn_cfg.get("text", tr("custom_confirm_dialog.button"))
            role = btn_cfg.get("role", "normal") # normal, primary, destructive
            
            btn = QtWidgets.QPushButton(text)
            btn.setCursor(QtCore.Qt.PointingHandCursor)
            
            if role == "primary":
                btn.setObjectName("PrimaryBtn")
            elif role == "destructive":
                btn.setObjectName("DestructiveBtn")
            
            # 使用闭包捕获索引
            btn.clicked.connect(lambda _, idx=i: self._on_btn_clicked(idx))
            
            btn_layout.addWidget(btn)
            self.button_widgets.append(btn)
            
            if i == default_index:
                btn.setFocus()
                
        inner_layout.addLayout(btn_layout)
        
        layout.addWidget(self.container)
        
        # 根据内容自适应大小，使用调用方指定的最小宽度（按 DPI 缩放）
        self.setMinimumWidth(_px(int(min_width)))
        
    def _on_btn_clicked(self, index):
        self._result = index
        self.accept()
        
    def get_result(self):
        return self._result

    def get_input_value(self) -> str:
        """返回输入框文本（show_input=False 时返回空串）。"""
        if self._input_widget is None:
            return ""
        try:
            return self._input_widget.text().strip()
        except Exception:
            return ""

    def is_remember_checked(self) -> bool:
        """返回「记住我的选择」复选框是否被勾选。

        如果构造时未传入 remember_checkbox_text，一律返回 False。
        """
        if self._remember_checkbox is None:
            return False
        try:
            return bool(self._remember_checkbox.isChecked())
        except Exception:
            return False
