"""
主题样式管理模块
集中管理所有 UI 样式，支持深色/浅色主题切换
"""

from pathlib import Path
from typing import Optional, Dict

CHECK_MARK_SVG = (Path(__file__).resolve().parent.parent / 'assets' / 'checkbox-check.svg').as_posix()

# DPI 缩放的 clamp 边界走单一真理源（core.ui_scaling），避免 [0.75,1.25]
# 在多处硬编码后改一处漏一处。
from core.ui_scaling import MIN_SCALE, MAX_SCALE


class ThemeColors:
    """主题颜色配置"""

    def __init__(self, dark: bool = True):
        self.dark = dark
        self._init_colors()

    def _init_colors(self):
        """初始化颜色配置"""
        d = self.dark
        self.colors = {
            # 根背景
            "root_bg": "#111827" if d else "#F8FAFC",

            # 侧边栏
            "sidebar_grad_top": "#1F2937" if d else "#F1F5F9",
            "sidebar_grad_bottom": "#111827" if d else "#E2E8F0",
            "sidebar_border": "rgba(255, 255, 255, 0.05)" if d else "#E5E7EB",
            "sidebar_text": "#FFFFFF" if d else "#1F2937",
            "sidebar_text_muted": "#9CA3AF" if d else "#4B5563",

            # 内容区
            "content_bg": "#1F2937" if d else "#FFFFFF",
            "content_border": "rgba(255, 255, 255, 0.1)" if d else "#E5E7EB",

            # 标签/文字
            "label": "#E5E7EB" if d else "#0F172A",
            "label_muted": "#9CA3AF" if d else "#4B5563",
            "label_dim": "#6B7280" if d else "#475569",
            "text": "#FFFFFF" if d else "#0F172A",  # 值显示文本，深色模式下白色，浅色模式下深色

            # 分组框
            "group_bg": "rgba(0, 0, 0, 0.2)" if d else "#F1F5F9",
            "group_border": "#374151" if d else "#94A3B8",
            "group_title": "#E5E7EB" if d else "#0F172A",

            # 输入框/下拉框
            "input_bg": "rgba(0, 0, 0, 0.3)" if d else "#FFFFFF",
            "input_border": "#4B5563" if d else "#94A3B8",
            "input_text": "#E5E7EB" if d else "#0F172A",
            "input_readonly_bg": "#1F2937" if d else "#F1F5F9",
            "input_readonly_text": "#9CA3AF" if d else "#475569",

            # 按钮
            "btn_primary_bg": "#7F56D9",
            "btn_primary_hover": "#9E77ED",
            "btn_primary_pressed": "#53389E",
            "btn_secondary_bg": "rgba(255, 255, 255, 0.05)" if d else "#F3F4F6",
            "btn_secondary_border": "#4B5563" if d else "#94A3B8",
            "btn_secondary_text": "#E5E7EB" if d else "#1F2937",
            "btn_ghost_bg": "rgba(255, 255, 255, 0.05)" if d else "#E5E7EB",
            "btn_ghost_border": "rgba(255, 255, 255, 0.1)" if d else "rgba(0, 0, 0, 0.1)",
            "btn_ghost_text": "#E5E7EB" if d else "#1F2937",

            # 表格
            "table_bg": "#1F2937" if d else "#FFFFFF",
            "table_alt_bg": "#27303f" if d else "#F1F5F9",
            "table_text": "#E5E7EB" if d else "#0F172A",
            "table_border": "#374151" if d else "#E5E7EB",
            "table_header_bg": "rgba(0,0,0,0.3)" if d else "#E2E8F0",
            "table_header_text": "#E5E7EB" if d else "#0F172A",
            "table_header_border": "#6B7280" if d else "#94A3B8",
            "table_selected_bg": "#4B3A6E" if d else "#E8DDF9",
            "table_selected_text": "#FFFFFF" if d else "#25163B",
            "selection_edge": "#B69AEF" if d else "#7853B6",
            "risk_high_text": "#FECACA" if d else "#991B1B",
            "risk_high_bg": "#512935" if d else "#FEE2E2",
            "risk_medium_text": "#FDE68A" if d else "#854D0E",
            "risk_medium_bg": "#473820" if d else "#FEF3C7",
            "risk_low_text": "#A7F3D0" if d else "#166534",
            "risk_low_bg": "#254139" if d else "#DCFCE7",

            # 卡片
            "card_bg": "#1F2937" if d else "#FFFFFF",
            "card_border": "#374151" if d else "#64748B",
            "card_shadow": "rgba(0, 0, 0, 30)" if d else "rgba(0, 0, 0, 10)",

            # 链接
            "link_bg": "rgba(255, 255, 255, 0.05)" if d else "rgba(0, 0, 0, 0.05)",
            "link_border": "rgba(255, 255, 255, 0.1)" if d else "rgba(0, 0, 0, 0.3)",
            "link_text": "#A5B4FC" if d else "#0284C7",
            "link_hover_bg": "rgba(255, 255, 255, 0.1)" if d else "rgba(0, 0, 0, 0.1)",
            "link_hover_border": "#6366F1",

            # 强调色
            "accent": "#6366F1",
            "accent_hover": "#5258CF",
            "accent_active": "#3F46B8",

            # 滚动条
            "scroll_bg": "transparent",
            "scroll_handle": "#526078" if d else "#8995AA",
            "scroll_handle_hover": "#71809A" if d else "#637189",

            # 分隔线
            "divider": "#374151" if d else "#E5E7EB",

            # 验证/徽章
            "badge_bg": "rgba(255,255,255,0.1)" if d else "rgba(0,0,0,0.05)",
            "badge_text": "#A5B4FC" if d else "#0284C7",

            # 主题切换按钮
            "theme_btn_bg": "transparent",
            "theme_btn_border": "rgba(255, 255, 255, 0.15)" if d else "rgba(0, 0, 0, 0.1)",
            "theme_btn_text": "#9CA3AF" if d else "#4B5563",

            # 错误/警告
            "error": "#EF4444" if d else "#DC2626",
            "warning": "#F59E0B" if d else "#D97706",
        }

    def get(self, key: str, default: str = "") -> str:
        """获取颜色"""
        return self.colors.get(key, default)

    def set_theme(self, dark: bool):
        """切换主题"""
        self.dark = dark
        self._init_colors()


