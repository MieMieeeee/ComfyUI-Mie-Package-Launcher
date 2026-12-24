"""作者主页、发布平台与资源下载。"""

from core.i18n import tr
from PyQt5 import QtCore, QtGui, QtWidgets

from ui import assets_helper
from ui_qt.visual_icons import icon_accent, line_icon, set_line_icon
from ui_qt.widgets.custom import CircleAvatar
from .base_page import BasePage


HOMEPAGE = "https://miemieeeee.github.io/"
PLATFORMS = (
    (tr("about_me.bilibili"), "tv", "rose", "@黎黎原上咩", "https://space.bilibili.com/449342345"),
    ("YouTube", "video", "rose", "@SweetValberry", "https://www.youtube.com/@SweetValberry"),
    ("GitHub", "code", "violet", "@MieMieeeee", "https://github.com/MieMieeeee"),
    (tr("about_me.feishu_wiki"), "book", "blue", tr("about_me.feishu_wiki_2"), "https://dcn8q5lcfe3s.feishu.cn/wiki/IYHAwFhLviZIHBk7C7XccuJBn3c"),
)
RESOURCES = (
    (tr("about_me.comfyui_package"), "archive", "violet", "https://pan.quark.cn/s/4b98f758d6d4",
     "https://pan.baidu.com/s/1-shiphL-2RSt51RqyLBzGA?pwd=ukhx"),
    # 百度网盘的模型库已停止维护。
    (tr("about_me.models"), "database", "blue", "https://pan.quark.cn/s/3be6eb0d7f65", None),
    (tr("about_me.workflows"), "workflow", "mint", "https://pan.quark.cn/s/59bafd8bf39d",
     "https://pan.baidu.com/s/1Ya3XeqPIMU15RQd8Tie9FA?pwd=5r6r"),
)


