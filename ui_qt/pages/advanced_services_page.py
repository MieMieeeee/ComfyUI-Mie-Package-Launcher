"""进阶服务页: WebUI 工作台 + openjutsu 的合并容器 (一个侧边栏入口, 内部 QTabWidget).

2026-10-31 真机验证后用户拍板: openjutsu 不单独占侧边栏, 与 WebUI 工作台合并为
「进阶服务」. tab 样式复刻 background_task_panel 的 QTabBar QSS (主题 token 化).

WebUI 工作台、OpenJutsu 和 H3 短剧工作台的标签常驻，各自显示当前环境的安装状态。
本容器管理标签布局、主题更新和环境切换时的子页面刷新。

tab 条为「未来很多 tab」设计 (2026-11-10): 字体走 tabBar.setFont (QSS `font:`
简写只管渲染不进 sizeHint, 会让 tab 比文字窄 → 尾字硬切, 见 _apply_tab_style);
放不下时压缩 + ElideRight 省略号 + ◀▶ 滚动箭头.
"""
from __future__ import annotations

from PyQt5 import QtCore, QtGui, QtWidgets

from .base_page import BasePage


class AdvancedServicesPage(BasePage):
    """进阶服务: WebUI 工作台 + openjutsu 合并页."""

    def __init__(self, app, theme_manager, webui_page, openjutsu_page,
                 h3_page=None, parent=None):
        super().__init__(theme_manager, parent)
        self.app = app
        self.theme_manager = theme_manager
        self._webui_page = webui_page
        self._openjutsu_page = openjutsu_page
        self._h3_page = h3_page
        _styles = theme_manager.styles if theme_manager else None
        self._px = _styles._px if _styles else (lambda b: b)
        self._pt = _styles._pt if _styles else (lambda b: b)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        self._tabs = QtWidgets.QTabWidget()
        self._tabs.setObjectName("advancedServiceTabs")
        self._apply_tab_style()
        # 子页原本各自躺在 qt_app 的 wrap_in_scroll 里 (webui 页内容高于一屏,
        # 靠外层滚动) —— 塞进 tab 后外层滚动没了会截断内容 (2026-10-31 真机
        # 「tab 内容显示不全」). 因此每个 tab 自带滚动区, 容器本身不再外包 scroll.
        self._webui_scroll = self._wrap_in_scroll(webui_page)
        self._openjutsu_scroll = self._wrap_in_scroll(openjutsu_page)
        self._tabs.addTab(self._webui_scroll, "🧪 WebUI 工作台")
        self._tabs.addTab(self._openjutsu_scroll, "🎬 openjutsu")
        # H3 短剧工作台 (ComfyUI-Mie-H3-Engine 的 Flask 工作台, 8200).
        # 标题带 (Beta): 工作台还在持续打磨, 明确标出来避免用户当稳定功能用
        # (2026-11-19 用户拍板: h3 标 beta 先合进 main, 工作台继续迭代).
        self._h3_scroll = None
        if h3_page is not None:
            self._h3_scroll = self._wrap_in_scroll(h3_page)
            self._tabs.addTab(self._h3_scroll, "🎭 H3 短剧工作台 (Beta)")
        # 多 tab 设计 (2026-11-10, 用户报告「WebUI 工作台」尾字被切):
        #   - tab 宽度 hint 必须来自 API 字体 (见 _apply_tab_style 内注释);
        #   - tab 多到放不下时: 压缩 + ElideRight 省略号 + 出现 ◀▶ 滚动箭头
        #     (QTabBar 默认 usesScrollButtons), 永不硬裁;
        #   - 不设 min-width: 它把 tab 的最小宽度钉死在 96px, 等于授权 QTabBar
        #     把 tab 压到 96px 再配 ElideNone 硬切文字 (原 bug 的另一半).
        self._tabs.tabBar().setExpanding(False)
        self._tabs.setElideMode(QtCore.Qt.TextElideMode.ElideRight)
        self._tabs.setMinimumSize(QtCore.QSize(self._px(260), 0))
        self._tabs.setCurrentIndex(0)
        layout.addWidget(self._tabs, 1)


    def _wrap_in_scroll(self, widget: QtWidgets.QWidget) -> QtWidgets.QWidget:
        """透明滚动区 (复刻 qt_app 的 wrap_in_scroll: 透明底 + accent 滚动条)."""
        widget.setAttribute(QtCore.Qt.WA_StyledBackground, True)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidget(widget)
        widget.setAutoFillBackground(False)
        scroll.viewport().setObjectName("advancedServiceViewport")
        scroll.viewport().setAutoFillBackground(False)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setStyleSheet(f"""
            QScrollArea {{
                background-color: transparent;
                border: none;
            }}
            QScrollArea > QWidget > QWidget {{
                background-color: transparent;
            }}
            QWidget#advancedServiceViewport {{
                background: transparent;
            }}
            QScrollBar:vertical {{
                border: none;
                background: transparent;
                width: 8px;
                margin: 0px 0px 0px 0px;
                border-radius: 0px;
            }}
            QScrollBar::handle:vertical {{
                background: {self._c('btn_primary_hover', '#6366F1')};
                min-height: 20px;
                border-radius: 4px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: {self._c('btn_primary_hover', '#5258CF')};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
                background: none;
            }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: transparent;
            }}
            QScrollBar:horizontal {{
                border: none;
                background: transparent;
                height: 8px;
                margin: 0px 0px 0px 0px;
                border-radius: 0px;
            }}
            QScrollBar::handle:horizontal {{
                background: {self._c('btn_primary_hover', '#6366F1')};
                min-width: 20px;
                border-radius: 4px;
            }}
            QScrollBar::handle:horizontal:hover {{
                background: {self._c('btn_primary_hover', '#5258CF')};
            }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
                width: 0px;
                background: none;
            }}
            QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
                background: transparent;
            }}
        """)
        return scroll

    # ---------------- 主题 ----------------

    def _c(self, key: str, default: str = "") -> str:
        try:
            return self.theme_manager.colors.get(key, default)
        except Exception:
            return default

    def _apply_tab_style(self) -> None:
        """tab 样式 (复刻 background_task_panel, 全 token 化).

        字体必须走 API setFont 而不是 QSS `font:` 简写 (2026-11-10 真机 bug):
        QSS 伪元素字体只参与渲染, **不进 tab 的 sizeHint** —— hint 用的是
        tab bar 的 widget 字体 (Windows 默认 Segoe UI 9pt), 比 QSS 渲染的
        10pt YaHei 窄 ~10%, tab 被排得比文字短, 尾字硬切半个 (ElideNone 下
        连省略号都没有). API 字体 hint 与渲染同源, 永远一致.
        基础字体取 **bold**: hint 按最宽变体算, 选中态 (QSS 渲染加粗) 必然
        放得下; 未选中态 QSS 压回 normal (渲染比 hint 窄, 同样安全).
        """
        label = self._c("label", "#E5E7EB")
        muted = self._c("label_muted", "#9CA3AF")
        accent = self._c("btn_primary_hover", "#9E77ED")
        panel_bg = self._c("content_bg", "#1F2937")
        tab_border = self._c("input_border", "#4B5563")
        _px, _pt = self._px, self._pt

        font = QtGui.QFont()
        font.setFamily("Microsoft YaHei UI")
        font.setPointSize(_pt(10))
        font.setBold(True)
        self._tabs.tabBar().setFont(font)

        self._tabs.setStyleSheet(f"""
            QTabWidget#advancedServiceTabs, QTabWidget#advancedServiceTabs > QStackedWidget,
            QTabWidget#advancedServiceTabs > QTabBar {{ background: transparent; }}
            QTabWidget::pane {{
                border: none;
                border-top: 1px solid {tab_border};
                background: transparent;
                top: -1px;
            }}
            QTabBar::tab {{
                background-color: transparent;
                color: {muted};
                border: 1px solid {tab_border};
                border-bottom: none;
                border-top-left-radius: {_px(8)}px;
                border-top-right-radius: {_px(8)}px;
                padding: {_px(8)}px {_px(14)}px;
                margin-right: {_px(4)}px;
                /* 字体故意不写在这里: 见上方 docstring, QSS 字体不进 sizeHint */
            }}
            QTabBar::tab:selected {{
                background-color: {panel_bg};
                color: {accent};
                font-weight: bold;
            }}
            QTabBar::tab:!selected {{ font-weight: normal; }}
            QTabBar::tab:hover:!selected {{ color: {label}; }}
            /* tab 多到溢出时的 ◀▶ 滚动按钮 (不写 image, 箭头字形走基础样式,
               color 参与 palette 渲染; 深浅主题下均可见) */
            QTabBar::scroller {{ width: {_px(26)}px; }}
            QTabBar::scroller:disabled {{ width: 0px; }}
            QTabBar QToolButton {{
                background-color: transparent;
                border: none;
                color: {muted};
            }}
            QTabBar QToolButton:hover {{ color: {label}; }}
        """)

    def _on_theme_changed(self, theme_styles):
        self.update_theme(theme_styles)

    def update_theme(self, theme_styles=None):
        """重应用 tab 样式 + 转发给三个子页面 (它们不在 qt_app._new_pages 里)."""
        super().update_theme(theme_styles)
        styles = theme_styles if theme_styles is not None else \
            (self.theme_manager.styles if self.theme_manager else None)
        self._apply_tab_style()
        if styles is not None:
            for child in self._child_pages():
                try:
                    if hasattr(child, "update_theme"):
                        child.update_theme(styles)
                except Exception:
                    pass

    def _child_pages(self):
        return tuple(c for c in (self._webui_page, self._openjutsu_page, self._h3_page)
                     if c is not None)

    def select_service(self, service_id):
        scroll = {
            "openjutsu": self._openjutsu_scroll,
            "h3-engine": self._h3_scroll,
            "webui": self._webui_scroll,
        }.get(service_id)
        if scroll is not None:
            self._tabs.setCurrentWidget(scroll)

    # ---------------- 外部 hook ----------------

    def refresh_after_env_switch(self):
        """切换环境后刷新每个服务页。"""
        for child in self._child_pages():
            try:
                if hasattr(child, "refresh_after_env_switch"):
                    child.refresh_after_env_switch()
            except Exception:
                pass