class ThemeStyles:
    """样式模板"""

    def __init__(self, colors: ThemeColors, scale: float = 1.0):
        self.c = colors
        try:
            v = float(scale)
        except Exception:
            v = 1.0
        # clamp 边界走 core.ui_scaling 的单一真理源，避免 [0.75,1.25] 在
        # 多处硬编码后改一处漏一处（review 标的同步隐患）。
        if v < MIN_SCALE:
            v = MIN_SCALE
        if v > MAX_SCALE:
            v = MAX_SCALE
        self._scale = v

    def _pt(self, base: int) -> int:
        try:
            val = int(round(base * self._scale))
        except Exception:
            val = base
        if val < 6:
            val = 6
        return val

    def _px(self, base: int) -> int:
        try:
            val = int(round(base * self._scale))
        except Exception:
            val = base
        if val < 1:
            val = 1
        return val

    # ==================== 根布局 ====================
    def root_style(self) -> str:
        return f"QWidget {{ background: {self.c.get('root_bg')}; }}"

    # ==================== 侧边栏 ====================
    def sidebar_style(self) -> str:
        return f"""
        QWidget#SideBar {{
            background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {self.c.get('sidebar_grad_top')}, stop:1 {self.c.get('sidebar_grad_bottom')});
            border: 1px solid {self.c.get('sidebar_border')};
            border-radius: {self._px(20)}px;
        }}
        """

    # ==================== 内容区 ====================
    def content_style_dark(self) -> str:
        return f"""
        QWidget#MainContent {{
            background-color: {self.c.get('content_bg')};
            border-radius: {self._px(20)}px;
        }}
        QLabel {{
            color: {self.c.get('label')};
            background: transparent;
            font: {self._pt(10)}pt "Microsoft YaHei UI";
        }}
        QGroupBox {{
            background-color: {self.c.get('group_bg')};
            border: 1px solid {self.c.get('group_border')};
            border-radius: {self._px(10)}px;
            margin-top: {self._px(10)}px;
            padding: {self._px(10)}px;
            font: bold {self._pt(10)}pt "Microsoft YaHei UI";
        }}
        QGroupBox::title {{
            subcontrol-origin: margin;
            subcontrol-position: top left;
            padding: 0 {self._px(4)}px;
            color: {self.c.get('group_title')};
            background: transparent;
            font: bold {self._pt(10)}pt "Microsoft YaHei UI";
        }}
        QPushButton {{
            background: {self.c.get('btn_secondary_bg')};
            color: {self.c.get('btn_secondary_text')};
            border: 1px solid {self.c.get('btn_secondary_border')};
            border-radius: {self._px(8)}px;
            padding: {self._px(5)}px {self._px(10)}px;
            font: {self._pt(10)}pt "Microsoft YaHei UI";
        }}
        QPushButton:hover {{
            background: {self.c.get('btn_ghost_bg')};
            color: {self.c.get('btn_ghost_text')};
        }}
        QLineEdit {{
            background-color: {self.c.get('input_bg')};
            color: {self.c.get('input_text')};
            border: 1px solid {self.c.get('input_border')};
            border-radius: {self._px(6)}px;
            padding: {self._px(5)}px {self._px(10)}px;
            font: {self._pt(10)}pt "Microsoft YaHei UI";
            selection-background-color: {self.c.get('accent')};
        }}
        QLineEdit:hover, QComboBox:hover {{
            background-color: {self.c.get('group_bg')};
            border: 1px solid {self.c.get('label_dim')};
        }}
        QLineEdit:focus, QComboBox:focus {{
            background-color: {self.c.get('input_bg')};
            border: 2px solid {self.c.get('accent')};
            padding: {self._px(4)}px {self._px(9)}px;
        }}
        QComboBox {{
            background-color: {self.c.get('input_bg')};
            color: {self.c.get('input_text')};
            border: 1px solid {self.c.get('input_border')};
            border-radius: {self._px(6)}px;
            padding: {self._px(5)}px {self._px(10)}px;
            font: {self._pt(10)}pt "Microsoft YaHei UI";
        }}
        QComboBox QAbstractItemView {{
            background-color: {self.c.get('input_bg')};
            selection-background-color: {self.c.get('accent')};
            selection-color: #FFFFFF;
            font: {self._pt(10)}pt "Microsoft YaHei UI";
            border: 1px solid {self.c.get('input_border')};
            outline: none;
        }}
        QRadioButton, QCheckBox {{
            color: {self.c.get('label')};
            font: {self._pt(10)}pt "Microsoft YaHei UI";
            spacing: {self._px(6)}px;
        }}
        QCheckBox::indicator, QRadioButton::indicator {{
            width: {self._px(18)}px;
            height: {self._px(18)}px;
            border: 2px solid {self.c.get('input_border')};
            border-radius: {self._px(4)}px;
            background: transparent;
        }}
        QRadioButton::indicator {{ border-radius: {self._px(9)}px; }}
        QCheckBox::indicator, QRadioButton::indicator {{
            width: {self._px(20)}px;
            height: {self._px(20)}px;
        }}
        QCheckBox::indicator:checked, QRadioButton::indicator:checked {{
            background-color: {self.c.get('accent')};
            border-color: {self.c.get('accent')};
        }}
        QCheckBox::indicator:checked {{
            image: url("{CHECK_MARK_SVG}");
        }}
        """

    def content_style_light(self) -> str:
        return f"""
        QWidget#MainContent {{
            background-color: {self.c.get('content_bg')};
            border-radius: {self._px(20)}px;
        }}
        QLabel {{
            color: {self.c.get('label')};
            background: transparent;
            font: {self._pt(10)}pt "Microsoft YaHei UI";
        }}
        QGroupBox {{
            background-color: {self.c.get('group_bg')};
            border: 1px solid {self.c.get('group_border')};
            border-radius: {self._px(10)}px;
            margin-top: {self._px(10)}px;
            padding: {self._px(10)}px;
            font: bold {self._pt(10)}pt "Microsoft YaHei UI";
        }}
        QGroupBox::title {{
            subcontrol-origin: margin;
            subcontrol-position: top left;
            padding: 0 {self._px(4)}px;
            color: {self.c.get('group_title')};
            background: transparent;
            font: bold {self._pt(10)}pt "Microsoft YaHei UI";
        }}
        QPushButton {{
            background: {self.c.get('btn_secondary_bg')};
            color: {self.c.get('btn_secondary_text')};
            border: 1px solid {self.c.get('btn_secondary_border')};
            border-radius: {self._px(8)}px;
            padding: {self._px(5)}px {self._px(10)}px;
            font: {self._pt(10)}pt "Microsoft YaHei UI";
        }}
        QPushButton:hover {{
            background: {self.c.get('btn_ghost_bg')};
            color: {self.c.get('btn_ghost_text')};
        }}
        QLineEdit {{
            background-color: {self.c.get('input_bg')};
            color: {self.c.get('input_text')};
            border: 1px solid {self.c.get('input_border')};
            border-radius: {self._px(6)}px;
            padding: {self._px(5)}px {self._px(10)}px;
            font: {self._pt(10)}pt "Microsoft YaHei UI";
        }}
        QLineEdit:hover, QComboBox:hover {{
            background-color: {self.c.get('group_bg')};
            border: 1px solid {self.c.get('label_dim')};
        }}
        QLineEdit:focus, QComboBox:focus {{
            background-color: {self.c.get('input_bg')};
            border: 2px solid {self.c.get('accent')};
            padding: {self._px(4)}px {self._px(9)}px;
        }}
        QComboBox {{
            background-color: {self.c.get('input_bg')};
            color: {self.c.get('input_text')};
            border: 1px solid {self.c.get('input_border')};
            border-radius: {self._px(6)}px;
            padding: {self._px(5)}px {self._px(10)}px;
            font: {self._pt(10)}pt "Microsoft YaHei UI";
        }}
        QComboBox QAbstractItemView {{
            background-color: {self.c.get('input_bg')};
            selection-background-color: {self.c.get('accent')};
            selection-color: #FFFFFF;
            font: {self._pt(10)}pt "Microsoft YaHei UI";
            border: 1px solid {self.c.get('input_border')};
            outline: none;
        }}
        QRadioButton, QCheckBox {{
            color: {self.c.get('label')};
            font: {self._pt(10)}pt "Microsoft YaHei UI";
            spacing: {self._px(6)}px;
        }}
        QCheckBox::indicator, QRadioButton::indicator {{
            width: {self._px(18)}px;
            height: {self._px(18)}px;
            border: 2px solid {self.c.get('input_border')};
            border-radius: {self._px(4)}px;
            background: transparent;
        }}
        QRadioButton::indicator {{ border-radius: {self._px(9)}px; }}
        QCheckBox::indicator, QRadioButton::indicator {{
            width: {self._px(20)}px;
            height: {self._px(20)}px;
        }}
        QCheckBox::indicator:checked, QRadioButton::indicator:checked {{
            background-color: {self.c.get('accent')};
            border-color: {self.c.get('accent')};
        }}
        QCheckBox::indicator:checked {{
            image: url("{CHECK_MARK_SVG}");
        }}
        """

    # ==================== 导航按钮 ====================
    def nav_button_style(self) -> str:
        text_muted = "#999999" if self.c.dark else "#1F2937"
        hover_bg = "rgba(255, 255, 255, 0.1)" if self.c.dark else "rgba(56, 189, 248, 0.12)"
        hover_text = "#FFFFFF" if self.c.dark else "#0F172A"
        checked_bg = "#FFFFFF" if self.c.dark else "#38BDF8"
        checked_text = "#333333" if self.c.dark else "#0F172A"
        checked_border = "#E5E7EB" if self.c.dark else "#0EA5E9"
        return f"""
        QPushButton {{
            color: {text_muted};
            background-color: transparent;
            border: 1px solid transparent;
            border-radius: {self._px(12)}px;
            padding: 0px {self._px(15)}px;
            text-align: left;
            font: {self._pt(11)}pt "Microsoft YaHei UI";
            margin: 0px 0px;
        }}
        QPushButton:hover {{
            background-color: {hover_bg};
            color: {hover_text};
        }}
        QPushButton:checked {{
            background-color: {checked_bg};
            color: {checked_text};
            border: 1px solid {checked_border};
            font-weight: bold;
        }}
        """

    # ==================== 折叠/展开按钮 ====================
    def collapse_button_style(self) -> str:
        return f"""
        QPushButton#CollapseButton {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {self.c.get('btn_primary_bg')}, stop:1 {self.c.get('btn_primary_hover')});
            color: #FFFFFF;
            border: none;
            border-radius: {self._px(6)}px;
            font: {self._pt(9)}pt "Microsoft YaHei UI";
            padding: {self._px(2)}px {self._px(4)}px;
        }}
        QPushButton#CollapseButton:hover {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #6941C6, stop:1 #7F56D9);
        }}
        QPushButton#CollapseButton:pressed {{
            background: {self.c.get('btn_primary_pressed')};
        }}
        """

    def expand_button_style(self) -> str:
        return f"""
        QPushButton#ExpandButton {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {self.c.get('btn_primary_bg')}, stop:1 {self.c.get('btn_primary_hover')});
            color: #FFFFFF;
            border: none;
            border-radius: {self._px(6)}px;
            font: {self._pt(9)}pt "Microsoft YaHei UI";
            padding: {self._px(2)}px {self._px(4)}px;
        }}
        QPushButton#ExpandButton:hover {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #6941C6, stop:1 #7F56D9);
        }}
        QPushButton#ExpandButton:pressed {{
            background: {self.c.get('btn_primary_pressed')};
        }}
        """

    # ==================== 主题按钮 ====================
    def theme_button_style(self) -> str:
        text = self.c.get("sidebar_text")
        text_muted = self.c.get("sidebar_text_muted")
        border_color = "rgba(255, 255, 255, 0.15)" if self.c.dark else "rgba(15, 23, 42, 0.15)"
        hover_border = "rgba(255, 255, 255, 0.3)" if self.c.dark else "rgba(15, 23, 42, 0.3)"
        checked_bg = "rgba(129, 140, 248, 0.35)" if self.c.dark else "rgba(56, 189, 248, 0.25)"
        checked_border = "rgba(129, 140, 248, 0.6)" if self.c.dark else "rgba(56, 189, 248, 0.5)"
        return f"""
        QPushButton#ThemeBtn {{
            background: transparent;
            color: {text_muted};
            border: 1px solid {border_color};
            border-radius: {self._px(8)}px;
            padding: {self._px(6)}px {self._px(8)}px;
            font: {self._pt(9)}pt "Microsoft YaHei UI";
        }}
        QPushButton#ThemeBtn:hover {{
            border: 1px solid {hover_border};
            color: {text};
        }}
        QPushButton#ThemeBtn:checked {{
            background: {checked_bg};
            border: 1px solid {checked_border};
            color: {text};
            font-weight: bold;
        }}
        """

    # ==================== 表格样式 ====================
    def table_style(self) -> str:
        # 根据主题选择不同的 hover 颜色
        hover_bg = "rgba(255, 255, 255, 0.08)" if self.c.dark else "rgba(0, 0, 0, 0.05)"
        return f"""
        QTableWidget {{
            border: none;
            background-color: {self.c.get('table_bg')};
            alternate-background-color: {self.c.get('table_alt_bg')};
            color: {self.c.get('table_text')};
            gridline-color: {self.c.get('table_border')};
        }}
        QHeaderView::section {{
            background-color: {self.c.get('table_header_bg')};
            color: {self.c.get('table_header_text')};
            border: none;
            padding: {self._px(8)}px;
            font-weight: bold;
            border-bottom: 2px solid {self.c.get('table_header_border')};
        }}
        QTableWidget::item {{
            padding: {self._px(6)}px;
            border: none;
        }}
        QTableWidget::item:selected {{
            background-color: {self.c.get('table_selected_bg')};
            color: {self.c.get('table_selected_text')};
        }}
        QTableWidget::item:hover {{
            background-color: {hover_bg};
        }}
        QTableWidget::item:selected:hover {{
            background-color: {self.c.get('table_selected_bg')};
            color: {self.c.get('table_selected_text')};
        }}
        {self.scrollbar_style()}
        """

    def list_selection_style(self) -> str:
        return f"""
        QListWidget::item {{
            border: 1px solid transparent;
            padding: {self._px(5)}px {self._px(4)}px;
        }}
        QListWidget::item:hover:!selected {{ background: {self.c.get('link_hover_bg')}; }}
        QListWidget::item:selected {{
            background: {self.c.get('table_selected_bg')};
            color: {self.c.get('table_selected_text')};
            border-left: {self._px(3)}px solid {self.c.get('selection_edge')};
            border-radius: {self._px(4)}px;
        }}
        """

    # ==================== 卡片样式 ====================
    def card_style(self) -> str:
        return f"""
        #ProfileCard, #HeroCard, #LauncherHeroCard, #InfoCard {{
            background-color: {self.c.get('card_bg')};
            border: 2px solid {self.c.get('card_border')};
            border-radius: {self._px(16)}px;
        }}
        """

    # ==================== 链接按钮样式 ====================
    def link_button_style(self) -> str:
        return f"""
        QPushButton#LinkButton {{
            background-color: {self.c.get('link_bg')};
            border: 1px solid {self.c.get('link_border')};
            border-radius: {self._px(10)}px;
            padding: {self._px(8)}px {self._px(16)}px;
            text-align: left;
            color: {self.c.get('link_text')};
            font: {self._pt(11)}pt "Microsoft YaHei UI";
            qproperty-flat: false;
            min-width: {self._px(160)}px;
        }}
        QPushButton#LinkButton:hover {{
            background-color: {self.c.get('link_hover_bg')};
            color: {self.c.get('link_hover_border')};
            border: 1px solid {self.c.get('link_hover_border')};
        }}
        """

    # ==================== 次级按钮样式 ====================
    def secondary_button_style(self, *, horizontal_padding=15) -> str:
        return f"""
        QPushButton {{
            background-color: {self.c.get('btn_secondary_bg')};
            color: {self.c.get('btn_secondary_text')};
            border: 1px solid {self.c.get('btn_secondary_border')};
            border-radius: {self._px(6)}px;
            padding: {self._px(5)}px {self._px(horizontal_padding)}px;
            font: {self._pt(10)}pt "Microsoft YaHei UI";
        }}
        QPushButton:hover {{
            background-color: {self.c.get('btn_ghost_bg')};
        }}
        QPushButton:disabled {{
            background-color: transparent;
            color: {self.c.get('label_dim')};
            border-color: {self.c.get('content_border')};
        }}
        """

    # ==================== 按钮样式 ====================
    def primary_button_style(self) -> str:
        return f"""
        QPushButton {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {self.c.get('btn_primary_bg')}, stop:1 {self.c.get('btn_primary_hover')});
            color: #FFFFFF;
            border: none;
            border-radius: {self._px(6)}px;
            font: bold {self._pt(10)}pt "Microsoft YaHei UI";
            padding: {self._px(5)}px {self._px(15)}px;
        }}
        QPushButton:hover {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #6941C6, stop:1 #7F56D9);
        }}
        QPushButton:pressed {{
            background: {self.c.get('btn_primary_pressed')};
        }}
        QPushButton:disabled {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(127, 86, 217, 90), stop:1 rgba(158, 119, 237, 90));
            color: rgba(255, 255, 255, 160);
            border: 1px solid rgba(255, 255, 255, 30);
        }}
        """

    # ==================== 危险/破坏性按钮样式（卸载、退出等高风险操作）====================
    # 颜色沿用 CustomConfirmDialog 的 #DestructiveBtn（#EF4444/#DC2626），保证全应用红色一致。
    def destructive_button_style(self) -> str:
        return f"""
        QPushButton {{
            background-color: #EF4444;
            color: #FFFFFF;
            border: none;
            border-radius: {self._px(6)}px;
            padding: {self._px(5)}px {self._px(15)}px;
            font: {self._pt(10)}pt "Microsoft YaHei UI";
        }}
        QPushButton:hover {{
            background-color: #DC2626;
        }}
        """

    # ==================== 破坏性按钮的「描边」变体（ActionBar 里的禁用/卸载选中用）====================
    # 与实色 destructive 区分：ActionBar 是次级操作条，描边红比实色红更克制，
    # 避免和一级红色按钮（退出弹窗）抢视觉。hover 时才填实色提示风险。
    def destructive_outline_button_style(self) -> str:
        ink = "#FCA5A5" if self.c.dark else "#B91C1C"
        return f"""
        QPushButton {{
            background-color: transparent;
            color: {ink};
            border: 1px solid {ink};
            border-radius: {self._px(15)}px;
            padding: {self._px(5)}px {self._px(15)}px;
            font: {self._pt(10)}pt "Microsoft YaHei UI";
        }}
        QPushButton:hover {{
            background-color: rgba(239, 68, 68, 0.15);
            color: {ink};
        }}
        QPushButton:disabled {{
            color: {self.c.get("label_muted")};
            border-color: {self.c.get("content_border")};
        }}
        """

    # ==================== 输入框样式 ====================
    def input_style(self) -> str:
        # 计算一个不透明的 hover 边框色（把 input_border 提亮 15%，保持可见性）
        ib = self.c.get("input_border", "#4B5563")
        try:
            # 解析 hex color
            hex_v = ib.lstrip("#")
            if len(hex_v) == 6:
                r = max(0, min(255, int(hex_v[0:2], 16) + 38))
                g = max(0, min(255, int(hex_v[2:4], 16) + 38))
                b = max(0, min(255, int(hex_v[4:6], 16) + 38))
                border_hover = f"#{r:02X}{g:02X}{b:02X}"
            else:
                border_hover = ib
        except Exception:
            border_hover = ib

        return f"""
        QComboBox, QLineEdit, QPushButton, QSpinBox, QDoubleSpinBox {{
            min-height: {self._px(28)}px;
            border: 1px solid {self.c.get('input_border')};
            border-radius: {self._px(6)}px;
            padding: {self._px(2)}px {self._px(8)}px;
            color: {self.c.get('input_text')};
            background-color: {self.c.get('input_bg')};
            selection-background-color: {self.c.get('accent')};
            selection-color: #FFFFFF;
        }}
        QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
            border: 1px solid {border_hover};
            background-color: {self.c.get('input_bg')};
            color: {self.c.get('input_text')};
        }}
        QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
            border: 1px solid {self.c.get('accent')};
            background-color: {self.c.get('input_bg')};
            color: {self.c.get('input_text')};
        }}
        QComboBox::drop-down {{
            border: none;
            background-color: {self.c.get('input_bg')};
            width: {self._px(20)}px;
        }}
        QComboBox::down-arrow {{
            image: none;
            border-left: 4px solid transparent;
            border-right: 4px solid transparent;
            border-top: 5px solid {self.c.get('label_muted')};
            width: 0;
            height: 0;
            margin-right: {self._px(8)}px;
        }}
        QComboBox QAbstractItemView {{
            background-color: {self.c.get('input_bg')};
            color: {self.c.get('input_text')};
            border: 1px solid {self.c.get('input_border')};
            selection-background-color: {self.c.get('accent')};
            selection-color: #FFFFFF;
            outline: none;
            padding: {self._px(4)}px {self._px(2)}px;
        }}
        /* Spinbox 上/下按钮（深主题 Fusion 原生画黑，必须显式设色） */
        QSpinBox::up-button, QDoubleSpinBox::up-button {{
            subcontrol-origin: border;
            subcontrol-position: top right;
            width: {self._px(16)}px;
            height: {self._px(13)}px;
            border: none;
            border-left: 1px solid {self.c.get('input_border')};
            border-bottom: 1px solid {self.c.get('input_border')};
            border-top-right-radius: {self._px(6)}px;
            background-color: {self.c.get('input_bg')};
        }}
        QSpinBox::down-button, QDoubleSpinBox::down-button {{
            subcontrol-origin: border;
            subcontrol-position: bottom right;
            width: {self._px(16)}px;
            height: {self._px(13)}px;
            border: none;
            border-left: 1px solid {self.c.get('input_border')};
            border-top: 1px solid {self.c.get('input_border')};
            border-bottom-right-radius: {self._px(6)}px;
            background-color: {self.c.get('input_bg')};
        }}
        QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
            image: none;
            border-left: 4px solid transparent;
            border-right: 4px solid transparent;
            border-bottom: 5px solid {self.c.get('label_muted')};
            width: 0;
            height: 0;
        }}
        QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
            image: none;
            border-left: 4px solid transparent;
            border-right: 4px solid transparent;
            border-top: 5px solid {self.c.get('label_muted')};
            width: 0;
            height: 0;
        }}
        QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled, QLineEdit:disabled {{
            color: {self.c.get('label_dim')};
            background-color: {self.c.get('input_readonly_bg')};
            border-color: {self.c.get('input_border')};
        }}
        QLineEdit:read-only {{
            background-color: {self.c.get('input_readonly_bg')};
            color: {self.c.get('input_readonly_text')};
        }}
        QLabel {{
            font-weight: bold;
            color: {self.c.get('label_muted')};
        }}
        """

    # ==================== 滚动区域样式 ====================
    def scroll_area_style(self) -> str:
        return """
        QScrollArea {
            background-color: transparent;
            border: none;
        }
        QScrollArea > QWidget > QWidget {
            background-color: transparent;
        }
        """ + self.scrollbar_style()

    def scrollbar_style(self) -> str:
        return f"""
        QScrollBar:vertical {{
            border: none;
            background: transparent;
            width: {self._px(8)}px;
            margin: 0;
        }}
        QScrollBar:horizontal {{
            border: none;
            background: transparent;
            height: {self._px(8)}px;
            margin: 0;
        }}
        QScrollBar::handle {{
            background: {self.c.get('scroll_handle')};
            border-radius: {self._px(4)}px;
        }}
        QScrollBar::handle:vertical {{ min-height: {self._px(20)}px; }}
        QScrollBar::handle:horizontal {{ min-width: {self._px(20)}px; }}
        QScrollBar::handle:hover {{
            background: {self.c.get('scroll_handle_hover')};
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
            height: 0px;
            background: none;
        }}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
            width: 0px;
            background: none;
        }}
        QScrollBar::add-page, QScrollBar::sub-page {{
            background: transparent;
        }}
        """

    # ==================== 分隔线样式 ====================
    def divider_style(self) -> str:
        return f"background-color: {self.c.get('divider')}; border: none; min-height: 1px; max-height: 1px; margin: 4px 0;"