class AboutMePage(BasePage):
    def __init__(self, theme_manager, parent=None):
        super().__init__(theme_manager, parent)
        self._icons = []
        self._content = QtWidgets.QFrame()
        self._content.setObjectName("AuthorContent")
        outer = QtWidgets.QHBoxLayout(self)
        outer.addStretch(1)
        outer.addWidget(self._content, 100)
        outer.addStretch(1)
        outer.setSpacing(0)
        self._stack = QtWidgets.QVBoxLayout(self._content)
        self._stack.setContentsMargins(0, 0, 0, 0)

        profile = QtWidgets.QFrame()
        profile.setObjectName("AuthorProfile")
        self._profile = QtWidgets.QGridLayout(profile)
        path = assets_helper.resolve_asset_variants(["about_me.jpg", "about_me.png"])
        pixmap = QtGui.QPixmap(str(path)) if path else None
        self._avatar = CircleAvatar(pixmap, 86, theme_manager.styles)
        self._profile.addWidget(self._avatar, 0, 0, 2, 1)
        self._profile.addWidget(self._label("黎黎原上咩", "AuthorName"), 0, 1, 1, 2,
                                QtCore.Qt.AlignBottom)
        self._profile.addWidget(self._label("未觉池塘春草梦，阶前梧叶已秋声", "Quote"), 1, 1, 1, 2,
                                QtCore.Qt.AlignTop)
        divider = QtWidgets.QFrame()
        divider.setObjectName("Divider")
        divider.setFixedHeight(1)
        self._profile.addWidget(divider, 2, 0, 1, 3)
        self._site = QtWidgets.QVBoxLayout()
        self.domain = self._link(QtCore.QUrl(HOMEPAGE).host(), HOMEPAGE, "Domain")
        self._icons.append((self.domain, "globe", "violet"))
        self._site.addWidget(self.domain, 0, QtCore.Qt.AlignLeft)
        self._site.addWidget(self._label(tr("about_me.ai_video_tutorials_projects_and_open"), "Description"))
        self._profile.addLayout(self._site, 3, 0, 1, 2)
        self.visit_btn = self._link(tr("about_me.visit_my_website"), HOMEPAGE, "VisitHome")
        self._profile.addWidget(self.visit_btn, 3, 2, QtCore.Qt.AlignRight)
        self._profile.setColumnStretch(1, 1)
        self._stack.addWidget(profile)

        self._stack.addWidget(self._label(tr("about_me.videos_code_and_guides"), "SectionTitle"))
        self._platforms = QtWidgets.QHBoxLayout()
        for name, icon, accent, handle, url in PLATFORMS:
            button = self._link(name, url, "Platform", handle)
            self._icons.append((button, icon, accent))
            self._platforms.addWidget(button, 1)
        self._stack.addLayout(self._platforms)

        heading = QtWidgets.QHBoxLayout()
        heading.addWidget(self._label(tr("about_me.downloads"), "SectionTitle"))
        heading.addStretch()
        heading.addWidget(self._label(tr("about_me.files_may_vary_between_drives"), "DownloadHint"))
        self._stack.addLayout(heading)
        downloads = QtWidgets.QFrame()
        downloads.setObjectName("Downloads")
        self._downloads = QtWidgets.QGridLayout(downloads)
        self._downloads.setColumnStretch(1, 1)
        for row, (name, icon, accent, quark, baidu) in enumerate(RESOURCES):
            image = QtWidgets.QLabel()
            self._icons.append((image, icon, accent))
            self._downloads.addWidget(image, row, 0)
            self._downloads.addWidget(self._label(name, "Resource"), row, 1)
            for column, (provider, url) in enumerate(((tr("about_me.quark_drive"), quark), (tr("about_me.baidu_drive"), baidu)), 2):
                if not url:
                    continue
                button = self._link(provider, url, "Download", f"{name} · {provider}")
                self._downloads.addWidget(button, row, column)
        self._stack.addWidget(downloads)
        self._stack.addStretch()
        self.update_theme()

    @staticmethod
    def _label(text, role):
        label = QtWidgets.QLabel(text)
        label.setObjectName(role)
        return label

    def _link(self, title, url, role, description=None):
        button = QtWidgets.QPushButton(title)
        button.setObjectName(role)
        button.setCursor(QtCore.Qt.PointingHandCursor)
        button.setToolTip(description or url)
        button.setAccessibleName(f"{title} {description}" if description else title)
        button.clicked.connect(lambda: self._open_url(url))
        return button

    def _open_url(self, url):
        if not QtGui.QDesktopServices.openUrl(QtCore.QUrl(url)):
            QtWidgets.QMessageBox.warning(self, tr("about_me.could_not_open_browser"), tr("about_me.open_this_address_in_your_browser", url=url))

    def _on_theme_changed(self, theme_styles):
        self.update_theme(theme_styles)

    def update_theme(self, theme_styles=None):
        super().update_theme(theme_styles)
        s = theme_styles or self.theme_manager.styles
        px, pt, dark = s._px, s._pt, s.c.dark
        self.layout().setContentsMargins(*([px(20)] * 4))
        self._content.setMaximumWidth(px(780))
        self._content.setMinimumWidth(px(580))
        self._stack.setSpacing(px(16))
        self._site.setSpacing(px(5))
        self._profile.setContentsMargins(px(28), px(24), px(28), px(24))
        self._profile.setHorizontalSpacing(px(20))
        self._profile.setVerticalSpacing(px(16))
        self._platforms.setSpacing(px(12))
        self._downloads.setContentsMargins(px(24), px(20), px(20), px(20))
        self._downloads.setSpacing(px(14))
        self._avatar.update_theme(s)
        set_line_icon(self.visit_btn, "external", s, size=17, color="#FFFFFF", spacing=4)
        for widget, icon, accent in self._icons:
            color = icon_accent(accent, dark)
            if isinstance(widget, QtWidgets.QLabel):
                widget.setPixmap(line_icon(icon, px(19), color).pixmap(px(19)))
            else:
                set_line_icon(widget, icon, s, size=18, color=color, spacing=4)

        ink = s.c.get("label")
        muted = s.c.get("label_muted")
        accent = icon_accent("violet", dark)
        edge = "#384456" if dark else "#D9DFEA"
        panel = s.c.get("card_bg")
        start, end = ("#30294B", "#20283D") if dark else ("#F0EAFF", "#F5F8FF")
        self._content.setStyleSheet(f"""
            QFrame#AuthorContent, QLabel {{ background: transparent; border: none; }}
            QLabel, QPushButton {{ color: {ink}; font: {pt(10)}pt "Microsoft YaHei UI"; }}
            QFrame#AuthorProfile {{
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {start}, stop:1 {end});
                border: 1px solid {"#534773" if dark else "#D9CCFB"}; border-radius: {px(16)}px;
            }}
            QLabel#AuthorName {{ font: bold {pt(20)}pt "Microsoft YaHei UI"; }}
            QLabel#Quote {{ color: {muted}; font: {pt(12)}pt "KaiTi", "Microsoft YaHei UI"; }}
            QLabel#Description {{ color: {muted}; }}
            QLabel#DownloadHint {{ color: {muted}; padding-top: {px(10)}px; }}
            QFrame#Divider {{ background: {"#514664" if dark else "#D6CCEF"}; border: none; }}
            QLabel#SectionTitle {{
                font: bold {pt(12)}pt "Microsoft YaHei UI"; padding-top: {px(10)}px;
            }}
            QFrame#Downloads, QPushButton {{
                background: {panel}; border: 1px solid {edge}; border-radius: {px(10)}px;
            }}
            QPushButton {{ padding: {px(10)}px {px(16)}px; }}
            QPushButton#Platform {{ padding: {px(16)}px {px(6)}px; font-size: {pt(11)}pt; }}
            QPushButton#Download {{ padding: {px(8)}px {px(22)}px; border-radius: {px(7)}px; }}
            QPushButton:hover, QPushButton:focus {{
                border-color: {accent}; background: {start}; color: {accent};
            }}
            QPushButton#Domain {{
                color: {accent}; font: bold {pt(14)}pt "Segoe UI";
                border: none; padding: 0; background: transparent;
            }}
            QPushButton#Domain:hover, QPushButton#Domain:focus {{ text-decoration: underline; }}
            QPushButton#VisitHome {{
                color: white; background: #7550CE; font: bold {pt(11)}pt "Microsoft YaHei UI";
                padding: {px(12)}px {px(22)}px; border: 1px solid transparent;
            }}
            QPushButton#VisitHome:hover, QPushButton#VisitHome:focus {{
                background: #6541BA; border-color: {accent};
            }}
        """)
