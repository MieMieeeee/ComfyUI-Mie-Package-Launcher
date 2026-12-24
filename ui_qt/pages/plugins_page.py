"""插件（custom_nodes）管理页面 —— 纯 UI + 信号。

页面职责：展示已装插件列表 + 勾选 + 通过信号请求操作。
- populate(plugins)：填充列表（plugins 来自 PluginService.list_installed）
- 信号由控制器（PluginController）接线到 PluginService（后台线程 + 进度）：
    update_all_requested / update_selected_requested(list) / refresh_requested
    disable_selected_requested(list) / enable_selected_requested(list)
    uninstall_selected_requested(list) / install_requested(str)
    check_updates_requested / outdated_reported(list) / force_update_suggested(list)

页面不直接调 PluginService，也不 import qt_app —— 这样可在 offscreen 下单测。

字段约定（plugins 来自 PluginService.list_installed）：
- name:     展示用纯名（已刻掉 .disabled 后缀）
- dir_name: 磁盘真实目录名（禁用插件带 .disabled 后缀），操作一律传它
- enabled:  是否启用（据 dir_name 是否以 .disabled 结尾判断）
- is_git/version/remote_url: git 元信息
"""
from core.i18n import tr
from typing import Any, Optional  # B8 CR：run_force_update 里用了局部注解 `Any`，不跑运行时求值但
                         # 一旦移到模块级或加 from __future__ import annotations 前就会
                         # NameError，提前 import 消除隐患。Optional 供 run_check_updates
                         # 的错误通道注解用。
import logging
from concurrent.futures import CancelledError

from PyQt5 import QtCore, QtGui, QtWidgets

from .base_page import BasePage

logger = logging.getLogger("comfyui_launcher")  # 与 services/plugin_service 同名，进 launcher.log


# UserRole+2：标记「有更新」，由 mark_outdated 写入，delegate 读它画紫色徽章
# （item.text() 仍保留「🔄 ... [可更新]」兼容测试断言，但绘制走这个标志）。
_OUTDATED_ROLE = QtCore.Qt.UserRole + 2
# UserRole+3：远端 commit 日期（YYYY-MM-DD），仅 outdated 插件有，delegate 读它画远端日期列。
_REMOTE_DATE_ROLE = QtCore.Qt.UserRole + 3
# UserRole+4：标记「已检查更新」。mark_outdated 后所有插件都置 True；
# delegate 据此区分「有更新/无更新/未检查/无法检查/检查中」五态。
_CHECKED_ROLE = QtCore.Qt.UserRole + 4
# UserRole+5：标记「正在检查更新」。点「检查更新」到 on_done 之间为 True，
# delegate 显示「检查中」而不是「未检查」或过期的「无更新」——否则用户点完按钮
# 只能看到一片「未检查」，不知道系统在跑（检查 60 个插件要几秒）。
_CHECKING_ROLE = QtCore.Qt.UserRole + 5


def _column_geometry(width, px):
    """列表各列的 x 起点 / 宽度（delegate 与表头共用同一份真相，保证对齐）。

    width: item/content 区域可用宽度（已扣除 list padding/border）。
    px: theme_styles._px 缩放函数。
    列顺序（左→右）：复选框 | 图标+名称 | 可更新 | 版本 | 远端日期 | 类型 | 状态。
    2026-08-18 升级：各列宽度整体放大一码，避免长 hash / 日期 / 徽章挤在一起。
    """
    right_margin = px(16)
    status_w = px(64)    # 状态列：启用/禁用 胶囊（54 宽 + 10 边距余留）
    type_w = px(56)      # 类型列：Git/CNR/本地
    local_w = px(110)    # 版本（pyproject 版本号 / git hash 短）
    remote_w = px(110)   # 远端日期（YYYY-MM-DD 10 字 + 余留）
    update_w = px(82)    # 可更新徽章列（"有更新"3 字 + 药丸 padding）
    cb_x, cb_w = px(12), px(16)
    icon_x, icon_w = px(42), px(24)
    name_x = icon_x + icon_w + px(4)
    # 右侧五列从右往左排：status | type | remote | local(version) | update
    status_x = width - right_margin - status_w
    type_x = status_x - type_w
    remote_x = type_x - remote_w
    local_x = remote_x - local_w
    update_x = local_x - update_w
    return {
        "cb_x": cb_x, "cb_w": cb_w,
        "icon_x": icon_x, "icon_w": icon_w,
        "name_x": name_x, "name_right": update_x,
        "update_x": update_x, "update_w": update_w,
        "local_x": local_x, "local_w": local_w,
        "remote_x": remote_x, "remote_w": remote_w,
        "type_x": type_x, "type_w": type_w,
        "status_x": status_x, "status_w": status_w,
        "right_margin": right_margin,
    }


class PluginItemDelegate(QtWidgets.QStyledItemDelegate):
    """插件列表行的自定义绘制：多列卡片 / 图标 / 类型/日期列 / 状态徽章 / 柔和选中态 + 左紫条。

    纯绘制（不创建子 widget）：所有交互（勾选/选中）仍由 QListWidget 的
    setCheckState / 选中模型驱动，本类只负责「怎么画」。这样 controller、qt_app、
    selected_dir_names 全部不用改，测试也不用改。

    列结构（横向，自左向右）—— 对齐 ComfyUI-Manager 的列设计：
        [复选框][类型徽章 Git/本地][🧩][名称(粗体,弹性)][本地日期][远端日期][有更新徽章]
    - 本地日期：git 插件的 HEAD commit 日期（YYYY-MM-DD），无网络开销。
    - 远端日期：仅「检查更新」后对落后插件填充（需 origin ref），未检查时为空。
    """

    def __init__(self, theme_manager, parent=None):
        super().__init__(parent)
        self.theme_manager = theme_manager
        # P0-1 同源 bug（与 PluginsPage/plugin_search_dialog 同款）：
        # __init__ 期 theme_manager.styles 是当时的实例，set_scale 会创建新 ThemeStyles，
        # 这里改实例方法每次读 live styles。与 P0-1 修法一致。
        # P2-3：5 个 QFont 不再每次 paint new，_build_fonts 预建，set_scale 后重调。
        self._font_cache = {}
        self._cb_hit_last_press = False  # P1-2：最近一次 Press 是否命中 checkbox（Release/DblClick 判断消费）

    def _px(self, v):
        return self.theme_manager.styles._px(v)

    def _pt(self, v):
        return self.theme_manager.styles._pt(v)

    def _build_fonts(self):
        """P2-3 meta-review：paint 里每次 new QFont 是轻量对象但一屏 50 行 = 250 次构造，
        也会造成 GC 压力。预建 4 档（原 deep-review 是 7 档，实际 paint 只用了 icon/name/small/
        small_bold 四个，删掉 ver/date/badge 三个死键，保持整洁）。
        B7 CR：name/small_bold 两处字重改回 DemiBold（63），不是 Bold（75）—— 原代码是
        setWeight(QtGui.QFont.DemiBold)，改成 setBold(True) 会让 名称/徽章/类型/状态 四列更粗，
        非有意变更。"""
        try:
            DemiBold = QtGui.QFont.DemiBold
            self._font_cache = {
                "icon": QtGui.QFont("Microsoft YaHei UI"),
                "name": QtGui.QFont("Microsoft YaHei UI"),
                "small": QtGui.QFont("Microsoft YaHei UI"),
                "small_bold": QtGui.QFont("Microsoft YaHei UI"),
            }
            f = self._font_cache
            f["icon"].setPointSize(self._pt(11))
            f["name"].setPointSize(self._pt(10))
            f["name"].setWeight(DemiBold)
            f["small"].setPointSize(self._pt(8))
            f["small_bold"].setPointSize(self._pt(8))
            f["small_bold"].setWeight(DemiBold)
        except Exception:
            pass

    def update_theme(self, theme_styles=None):
        """P2-3: theme/DPI 变化时重建字体（字号会变）。"""
        self._build_fonts()

    def _colors(self):
        return self.theme_manager.colors

    def paint(self, painter, option, index):
        c = self._colors()
        painter.save()
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
        # P2-3: 字体缓存。若 cache 没构建好（update_theme 未调过）就临时 new，保证 paint 不崩
        fc = self._font_cache
        if not fc:
            try:
                self._build_fonts()
                fc = self._font_cache or {}
            except Exception:
                fc = {}
        def _font(k, pt, bold=False):
            f = fc.get(k)
            if f is not None:
                return f
            f = QtGui.QFont("Microsoft YaHei UI", pt)
            if bold:
                f.setBold(True)
            return f

        rect = option.rect
        checked = index.data(QtCore.Qt.CheckStateRole) == QtCore.Qt.Checked
        selected = checked or bool(option.state & QtWidgets.QStyle.State_Selected)
        hover = bool(option.state & QtWidgets.QStyle.State_MouseOver)

        # ---- 1. 行背景（轻微卡片质感：每两行一组，极淡交替底色，避免整屏密集时失焦）----
        dark_mode = bool(c.get("dark", True))
        if selected:
            painter.fillRect(rect, QtGui.QColor(c.get("table_selected_bg", "#4B3A6E")))
        elif hover:
            painter.fillRect(rect, QtGui.QColor(c.get("group_bg", "rgba(0,0,0,0.25)")))
        elif index.row() % 2 == 1:
            # 奇数行（第 2/4/6...行）给极浅一点底（<5% alpha），做斑马纹分区，但保持极简
            if dark_mode:
                painter.fillRect(rect, QtGui.QColor(255, 255, 255, 8))
            else:
                painter.fillRect(rect, QtGui.QColor(0, 0, 0, 8))

        if selected:  # 左侧 3px 紫色指示条
            bar = c.get("selection_edge", "#B69AEF")
            painter.fillRect(QtCore.QRect(rect.left() + self._px(1), rect.top() + self._px(6),
                                          self._px(3), rect.height() - self._px(12)),
                             QtGui.QColor(bar))
        # 不选中小行才画底部分割线，选中行用左边紫条 + 整块紫底，视觉权重更高，不需要分割线打断
        if not selected:
            div = QtGui.QColor(255, 255, 255, 16) if dark_mode else QtGui.QColor(0, 0, 0, 18)
            painter.fillRect(
                QtCore.QRect(
                    rect.left() + self._px(16),
                    rect.bottom() - self._px(1),
                    max(0, rect.width() - self._px(32)),
                    self._px(1),
                ),
                div,
            )

        # ---- 2. 读数据 ----
        plugin = index.data(QtCore.Qt.UserRole) or {}
        outdated = bool(index.data(_OUTDATED_ROLE))
        checked_update = bool(index.data(_CHECKED_ROLE))  # 是否已点过「检查更新」
        checking = bool(index.data(_CHECKING_ROLE))        # 是否正在检查
        remote_date = index.data(_REMOTE_DATE_ROLE) or ""
        enabled = plugin.get("enabled", True)
        name = plugin.get("name", index.data(QtCore.Qt.DisplayRole) or "")
        kind = plugin.get("kind", "local")  # git / cnr / local
        # 版本：优先 pyproject 版本号（CNR/git 插件都有），回退 git commit 日期
        version = plugin.get("version", "") or plugin.get("local_date", "")

        # ---- 列几何（与表头共用 _column_geometry，保证对齐）----
        g = _column_geometry(rect.width(), self._px)

        # ---- 3. 复选框（原生绘制，必须手动把 check state 设进 opt.state 才有视觉反馈）----
        style = option.widget.style()
        opt_cb = QtWidgets.QStyleOptionButton()
        opt_cb.rect = QtCore.QRect(rect.left() + g["cb_x"],
                                   rect.center().y() - self._px(8),
                                   g["cb_w"], self._px(16))
        # option.state 只含 Selected/Enabled/MouseOver，不含勾选态。
        # PE_IndicatorCheckBox 靠 State_On/State_Off 画选中/未选中外观，
        # 必须从 index 读 CheckStateRole 并或进 opt_cb.state，否则勾选了框也不变。
        opt_cb.state = option.state | (QtWidgets.QStyle.State_On if checked
                                       else QtWidgets.QStyle.State_Off)
        style.drawPrimitive(QtWidgets.QStyle.PE_IndicatorCheckBox, opt_cb, painter, option.widget)

        # ---- 4. 🧩 图标（紧跟复选框）。不使用 emoji 渲染（不同平台 emoji 字重不一、抗锯齿差），
        # 改成 QPainter 画的纯色「方块+小十字」图标，在深/浅主题上都统一。
        icon_x = rect.left() + g["icon_x"]
        icon_cy = rect.center().y()
        icon_w = g["icon_w"]
        icon_h = self._px(24)
        icon_cx = icon_x + icon_w // 2
        # 方块底（圆角 4px）
        muted_color = QtGui.QColor(c.get("label_muted", "#9CA3AF"))
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(muted_color)
        r = QtCore.QRect(icon_x + icon_w // 2 - self._px(9),
                         int(icon_cy - self._px(9)),
                         self._px(18), self._px(18))
        painter.drawRoundedRect(r, self._px(4), self._px(4))
        # 十字凹口（让方块看起来像「插件/拼图块」）—— 挖掉上/下/左/右四个小方块的中心小块？
        # 简化方案：方块上叠加一个透明圆形凹口 = 画一个 6px 的小圆，用背景色盖住（因为背景色透明无法 cover，
        # 改用在方块四角画 4 个小圆点，像拼图凸块，视觉含义等同"插件"）
        painter.setBrush(QtGui.QColor(c.get("input_bg", "#111827")))
        dot_r = self._px(2)
        # 四个凸点：上下左右中心
        painter.drawEllipse(QtCore.QPoint(icon_cx, r.top() - 1), dot_r, dot_r)
        painter.drawEllipse(QtCore.QPoint(icon_cx, r.bottom() + 1), dot_r, dot_r)
        painter.drawEllipse(QtCore.QPoint(r.left() - 1, icon_cy), dot_r, dot_r)
        painter.drawEllipse(QtCore.QPoint(r.right() + 1, icon_cy), dot_r, dot_r)

        # ---- 5. 名称（粗体；禁用态灰。「可更新」标记移到独立列，名称区不加前缀）----
        name_x = rect.left() + g["name_x"]
        name_right = rect.left() + g["name_right"]
        name_font = _font("name", self._pt(10.5), True)
        painter.setFont(name_font)
        if not enabled:
            painter.setPen(QtGui.QColor(c.get("label_dim", "#6B7280")))
        else:
            painter.setPen(QtGui.QColor(c.get("text", "#FFFFFF")))
        name_rect = QtCore.QRect(name_x, rect.top(), max(0, name_right - name_x), rect.height())
        fm = QtGui.QFontMetrics(name_font)
        elided = fm.elidedText(name, QtCore.Qt.ElideRight, name_rect.width())
        painter.drawText(name_rect, QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft, elided)

        # ---- 6. 可更新列（四态：有更新/无更新/无法检查/未检查）----
        update_rect = QtCore.QRect(rect.left() + g["update_x"], rect.top(),
                                   g["update_w"], rect.height())
        uf = _font("small_bold", self._pt(8), True)
        painter.setFont(uf)
        px_margin = self._px(2)
        pill_h = self._px(20)
        pill_w = g["update_w"] - px_margin * 2
        pill_x = update_rect.center().x() - pill_w // 2
        pill_y = update_rect.center().y() - pill_h // 2
        pill = QtCore.QRect(pill_x, pill_y, pill_w, pill_h)
        accent = c.get("btn_primary_hover", "#9E77ED")
        muted = c.get("label_muted", "#9CA3AF")
        dim = c.get("label_dim", "#6B7280")
        success = "#22C55E"
        if checking:
            # 正在检查：临时状态，优先级最高（盖住过期的「有更新/无更新」）。
            # 点「检查更新」到出结果之间可能是好几秒，不能让用户对着「未检查」干等。
            painter.setBrush(QtGui.QColor(107, 114, 128, 32))
            painter.setPen(QtCore.Qt.NoPen)
            painter.drawRoundedRect(pill, pill_h // 2, pill_h // 2)
            painter.setPen(QtGui.QColor(muted))
            painter.drawText(pill, QtCore.Qt.AlignCenter, tr("plugins.checking"))
        elif outdated:
            # 有更新：紫色药丸
            painter.setBrush(QtGui.QColor(127, 86, 217, 50))
            painter.setPen(QtCore.Qt.NoPen)
            painter.drawRoundedRect(pill, pill_h // 2, pill_h // 2)
            painter.setPen(QtGui.QColor(accent))
            painter.drawText(pill, QtCore.Qt.AlignCenter, tr("plugins.available"))
        elif checked_update and kind in ("git", "cnr"):
            # 已检查且非 outdated：无更新（绿色淡底）
            painter.setBrush(QtGui.QColor(34, 197, 94, 35))
            painter.setPen(QtCore.Qt.NoPen)
            painter.drawRoundedRect(pill, pill_h // 2, pill_h // 2)
            painter.setPen(QtGui.QColor(success))
            painter.drawText(pill, QtCore.Qt.AlignCenter, tr("plugins.up_to_date"))
        elif checked_update and kind == "local":
            # 已检查但 local：无法检查更新源
            painter.setPen(QtGui.QColor(dim))
            painter.drawText(update_rect, QtCore.Qt.AlignVCenter | QtCore.Qt.AlignCenter, tr("plugins.check_failed"))
        else:
            # 未检查（点检查更新前）：用淡药丸状半透明背景 + "未检查"提示，
            # 代替原来的 "—" 单字，让用户知道这列是"还没查"不是"没有更新"。
            painter.setBrush(QtGui.QColor(107, 114, 128, 32))
            painter.setPen(QtCore.Qt.NoPen)
            painter.drawRoundedRect(pill, pill_h // 2, pill_h // 2)
            painter.setPen(QtGui.QColor(dim))
            painter.drawText(pill, QtCore.Qt.AlignCenter, tr("plugins.unchecked"))

        # ---- 7. 版本列（优先 pyproject 版本号；无则 git 日期；都没有 —）----
        painter.setFont(_font("small", self._pt(8)))
        local_rect = QtCore.QRect(rect.left() + g["local_x"], rect.top(), g["local_w"], rect.height())
        if version:
            painter.setPen(QtGui.QColor(c.get("label_muted", "#9CA3AF")))
            painter.drawText(local_rect, QtCore.Qt.AlignVCenter | QtCore.Qt.AlignCenter, version)
        else:
            painter.setPen(QtGui.QColor(c.get("label_dim", "#6B7280")))
            painter.drawText(local_rect, QtCore.Qt.AlignVCenter | QtCore.Qt.AlignCenter, "—")

        # ---- 8. 远端日期（检查更新后才有；落后时用强调色）----
        remote_rect = QtCore.QRect(rect.left() + g["remote_x"], rect.top(), g["remote_w"], rect.height())
        if remote_date:
            painter.setPen(QtGui.QColor(c.get("btn_primary_hover", "#9E77ED")) if outdated
                           else QtGui.QColor(c.get("label_muted", "#9CA3AF")))
            painter.drawText(remote_rect, QtCore.Qt.AlignVCenter | QtCore.Qt.AlignCenter, remote_date)
        else:
            painter.setPen(QtGui.QColor(c.get("label_dim", "#6B7280")))
            painter.drawText(remote_rect, QtCore.Qt.AlignVCenter | QtCore.Qt.AlignCenter, "—")

        # ---- 9. 类型列（Git / CNR / 本地，三态纯文字）----
        type_rect = QtCore.QRect(rect.left() + g["type_x"], rect.top(), g["type_w"], rect.height())
        tf = _font("small_bold", self._pt(8), True)
        painter.setFont(tf)
        # git=紫（可 pull 更新）/ cnr=蓝（registry 发布版）/ local=灰（无更新源）
        if kind == "git":
            type_text, type_color = "Git", QtGui.QColor(c.get("btn_primary_hover", "#9E77ED"))
        elif kind == "cnr":
            type_text, type_color = "CNR", QtGui.QColor("#60A5FA")
        else:
            type_text, type_color = tr("plugins.local"), QtGui.QColor(c.get("label_muted", "#9CA3AF"))
        painter.setPen(type_color)
        painter.drawText(type_rect, QtCore.Qt.AlignVCenter | QtCore.Qt.AlignCenter, type_text)

        # ---- 10. 状态列（胶囊+圆点：启用=绿，禁用=灰）----
        status_rect = QtCore.QRect(rect.left() + g["status_x"], rect.top(),
                                   g["status_w"], rect.height())
        sf = _font("small_bold", self._pt(8), True)
        painter.setFont(sf)
        # 胶囊尺寸：居中于 status_rect
        pill_w, pill_h = self._px(54), self._px(20)
        pill_x = status_rect.center().x() - pill_w // 2
        pill_y = status_rect.center().y() - pill_h // 2
        pill_rect = QtCore.QRect(pill_x, pill_y, pill_w, pill_h)
        if enabled:
            dot_color = QtGui.QColor("#22C55E")
            pill_bg = QtGui.QColor(34, 197, 94, 40)   # 绿 15% alpha
            text_color = QtGui.QColor("#4ADE80")
            text = tr("common.enable")
        else:
            dot_color = QtGui.QColor(c.get("label_dim", "#6B7280"))
            pill_bg = QtGui.QColor(107, 114, 128, 40)  # 灰 15% alpha
            text_color = QtGui.QColor(c.get("label_muted", "#9CA3AF"))
            text = tr("plugins.disable")
        # 胶囊底
        painter.setBrush(pill_bg)
        painter.setPen(QtCore.Qt.NoPen)
        painter.drawRoundedRect(pill_rect, pill_h // 2, pill_h // 2)
        # 圆点（胶囊内左侧）
        dot_r = self._px(4)
        dot_cx = pill_x + self._px(10)
        dot_cy = pill_rect.center().y()
        painter.setBrush(dot_color)
        painter.drawEllipse(QtCore.QPoint(dot_cx, dot_cy), dot_r, dot_r)
        # 文字（圆点右侧）
        painter.setPen(text_color)
        text_rect = QtCore.QRect(dot_cx + dot_r + self._px(4), pill_y,
                                 pill_w - self._px(14), pill_h)
        painter.drawText(text_rect, QtCore.Qt.AlignVCenter | QtCore.Qt.AlignLeft, text)

        painter.restore()

    def sizeHint(self, option, index):
        # 48 → 52：行高加大一码，每行多 4px，name 粗体 + emoji 上下有呼吸
        return QtCore.QSize(0, self.theme_manager.styles._px(52))

    def editorEvent(self, event, model, option, index):
        """自绘 checkbox 后，点击→toggle 完全由本 delegate 接管。

        关键坑：QStyledItemDelegate 基类的 editorEvent 在 MouseButtonRelease 时会
        对 checkable item 再 toggle 一次。若我们只在 Press 处理、Release fallthrough
        到 super()，就会「Press toggle + Release toggle = 抵消」，用户看到没反应。

        P1-2 meta-review：原实现 Release 一律返回 True（消费）= 点行非 checkbox 区也
        不会触发行选中；且双击时 Press + DblClick → 两个 Press（各 toggle 一次）抵消，
        用户看到没反应。修法：
        - Press 命中 checkbox → 记 _cb_hit_last_press=True，执行 toggle。
        - Release 只在 _cb_hit_last_press 时返回 True（消费），否则 False（让基类执行
          行选中）。
        - DblClick（双击）命中 checkbox 时也消费（避免基类再 toggle），否则 False。
        """
        etype = event.type()
        # 计算 checkbox 命中矩形（共用）
        def _hit_cb():
            g = _column_geometry(option.rect.width(), self._px)
            cb_rect = QtCore.QRect(option.rect.left() + g["cb_x"],
                                   option.rect.center().y() - self._px(8),
                                   g["cb_w"], self._px(16))
            return cb_rect.contains(event.pos())

        if etype == QtCore.QEvent.MouseButtonPress and event.button() == QtCore.Qt.LeftButton:
            if _hit_cb():
                self._cb_hit_last_press = True
                checked = (index.data(QtCore.Qt.CheckStateRole) == QtCore.Qt.Checked)
                model.setData(index, QtCore.Qt.Unchecked if checked else QtCore.Qt.Checked,
                              QtCore.Qt.CheckStateRole)
                return True
            self._cb_hit_last_press = False
            return super().editorEvent(event, model, option, index)

        if etype == QtCore.QEvent.MouseButtonRelease:
            # Release 只在最近一次 Press 命中 checkbox 时消费，否则给基类处理行选中
            hit = getattr(self, "_cb_hit_last_press", False)
            self._cb_hit_last_press = False
            return True if hit else super().editorEvent(event, model, option, index)

        if etype == QtCore.QEvent.MouseButtonDblClick and event.button() == QtCore.Qt.LeftButton:
            if _hit_cb():
                # 命中 checkbox：消费双击，避免基类再 toggle。Press 已经在第一次时 toggled 过了。
                return True
            return super().editorEvent(event, model, option, index)

        return super().editorEvent(event, model, option, index)


class _PluginListHeader(QtWidgets.QWidget):
    """插件列表的表头行。

    用 paintEvent + _column_geometry 自绘。为与下方 delegate 的列严格对齐，
    持有 list_widget 引用，paint 时直接读 item 的实际绘制 rect（option.rect）宽度，
    保证表头和内容用「同一份宽度」算列位，杜绝错位。
    不在 QListWidget 内部（那样会被当成一行），而是固定在列表上方。

    注意：这是裸 QWidget（不是 BasePage），所以需要自己显式 register_listener，
    不要与 PluginsPage（BasePage 子类）搞混。
    """

    def __init__(self, theme_manager, list_widget=None, parent=None):
        super().__init__(parent)
        self.theme_manager = theme_manager
        self._list_widget = list_widget  # 弱引用，paint 时读它的 item rect 宽度
        self.setAttribute(QtCore.Qt.WA_StyledBackground, True)
        # 与 PluginsPage 同款：_px/_pt 每次重读 live styles，set_scale 换新 ThemeStyles 也正确
        # （见 PluginsPage._px 的注释，同源 bug）
        self.update_theme()
        # BasePage 没注册过，这里必须自己显式注册
        if self.theme_manager:
            self.theme_manager.register_listener(lambda _s: self.update_theme())

    # DPI helper（与 PluginsPage._px 同款）
    def _px(self, base):
        styles = getattr(self.theme_manager, "styles", None) if self.theme_manager else None
        return styles._px(base) if styles else base

    def _pt(self, base):
        styles = getattr(self.theme_manager, "styles", None) if self.theme_manager else None
        return styles._pt(base) if styles else base

    def _build_header_qss(self):
        c = getattr(self.theme_manager, "colors", {}) if self.theme_manager else {}
        px = self._px
        return (f"_PluginListHeader {{"
                f" background-color: {c.get('group_bg', 'rgba(0,0,0,0.25)')};"
                f" border: none;"
                f" border-bottom: 1px solid {c.get('input_border', '#4B5563')};"
                f" border-top-left-radius: {px(11)}px;"
                f" border-top-right-radius: {px(11)}px;"
                f"}}")

    def update_theme(self, _theme_styles=None):
        """主题 / DPI 变化：重建 QSS + 重算固定高度。"""
        try:
            self.setStyleSheet(self._build_header_qss())
        except Exception:
            pass
        try:
            # 30 → 36：表头加高一码，顶部呼吸感更好
            self.setFixedHeight(self._px(36))
        except Exception:
            pass
        try:
            self.update()
        except Exception:
            pass

    def _content_width(self):
        """取与 delegate 完全一致的列内容区宽度：读 list_widget 第一个 item 的 rect.width()。

        delegate 的 option.rect 就是这个值（list viewport 内 item 的实际绘制宽度，
        已含 padding/滚动条扣除）。表头用同一个值算 _column_geometry，列位天然对齐。
        list_widget 不可用或为空时回退到自身宽度近似。
        """
        lw = self._list_widget
        if lw is not None:
            try:
                # 取第一个可见 item 的 rect（和 delegate 用的 option.rect 同源）
                item = lw.item(0)
                if item is not None:
                    r = lw.visualItemRect(item)
                    if r.width() > 0:
                        return r.width()
            except Exception:
                pass
        return max(0, self.width() - 2)

    def paintEvent(self, _event):
        c = self.theme_manager.colors
        px = self.theme_manager.styles._px
        pt = self.theme_manager.styles._pt
        # 与 delegate 同口径的列内容区宽度
        w = self._content_width()
        g = _column_geometry(w, px)
        # ox 偏移：表头自身 border(1)。delegate 用 rect.left()（已含 list padding），
        # 这里表头没有 list 的内 padding，用自身 border 偏移 + list 的 padding 对齐。
        lw = self._list_widget
        pad = 0
        if lw is not None:
            try:
                # list 的 contentsMargins/padding —— QListWidget 的 viewport 起点
                item = lw.item(0)
                if item is not None:
                    r = lw.visualItemRect(item)
                    # 表头左边到 item rect 左边的偏移
                    pad = max(0, r.left() - 1)
            except Exception:
                pass
        ox = pad + 1

        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
        label_font = QtGui.QFont("Microsoft YaHei UI", pt(8))
        label_font.setWeight(QtGui.QFont.DemiBold)
        painter.setFont(label_font)
        painter.setPen(QtGui.QColor(c.get("label_muted", "#9CA3AF")))

        def draw_label(x, wdt, text, align=QtCore.Qt.AlignCenter):
            painter.drawText(QtCore.QRect(ox + x, 0, wdt, self.height()),
                             QtCore.Qt.AlignVCenter | align, text)

        # 复选框列：留白（不画标题，留给复选框区域）
        # 名称列（左对齐，覆盖 icon + name 区）
        name_x = g["icon_x"]
        name_w = g["name_right"] - name_x
        draw_label(name_x, name_w, tr("plugins.custom_node"), QtCore.Qt.AlignLeft)
        # 可更新 / 版本 / 远端日期 / 类型 / 状态
        draw_label(g["update_x"], g["update_w"], tr("common.updates"))
        draw_label(g["local_x"], g["local_w"], tr("common.version"))
        draw_label(g["remote_x"], g["remote_w"], tr("plugins.remote_date"))
        draw_label(g["type_x"], g["type_w"], tr("plugins.type"))
        draw_label(g["status_x"], g["status_w"], tr("companion.status"))
        painter.end()


class _StatCard(QtWidgets.QFrame):
    """状态统计卡片：左侧小圆点 + 右侧大号数字 + 下方语义标签。

    4 张一组：总数 / 可更新 / 已启用 / 已禁用。风格参考 Apple Settings/Arc Sidebar：
    - 卡片底：比页面背景浅一档半透明磨砂（group_bg）
    - 圆角 12px，1px border（弱描边）
    - 数字使用 accent/dot 颜色（每张卡的主题色），粗体大号
    - 下方 9pt muted 标签，数字和标签纵向间距极小，视觉紧凑但不挤
    """

    def __init__(self, theme_manager, label: str, dot_color: str, accent_color: str,
                 parent=None):
        super().__init__(parent)
        self.theme_manager = theme_manager
        self._label_text = label
        self._dot_color = dot_color
        self._accent_color = accent_color
        self.setObjectName("PluginStatCard")
        self.setAttribute(QtCore.Qt.WA_StyledBackground, True)

        self._px = lambda v: (theme_manager.styles._px(v)
                              if theme_manager and getattr(theme_manager, "styles", None)
                              else v)
        self._pt = lambda v: (theme_manager.styles._pt(v)
                              if theme_manager and getattr(theme_manager, "styles", None)
                              else v)

        vl = QtWidgets.QVBoxLayout(self)
        vl.setContentsMargins(self._px(16), self._px(12), self._px(16), self._px(12))
        vl.setSpacing(self._px(2))

        # 顶部一行：语义圆点 + 标签（左侧一排小语义，不要占太多视线）
        top = QtWidgets.QHBoxLayout()
        top.setSpacing(self._px(8))
        self._dot = QtWidgets.QFrame()
        self._dot.setObjectName("PluginStatDot")
        self._dot.setFixedSize(self._px(8), self._px(8))
        self._dot.setStyleSheet(
            f"QFrame#PluginStatDot {{ background-color: {dot_color};"
            f" border-radius: {self._px(4)}px; }}")
        self._lbl_label = QtWidgets.QLabel(label)
        top.addWidget(self._dot)
        top.addWidget(self._lbl_label)
        top.addStretch()
        vl.addLayout(top)

        # 大号数字
        self._lbl_value = QtWidgets.QLabel("0")
        vl.addWidget(self._lbl_value)

        self.update_theme()
        if theme_manager:
            theme_manager.register_listener(lambda _s: self.update_theme())

    def update_theme(self, _theme_styles=None):
        c = getattr(self.theme_manager, "colors", {}) if self.theme_manager else {}
        px, pt = self._px, self._pt
        self._lbl_label.setStyleSheet(
            f"color: {c.get('label_muted', '#9CA3AF')};"
            f" font: {pt(9)}pt 'Microsoft YaHei UI';")
        self._lbl_value.setStyleSheet(
            f"color: {self._accent_color};"
            f" font: bold {pt(18)}pt 'Microsoft YaHei UI';"
            f" letter-spacing: 0.2px;")
        self.setStyleSheet(
            f"QFrame#PluginStatCard {{"
            f" background-color: {c.get('group_bg', 'rgba(0,0,0,0.2)')};"
            f" border: 1px solid {c.get('input_border', '#4B5563')};"
            f" border-radius: {px(12)}px; }}")

    def set_value(self, value: int):
        self._lbl_value.setText(str(int(value)))


class PluginsPage(BasePage):
    """插件管理页面：列已装、勾选、请求更新/卸载/启用禁用/安装/检查更新。"""

    # ---- 信号：页面 → 控制器（再由控制器调 service）----
    update_all_requested = QtCore.pyqtSignal()
    update_selected_requested = QtCore.pyqtSignal(list)
    refresh_requested = QtCore.pyqtSignal()
    force_update_suggested = QtCore.pyqtSignal(list)  # 正常更新后仍有失败 → 自动触发强制更新（qt_app 接线，带名字）

    # 新增操作信号：disable/enable 传 dir_name list；uninstall 走二次确认（见 controller/qt_app）
    disable_selected_requested = QtCore.pyqtSignal(list)
    enable_selected_requested = QtCore.pyqtSignal(list)
    uninstall_selected_requested = QtCore.pyqtSignal(list)  # 由 qt_app 弹确认框
    install_requested = QtCore.pyqtSignal(str)              # git URL / CNR id（保留，URL 安装旧路径）
    search_install_requested = QtCore.pyqtSignal()          # 打开搜索安装弹窗
    check_updates_requested = QtCore.pyqtSignal()           # 批量 ls-remote
    outdated_reported = QtCore.pyqtSignal(list, dict)        # 控制器回推：(落后 dir_name 列表, {dir_name: 远端日期})

    def __init__(self, app=None, theme_manager=None, parent=None):
        super().__init__(theme_manager, parent)
        self.app = app
        self._outdated_dir_names = set()  # 当前标记为「有更新」的 dir_name（populate 时清空）
        # preserve_outdated 刷新用：上次检查得到的远端日期 {dir_name: "YYYY-MM-DD"}，
        # 以及本次要从 outdated 集合里摘掉的 dir_name（已成功更新的）。
        self._outdated_remote_dates = {}
        self._preserve_drop = set()
        # 上次检查有多少插件连不上远端（代理/网络故障）。controller 在后台线程写，
        # qt_app 的 on_done 在 UI 线程读；不用信号是为了避免每次调用都 connect 一个
        # 捕获局部变量的 lambda 且从不 disconnect（review H1 的泄漏）。
        self._last_unreachable = 0
        # 「正在检查更新」：页面级临时状态，列表重建时据此回填 item
        self._checking = False
        self._loader = None  # PluginController 注入可从 showEvent 调用的加载入口
        self._setup_ui()

    # DPI 缩放 helper —— 每次调用读 theme_manager.styles 的【当前】实例。
    # set_scale 会新建 ThemeStyles 替换 .styles（见 theme_manager.py）；
    # 若在 __init__ 把 _px/_pt 绑到当时实例的 bound method，DPI 变化后永远停在首建 scale
    # （与 plugin_search_dialog / 三个 launch section 的旧代码同族 bug）。
    def _px(self, base):
        styles = getattr(self.theme_manager, "styles", None) if self.theme_manager else None
        return styles._px(base) if styles else base

    def _pt(self, base):
        styles = getattr(self.theme_manager, "styles", None) if self.theme_manager else None
        return styles._pt(base) if styles else base

    def _get_colors(self):
        """按当前 theme_manager.colors 取色（兜底默认值）。每次 update_theme 重走。"""
        c = getattr(self.theme_manager, "colors", {}) if self.theme_manager else {}
        return {
            "label": c.get("label", "#E5E7EB"),
            "label_muted": c.get("label_muted", "#9CA3AF"),
            "label_dim": c.get("label_dim", "#6B7280"),
            "group_bg": c.get("group_bg", "rgba(0,0,0,0.2)"),
            "input_bg": c.get("input_bg", "#111827"),
            "input_border": c.get("input_border", "#4B5563"),
            "text": c.get("text", "#E5E7EB"),
            "btn_primary_bg": c.get("btn_primary_bg", "#6366F1"),
            "btn_primary_hover": c.get("btn_primary_hover", "#818CF8"),
            "scroll_handle": c.get("scroll_handle", "#6366F1"),
            "scroll_handle_hover": c.get("scroll_handle_hover", "#5258CF"),
            "divider": c.get("divider", "#374151"),
        }

    def set_loader(self, loader):
        """设置首次显示页面时调用的加载入口。"""
        self._loader = loader

    def showEvent(self, event):
        """首次切到本页 → 触发列表加载（若还没加载过）。已加载过则跳过。

        仿 version_page / log_viewer 的 showEvent 范式。配合 qt_app 的兜底定时器
        （15s 后若用户一直没进过本页则兜底扫一次），实现「切到才扫 + 不进也兜底」。
        """
        super().showEvent(event)
        if self._loader is not None:
            self._loader()

    def set_root_available(self, available):
        self._subtitle_label.setText(
            tr("plugins.select_installed_custom_nodes_for_bulk") if available
            else tr("plugins.choose_a_valid_comfyui_root_on")
        )
        for button in (self.refresh_btn, self.search_install_btn, self.install_btn,
                       self.check_updates_btn, self.update_all_btn):
            button.setEnabled(available)

    def set_loading_state(self, loading: bool):
        """加载中显示占位 item；populate() 开头的 clear() 会自然清掉它。

        on_state_change 回调（BackgroundLoader 注入）。只在列表为空时插入占位，
        避免覆盖已有的列表内容（如刷新已有数据时不应闪占位）。
        """
        try:
            if loading and self.list_widget.count() == 0:
                item = QtWidgets.QListWidgetItem(tr("plugins.loading_custom_nodes"))
                item.setForeground(QtGui.QBrush(QtGui.QColor(
                    self.theme_manager.colors.get("label_dim", "#9CA3AF"))))
                self.list_widget.addItem(item)
        except Exception:
            pass

    def _setup_ui(self):
        c = self._get_colors()
        s = self.theme_manager.styles if self.theme_manager else None
        _px, _pt = self._px, self._pt
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(_px(28), _px(24), _px(28), _px(24))
        layout.setSpacing(_px(16))

        # ---- 1. 标题 + 右上主操作（标题+一排主按钮，左右对齐，Apple 风格）----
        titlebar = QtWidgets.QHBoxLayout()
        titlebar.setSpacing(0)
        # 左：标题 + 副标题
        title_v = QtWidgets.QVBoxLayout()
        title_v.setSpacing(_px(2))
        title_v.setContentsMargins(0, 0, 0, 0)
        title = QtWidgets.QLabel(tr("navigation.nodes"))
        title.setStyleSheet(f"""
            font: bold {_pt(18)}pt "Microsoft YaHei UI";
            color: {c['label']};
            letter-spacing: 0.2px;
        """)
        self._title_label = title
        subtitle = QtWidgets.QLabel(tr("plugins.select_installed_custom_nodes_for_bulk"))
        subtitle.setStyleSheet(
            f"color: {c['label_muted']}; font: {_pt(9)}pt 'Microsoft YaHei UI';"
        )
        self._subtitle_label = subtitle
        title_v.addWidget(title)
        title_v.addWidget(subtitle)
        titlebar.addLayout(title_v)
        titlebar.addStretch()
        # 右：主操作按钮（按权重排：刷新 · 搜索安装 · URL安装插件 ·  检查更新 · 更新全部）
        # 前三 = 浅灰 secondary（信息密度低），后二 = accent primary（高权重动作）
        top_ops = QtWidgets.QHBoxLayout()
        top_ops.setSpacing(_px(8))
        self.refresh_btn = QtWidgets.QPushButton(tr("common.refresh_list"))
        self.search_install_btn = QtWidgets.QPushButton(tr("plugins.search_install"))
        self.install_btn = QtWidgets.QPushButton(tr("plugins.install_from_url"))
        self.check_updates_btn = QtWidgets.QPushButton(tr("common.check_for_updates"))
        self.update_all_btn = QtWidgets.QPushButton(tr("common.update_all"))
        try:
            self.refresh_btn.setStyleSheet(s.secondary_button_style())
            self.search_install_btn.setStyleSheet(s.secondary_button_style())
            self.install_btn.setStyleSheet(s.secondary_button_style())
            self.check_updates_btn.setStyleSheet(s.primary_button_style())
            self.update_all_btn.setStyleSheet(s.primary_button_style())
        except Exception:
            pass
        self.refresh_btn.clicked.connect(self.refresh_requested.emit)
        self.search_install_btn.clicked.connect(self.search_install_requested.emit)
        self.check_updates_btn.clicked.connect(self.check_updates_requested.emit)
        self.update_all_btn.clicked.connect(self.update_all_requested.emit)
        for b in (self.refresh_btn, self.search_install_btn, self.install_btn,
                  self.check_updates_btn, self.update_all_btn):
            top_ops.addWidget(b)
        titlebar.addLayout(top_ops)
        layout.addLayout(titlebar)

        # ---- 2. 状态统计卡片（4 张：总数 / 可更新 / 已启用 / 已禁用）----
        # 每张卡片 = 一行大字数字 + 下方小字语义 + 左侧语义小圆点
        self._stat_total = _StatCard(
            theme_manager=self.theme_manager, label=tr("plugins.total"),
            dot_color="#7F56D9", accent_color=c["label"])
        self._stat_outdated = _StatCard(
            theme_manager=self.theme_manager, label=tr("common.updates"),
            dot_color="#9E77ED", accent_color="#9E77ED")
        self._stat_enabled = _StatCard(
            theme_manager=self.theme_manager, label=tr("common.enabled"),
            dot_color="#22C55E", accent_color="#22C55E")
        self._stat_disabled = _StatCard(
            theme_manager=self.theme_manager, label=tr("plugins.disabled"),
            dot_color="#9CA3AF", accent_color="#9CA3AF")
        stat_row = QtWidgets.QHBoxLayout()
        stat_row.setSpacing(_px(12))
        for card in (self._stat_total, self._stat_outdated,
                     self._stat_enabled, self._stat_disabled):
            stat_row.addWidget(card, 1)
        layout.addLayout(stat_row)

        # ---- 3. Tab 筛选栏（全部 / Git / CNR / 本地 / 可更新 / 已禁用） + 搜索框 ----
        filter_row = QtWidgets.QHBoxLayout()
        filter_row.setSpacing(_px(12))
        # Tab：QPushButton 自绘（radio-style pill tab），选中 = accent 填充，未选中 = 透明 ghost
        self._filter_tabs = {}  # key -> btn
        tabs = [
            ("all", tr("plugins.all")),
            ("git", "Git"),
            ("cnr", "CNR"),
            ("local", tr("plugins.local")),
            ("outdated", tr("common.updates")),
            ("disabled", tr("plugins.disabled")),
        ]
        self._tab_container = QtWidgets.QWidget()
        self._tab_container.setObjectName("PluginFilterTabs")
        self._tab_container.setFixedHeight(_px(34))
        tab_l = QtWidgets.QHBoxLayout(self._tab_container)
        tab_l.setContentsMargins(_px(4), 0, _px(4), 0)
        tab_l.setSpacing(_px(4))
        self._tab_layout = tab_l
        self._current_filter = "all"
        for k, label in tabs:
            btn = QtWidgets.QPushButton(label)
            btn.setCheckable(True)
            btn.setCursor(QtCore.Qt.PointingHandCursor)
            if k == "all":
                btn.setChecked(True)
            btn.clicked.connect(lambda _c, _k=k: self._set_filter(_k))
            self._filter_tabs[k] = btn
            tab_l.addWidget(btn)
        tab_l.addStretch()
        filter_row.addWidget(self._tab_container, 3)

        # 搜索框（本地 name/description/author/version 过滤）
        self._search_edit = QtWidgets.QLineEdit()
        self._search_edit.setPlaceholderText(tr("plugins.search_names_authors_or_versions"))
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.textChanged.connect(lambda _t: QtCore.QTimer.singleShot(
            200, self._apply_filters))
        filter_row.addWidget(self._search_edit, 2)

        layout.addLayout(filter_row)

        # ---- 4. ActionBar：勾选任意项时浮现操作条；高度固定不抖动 ----
        self._action_bar = QtWidgets.QWidget()
        self._action_bar.setObjectName("PluginActionBar")
        self._action_bar.setStyleSheet(f"""
            QWidget#PluginActionBar {{
                background-color: {c['group_bg']};
                border: 1px solid {c['input_border']};
                border-radius: {_px(10)}px;
            }}
        """)
        self._action_bar.setFixedHeight(_px(46))
        ab_layout = QtWidgets.QHBoxLayout(self._action_bar)
        ab_layout.setContentsMargins(_px(14), _px(6), _px(14), _px(6))
        ab_layout.setSpacing(_px(8))
        # 未勾选：提示文字胶囊 + 占位
        self._ab_hint_label = QtWidgets.QLabel(tr("plugins.select_custom_nodes_to_show_bulk"))
        self._ab_hint_label.setStyleSheet(
            f"color: {c['label_dim']}; font: {_pt(9.5)}pt 'Microsoft YaHei UI';"
        )
        ab_label = QtWidgets.QLabel(tr("plugins.selected"))
        ab_label.setStyleSheet(
            f"color: {c['label_muted']}; font: {_pt(9.5)}pt 'Microsoft YaHei UI';"
        )
        self._ab_label = ab_label
        # 计数 badge（accent pill）
        self._ab_count_label = QtWidgets.QLabel("0")
        self._ab_count_label.setObjectName("PluginCountBadge")
        self._ab_count_label.setFixedWidth(_px(34))
        self._ab_count_label.setAlignment(QtCore.Qt.AlignCenter)
        self._ab_count_label.setStyleSheet(
            f"QFrame, QWidget, QLabel#PluginCountBadge {{ "
            f" background-color: {c['btn_primary_bg']}; color: #FFFFFF;"
            f" border-radius: {_px(8)}px;"
            f" font: bold {_pt(9)}pt 'Microsoft YaHei UI'; }}")
        # 按钮
        self.select_all_btn = QtWidgets.QPushButton(tr("common.select_all"))
        self.select_all_btn.setToolTip(
            tr("plugins.select_or_deselect_all_nodes_matching"))
        self.update_selected_btn = QtWidgets.QPushButton(tr("common.update_selected"))
        self.enable_btn = QtWidgets.QPushButton(tr("plugins.enable"))
        self.disable_btn = QtWidgets.QPushButton(tr("plugins.disable_2"))
        self.uninstall_btn = QtWidgets.QPushButton(tr("plugins.uninstall"))
        self._style_action_buttons(s)
        self.update_selected_btn.setToolTip(tr("plugins.update_selected_nodes_and_show_version"))
        self.enable_btn.setToolTip(tr("plugins.enable_selected_disabled_nodes_without_updating"))
        self.disable_btn.setToolTip(tr("plugins.disable_selected_active_nodes_and_keep"))
        self.select_all_btn.clicked.connect(self.toggle_select_all)
        self.update_selected_btn.clicked.connect(self._emit_update_selected)
        self.enable_btn.clicked.connect(
            lambda: self.enable_selected_requested.emit(self.selected_dir_names(enabled=False)))
        self.disable_btn.clicked.connect(
            lambda: self.disable_selected_requested.emit(self.selected_dir_names(enabled=True)))
        self.uninstall_btn.clicked.connect(
            lambda: self.uninstall_selected_requested.emit(self.selected_dir_names()))

        # --- 默认态：显示「勾选插件…」提示，勾选态组件隐藏 ---
        ab_layout.addWidget(self._ab_hint_label)
        ab_layout.addStretch()
        # 勾选态组件
        ab_layout.addWidget(ab_label)
        ab_label.hide()
        ab_layout.addWidget(self._ab_count_label)
        ab_layout.addWidget(self.select_all_btn)
        self.select_all_btn.hide()
        ab_layout.addSpacing(_px(14))
        for b in (self.update_selected_btn, self.enable_btn,
                  self.disable_btn, self.uninstall_btn):
            ab_layout.addWidget(b)
            b.hide()
        self._ab_active_widgets = [ab_label, self._ab_count_label, self.select_all_btn,
                                   self.update_selected_btn, self.enable_btn,
                                   self.disable_btn, self.uninstall_btn]
        self._ab_layout = ab_layout
        layout.addWidget(self._action_bar)

        # ---- 5. 表头 + 列表包进同一容器（圆角一体卡）----
        list_container = QtWidgets.QWidget()
        list_container.setObjectName("PluginListContainer")
        list_container.setStyleSheet(f"""
            QWidget#PluginListContainer {{
                background-color: {c['input_bg']};
                border: 1px solid {c['input_border']};
                border-radius: {_px(12)}px;
            }}
        """)
        lc_l = QtWidgets.QVBoxLayout(list_container)
        lc_l.setContentsMargins(0, 0, 0, 0)
        lc_l.setSpacing(0)
        self.list_widget = QtWidgets.QListWidget()
        self.list_widget.setItemDelegate(PluginItemDelegate(self.theme_manager, self.list_widget))
        self.list_header = _PluginListHeader(self.theme_manager, list_widget=self.list_widget,
                                             parent=self)
        lc_l.addWidget(self.list_header)
        self.list_widget.setStyleSheet(self._build_list_qss(c))
        lc_l.addWidget(self.list_widget)

        self.list_widget.itemChanged.connect(self._on_item_changed)
        layout.addWidget(list_container, 1)
        self._list_container = list_container
        self._root_layout = layout

        # 记住全量 plugins 原始数据，Tab/搜索过滤时不用从 controller 重新拉
        self._all_plugins_cache = []

        # DPI 尺寸清单
        self._dpi_sized_widgets = [
            (self.refresh_btn, "min_text", tr("common.refresh_list")),
            (self.search_install_btn, "min_text", tr("plugins.search_install")),
            (self.install_btn, "min_text", tr("plugins.install_from_url")),
            (self.check_updates_btn, "min_text", tr("common.check_for_updates")),
            (self.update_all_btn, "min_text", tr("common.update_all")),
            (self.update_selected_btn, "min_text", tr("common.update_selected")),
            (self.enable_btn, "min_text", tr("plugins.enable")),
            (self.disable_btn, "min_text", tr("plugins.disable_2")),
            (self.uninstall_btn, "min_text", tr("plugins.uninstall")),
        ]
        self._reapply_dpi_sizes()
        # Tab 首次样式初始化
        self._refresh_tab_styles()
        # 首次统计数字归 0
        self._refresh_stats([])


    # ---- 主题 QSS 构造（与 P0-2 update_theme 共享）----
    def _style_action_buttons(self, styles):
        if styles is None:
            return
        for button, style in (
            (self.update_selected_btn, styles.primary_button_style()),
            (self.enable_btn, styles.secondary_button_style()),
            (self.disable_btn, styles.destructive_outline_button_style()),
            (self.uninstall_btn, styles.destructive_outline_button_style()),
            (self.select_all_btn, styles.link_button_style()),
        ):
            if isinstance(style, str):
                button.setStyleSheet(style)

    def _build_title_qss(self, c):
        return (f"font: bold {self._pt(18)}pt 'Microsoft YaHei UI';"
                f" color: {c['label']};"
                f" letter-spacing: 0.2px;")

    def _build_subtitle_qss(self, c):
        return (f"color: {c['label_muted']};"
                f" font: {self._pt(9)}pt 'Microsoft YaHei UI';")

    def _build_actionbar_qss(self, c):
        return (f"QWidget#PluginActionBar {{"
                f" background-color: {c['group_bg']};"
                f" border: 1px solid {c['input_border']};"
                f" border-radius: {self._px(10)}px;"
                f"}}")

    def _build_tab_qss(self, c):
        px, pt = self._px, self._pt
        checked_bg = c.get("btn_primary_bg", "#7F56D9")
        checked_hover = c.get("btn_primary_hover", "#9E77ED")
        normal_text = c.get("label_muted", "#9CA3AF")
        hover_bg = c.get("group_bg", "rgba(0,0,0,0.2)")
        return f"""
            QWidget#PluginFilterTabs {{
                background-color: {c.get('group_bg', 'rgba(0,0,0,0.08)')};
                border: 1px solid {c.get('input_border', '#4B5563')};
                border-radius: {px(10)}px;
            }}
            QWidget#PluginFilterTabs > QPushButton {{
                background-color: transparent;
                color: {normal_text};
                border: none;
                border-radius: {px(7)}px;
                padding: {px(4)}px {px(12)}px;
                font: {pt(9.5)}pt 'Microsoft YaHei UI';
                height: {px(26)}px;
            }}
            QWidget#PluginFilterTabs > QPushButton:hover {{
                background-color: {hover_bg};
                color: {c.get('label', '#E5E7EB')};
            }}
            QWidget#PluginFilterTabs > QPushButton:checked {{
                background-color: {checked_bg};
                color: #FFFFFF;
                font-weight: bold;
            }}
            QWidget#PluginFilterTabs > QPushButton:checked:hover {{
                background-color: {checked_hover};
            }}
        """

    def _build_list_container_qss(self, c):
        return (f"QWidget#PluginListContainer {{"
                f" background-color: {c['input_bg']};"
                f" border: 1px solid {c['input_border']};"
                f" border-radius: {self._px(12)}px; }}")

    def _build_count_badge_qss(self, c):
        return (f"QLabel#PluginCountBadge {{ "
                f" background-color: {c['btn_primary_bg']}; color: #FFFFFF;"
                f" border-radius: {self._px(8)}px;"
                f" font: bold {self._pt(9)}pt 'Microsoft YaHei UI'; }}")

    def _build_search_qss(self, c):
        px, pt = self._px, self._pt
        return f"""
            QLineEdit {{
                background-color: {c['input_bg']}; color: {c['text']};
                border: 1px solid {c['input_border']};
                border-radius: {px(10)}px;
                padding: {px(7)}px {px(12)}px;
                font: {pt(9.5)}pt "Microsoft YaHei UI";
            }}
            QLineEdit:focus {{ border: 1px solid {c['btn_primary_hover']}; }}
            QLineEdit:disabled {{ color: {c['label_dim']}; }}
        """

    def _build_list_qss(self, c):
        _px, _pt = self._px, self._pt
        return f"""
            QListWidget {{
                background-color: transparent;
                color: {c['text']};
                border: none;
                padding: {_px(6)}px;
                font: {_pt(10)}pt "Microsoft YaHei UI";
                outline: none;
            }}
            QScrollBar:vertical {{
                background: transparent; width: {_px(8)}px; margin: {_px(4)}px;
                border: none; border-radius: {_px(4)}px;
            }}
            QScrollBar::handle:vertical {{
                background-color: {c['scroll_handle']};
                border-radius: {_px(4)}px; min-height: {_px(40)}px;
            }}
            QScrollBar::handle:vertical:hover {{
                background-color: {c['scroll_handle_hover']};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
        """

    def _reapply_dpi_sizes(self):
        """DPI / UI scale 变化时重算尺寸。"""
        _px = self._px
        # 根 layout 边距 & 间距
        try:
            self._root_layout.setContentsMargins(
                _px(28), _px(24), _px(28), _px(24))
        except Exception:
            pass
        try:
            self._root_layout.setSpacing(_px(16))
        except Exception:
            pass
        # Tab 容器高度 + layout margin/spacing
        try:
            self._tab_container.setFixedHeight(_px(34))
            self._tab_layout.setContentsMargins(_px(4), 0, _px(4), 0)
            self._tab_layout.setSpacing(_px(4))
        except Exception:
            pass
        # ActionBar: 固定高度 + 内部 layout margins/spacing
        try:
            self._action_bar.setFixedHeight(_px(46))
        except Exception:
            pass
        try:
            self._ab_layout.setContentsMargins(
                _px(14), _px(6), _px(14), _px(6))
        except Exception:
            pass
        try:
            self._ab_layout.setSpacing(_px(8))
        except Exception:
            pass
        # 每个按钮 minWidth：测当前文本和 "最长状态文本" 两者 sizeHint，取大的
        for w, kind, aux in getattr(self, "_dpi_sized_widgets", []):
            try:
                if kind == "min_text":
                    cur = w.text()
                    w1 = w.sizeHint().width()
                    w.setText(aux)
                    w2 = w.sizeHint().width()
                    w.setText(cur)
                    w.setMinimumWidth(max(w1, w2))
            except Exception:
                pass
        # 统计卡片自身有 theme listener 会 update_theme；这里额外保险重算 4 张卡片的数字字级
        try:
            for card in (getattr(self, "_stat_total", None),
                         getattr(self, "_stat_outdated", None),
                         getattr(self, "_stat_enabled", None),
                         getattr(self, "_stat_disabled", None)):
                if card is not None and getattr(card, "update_theme", None):
                    card.update_theme()
        except Exception:
            pass

    # ---- 主题 & DPI 变化：重取颜色 token + 重建 QSS + 重算尺寸 ----
    # 注意：BasePage.__init__ 已经 register_listener(self._on_theme_changed)，
    # 这里**不要**再次注册！否则会双监听、双次调用。
    def _on_theme_changed(self, theme_styles):
        self.update_theme(theme_styles)

    def update_theme(self, theme_styles=None):
        """BasePage 的 update_theme 只重应用基础 content_style；这里补子控件的内联 QSS。"""
        # 1. BasePage 重应用 content_style
        try:
            super().update_theme(theme_styles)
        except Exception:
            pass
        # 2. 重取颜色 token + 重建 QSS
        try:
            c = self._get_colors()
            # 标题 + 副标题
            try:
                self._title_label.setStyleSheet(self._build_title_qss(c))
            except Exception:
                pass
            try:
                self._subtitle_label.setStyleSheet(self._build_subtitle_qss(c))
            except Exception:
                pass
            # Tab 栏 QSS
            try:
                self._tab_container.setStyleSheet(self._build_tab_qss(c))
            except Exception:
                pass
            # 搜索框 QSS
            try:
                self._search_edit.setStyleSheet(self._build_search_qss(c))
            except Exception:
                pass
            # ActionBar 容器
            try:
                self._style_action_buttons(self.theme_manager.styles)
                self._action_bar.setStyleSheet(self._build_actionbar_qss(c))
            except Exception:
                pass
            # ActionBar 内标签：hint/已选中/计数 badge
            try:
                self._ab_hint_label.setStyleSheet(
                    f"color: {c['label_dim']};"
                    f" font: {self._pt(9.5)}pt 'Microsoft YaHei UI';")
            except Exception:
                pass
            try:
                self._ab_label.setStyleSheet(
                    f"color: {c['label_muted']};"
                    f" font: {self._pt(9.5)}pt 'Microsoft YaHei UI';")
            except Exception:
                pass
            try:
                self._ab_count_label.setStyleSheet(self._build_count_badge_qss(c))
            except Exception:
                pass
            # List 容器 + list widget QSS
            try:
                self._list_container.setStyleSheet(self._build_list_container_qss(c))
            except Exception:
                pass
            try:
                self.list_widget.setStyleSheet(self._build_list_qss(c))
            except Exception:
                pass
            # 3. DPI 尺寸重算（margin/spacing/高度/按钮 minWidth）
            self._reapply_dpi_sizes()
            # 4. Tab 再刷一次样式（因为颜色 token 变了）
            self._refresh_tab_styles()
            # 5. 通知子 delegate / 子控件各自 update_theme
            try:
                dlg = self.list_widget.itemDelegate()
                upd = getattr(dlg, "update_theme", None)
                if callable(upd):
                    upd(theme_styles)
            except Exception:
                pass
            try:
                self.list_header.update_theme(theme_styles)
            except Exception:
                pass
        except Exception:
            pass

    # ---- Tab/搜索/统计 helper ----
    def _refresh_tab_styles(self):
        """Tab 按钮 QSS 统一由容器级 QWidget#PluginFilterTabs > QPushButton 覆盖，
        这里只做保险：非 focus/hover/checked 状态下确保按钮无边框与统一高度。
        _build_tab_qss 已在 update_theme/init 期应用。"""
        try:
            c = self._get_colors()
            self._tab_container.setStyleSheet(self._build_tab_qss(c))
        except Exception:
            pass

    def _refresh_stats(self, plugins=None):
        """刷新 4 张状态卡数字：总数/可更新/已启用/已禁用。
        plugins 不传则从 self._all_plugins_cache 取（兼容 populate 前后）。"""
        ps = list(plugins) if plugins is not None else list(
            getattr(self, "_all_plugins_cache", []))
        total = len(ps)
        outdated = sum(1 for p in ps if p.get("_outdated", False))
        enabled = sum(1 for p in ps if p.get("enabled", True))
        disabled = total - enabled
        # 若 mark_outdated 已经给 list 打过标记，优先用那边的 _outdated_dir_names（
        # populate 之后 mark_outdated 之前，plugins._outdated 会是 False；
        # mark_outdated 后会再次调用 _refresh_stats 同步）
        if getattr(self, "_outdated_dir_names", None):
            try:
                dir_names = {p.get("dir_name", p.get("name", "")) for p in ps}
                outdated = len(self._outdated_dir_names & dir_names)
            except Exception:
                pass
        try:
            self._stat_total.set_value(total)
            self._stat_outdated.set_value(outdated)
            self._stat_enabled.set_value(enabled)
            self._stat_disabled.set_value(disabled)
        except Exception:
            pass

    def _set_filter(self, key: str):
        """点击 Tab → 切换当前过滤器，取消其它 Tab 的 checked 状态，重跑过滤。"""
        self._current_filter = key
        # 单选项互斥：当前项 checked=True，其余 False（避免点"已检查"项自己把自己取消）
        for k, btn in getattr(self, "_filter_tabs", {}).items():
            try:
                btn.setChecked(k == key)
            except Exception:
                pass
        self._apply_filters()

    def _apply_filters(self):
        """综合当前 Tab + 搜索框关键字，从 _all_plugins_cache 过滤出最终列表并渲染。
        populate() 把全量数据塞进 _all_plugins_cache，之后所有过滤都走本地。"""
        try:
            cache = list(getattr(self, "_all_plugins_cache", []))
        except Exception:
            cache = []
        kw = ""
        try:
            kw = (getattr(self, "_search_edit", None).text()
                  if getattr(self, "_search_edit", None) else "").strip().lower()
        except Exception:
            kw = ""
        flt = getattr(self, "_current_filter", "all")

        # 1) Tab 过滤
        if flt != "all":
            if flt in ("git", "cnr", "local"):
                cache = [p for p in cache if (p.get("kind") or "").lower() == flt]
            elif flt == "outdated":
                # _outdated_dir_names 是 mark_outdated 设置的；若无 mark_outdated，
                # 则 fallback 到 plugin dict 里的 _outdated 字段（populate 时回填）
                od = getattr(self, "_outdated_dir_names", None) or set()
                cache = [
                    p for p in cache
                    if p.get("dir_name", p.get("name", "")) in od
                    or p.get("_outdated", False)
                ]
            elif flt == "disabled":
                cache = [p for p in cache if not p.get("enabled", True)]
        # 2) 关键字过滤（name/author/version/description/id/git url 四个维度）
        if kw:
            def _hit(p):
                if kw in (p.get("name") or "").lower():
                    return True
                if kw in (p.get("author") or "").lower():
                    return True
                if kw in (p.get("version") or "").lower():
                    return True
                if kw in (p.get("description") or "").lower():
                    return True
                if kw in (p.get("id") or "").lower():
                    return True
                if kw in (p.get("remote_url") or "").lower():
                    return True
                return False
            cache = [p for p in cache if _hit(p)]
        # 3) 渲染。注意：list_widget 要的是 item + UserRole，
        # 这就是 populate 的后半段，直接抽成 _render_items 共用，但为了不引入太多结构改动，
        # 这里内联逻辑与 populate 保持等价（除了不清空 outdated 标记，因为是过滤不是刷新）
        self._render_from_list(cache, preserve_outdated=True)
        self._refresh_action_bar()

    def _render_from_list(self, plugins, preserve_outdated=False):
        """把 plugins 画进 list_widget。
        - preserve_outdated=False（populate 路径）：清空列表 + 清 old item 的 _OUTDATED_ROLE
        - preserve_outdated=True（_apply_filters 路径）：保留 _outdated_dir_names 与每个 item
          插回后根据 dir_name 是否在里面还原 mark_outdated 标志。
        """
        lw = self.list_widget
        if not preserve_outdated:
            lw.clear()
        else:
            # 先摘出所有 item，再按新 filtered 顺序插回，保留原 item 对象上的 _OUTDATED_ROLE / CheckState
            n_total = lw.count()
            existing = {}
            for _i in range(n_total):
                it = lw.takeItem(0)
                try:
                    dn = it.data(QtCore.Qt.UserRole + 1)
                    if dn:
                        existing[str(dn)] = it
                except Exception:
                    pass

        for p in plugins:
            name = p.get("name", "?")
            dir_name = p.get("dir_name", name)
            enabled = p.get("enabled", True)
            is_git = p.get("is_git", False)
            # 保留原 item（若存在）的勾选/过时状态
            item = None
            if preserve_outdated:
                item = existing.get(str(dir_name))
            if item is None:
                display = name if enabled else tr("common.disabled_2", name=name)
                item = QtWidgets.QListWidgetItem(display)
                item.setData(QtCore.Qt.UserRole, p)
                item.setData(QtCore.Qt.UserRole + 1, dir_name)
                item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
                # 勾选状态从 cache 回填（1340 附近是新建 item 分支）——全选后切 Tab
                # 再切回来，勾选不该丢。没记录过（_sel 为 None）才默认 Unchecked。
                _sel = p.get("_sel")
                item.setCheckState(
                    QtCore.Qt.Checked if _sel is True else QtCore.Qt.Unchecked)
                # tooltip
                tip_lines = [f"{name}"]
                if not enabled:
                    tip_lines.append(tr("plugins.status_disabled"))
                if is_git:
                    ver = (p.get("version") or "")[:12]
                    remote = p.get("remote_url") or ""
                    tip_lines.append(tr("pip.version", version=ver or tr("plugins.unknown")))
                    tip_lines.append(tr("plugins.source", value1=remote or tr("plugins.unknown")))
                else:
                    tip_lines.append(tr("plugins.no_git_updates_for_cnr_or"))
                item.setToolTip("\n".join(tip_lines))
                if not enabled:
                    item.setForeground(QtGui.QBrush(QtGui.QColor(
                        self.theme_manager.colors.get("label_dim", "#9CA3AF"))))
                # mark_outdated 写的三个 role：若 plugin dict 里有 _outdated/_remote_date/_checked，
                # 回填到 item（过滤场景，mark_outdated 已经给老 item 写过但现在是新的 item）
                if p.get("_outdated"):
                    item.setData(_OUTDATED_ROLE, True)
                if p.get("_checked") is not None:
                    item.setData(_CHECKED_ROLE, bool(p["_checked"]))
                if p.get("_remote_date"):
                    item.setData(_REMOTE_DATE_ROLE, p["_remote_date"])
            lw.addItem(item)

        # 如果是 filter 场景且全局 mark_outdated 过，同步插回的 item 的三个 role 标记
        # （上面只从 plugin dict 回填，对 mark_outdated 后再 filter 的情况需要从
        #  _outdated_dir_names 比对再写一次 item.data，因为 delegate 只看 item.data）
        #
        # 更新后的增量刷新（preserve_outdated=True）必须**双向**同步：既把仍在
        # _outdated_dir_names 里的写 True，也把已被摘掉的（本次更新成功的）写回
        # False。原先只写 True，导致已更新插件的 🔄 标记留在 item 上（delegate 只看
        # item.data），用户看到「更新完了还是显示可更新」且列表还留在「可更新」区。
        if preserve_outdated:
            try:
                od = getattr(self, "_outdated_dir_names", None) or set()
                dates = getattr(self, "_outdated_remote_dates", None) or {}
                for i in range(lw.count()):
                    it = lw.item(i)
                    dn = it.data(QtCore.Qt.UserRole + 1)
                    is_od = str(dn) in od
                    it.setData(_OUTDATED_ROLE, is_od)
                    it.setData(_CHECKED_ROLE, True)
                    # 「检查中」是页面级临时状态，检查期间刷新列表也要保持
                    it.setData(_CHECKING_ROLE,
                               bool(getattr(self, "_checking", False)))
                    # 远端日期整表回填（含已更新的那些）：更新后刷新不该把「远端日期」
                    # 列清空——那正是用户看到的「更新完全是 —」。
                    it.setData(_REMOTE_DATE_ROLE, dates.get(dn, ""))
            except Exception:
                pass
            # 重排：可更新插件置顶只在 mark_outdated 做过一次，这里按 plugin 顺序
            # 重建后置顶就丢了（mark_outdated → 切可更新 Tab → 回全部 Tab，可更新
            # 插件散回原位，用户在列表顶部只看到一片「检查中/—」）。补一次重排恢复。
            try:
                self._reorder_outdated_first()
            except Exception:
                pass

    def _on_item_changed(self, item):
        """勾选框变化 → 记进 _all_plugins_cache（_sel）+ 刷新操作栏。

        cache 里的 _sel 让勾选状态跨 Tab 筛选 / 搜索保留：全选一批后切去别的 Tab
        再切回来，勾选还在（_render_from_list 建新 item 时据此回填 CheckState）。
        """
        try:
            dn = str(item.data(QtCore.Qt.UserRole + 1) or "")
            if dn:
                for p in getattr(self, "_all_plugins_cache", []):
                    if str(p.get("dir_name") or "") == dn:
                        p["_sel"] = (item.checkState() == QtCore.Qt.Checked)
                        break
        except Exception:
            pass
        self._refresh_action_bar()

    def _refresh_action_bar(self):
        """勾选状态变化 → 切换 ActionBar 内容（提示文字 ↔ 操作按钮），ActionBar 本身始终占位。

        关键：ActionBar 高度固定不变（44px），只切换内部组件显隐，杜绝勾选导致表格抖动。

        「全选」按钮两种状态都显示（其他批量按钮只在有勾选时显示）——它是唯一的
        入口，没有勾选时用户点不到就永远无法全选。按钮文案随勾选情况翻转成
        「全选 / 取消全选」。
        """
        selected = list(self._checked_plugins())
        n = len(selected)
        self.enable_btn.setEnabled(any(not enabled for _, enabled in selected))
        self.disable_btn.setEnabled(any(enabled for _, enabled in selected))
        self._ab_count_label.setText(str(n))
        total = self.list_widget.count()
        if n > 0:
            self._ab_hint_label.hide()
            for w in self._ab_active_widgets:
                w.show()
        else:
            self._ab_hint_label.show()
            for w in self._ab_active_widgets:
                w.hide()
        # 全选按钮常驻（有列表就可见），文案跟随「是否已全选」
        if total > 0:
            self.select_all_btn.show()
            self.select_all_btn.setText(tr("plugins.deselect_all") if n >= total else tr("common.select_all"))
        else:
            self.select_all_btn.hide()

    def _emit_update_selected(self):
        self.update_selected_requested.emit(self.selected_dir_names())

    def populate(self, plugins, preserve_outdated=False):
        """用 PluginService.list_installed() 的结果填充列表。每项可勾选。

        显示规则与原版保持一致（兼容旧测试）：
        - item 文本 = 纯 name（禁用项加「（已禁用）」）
        - git 插件 tooltip 显示版本/来源
        - 全量重填后，把 plugins 缓存到 self._all_plugins_cache（便于 Tab/搜索过滤）
        - mark_outdated 标记默认清空（和旧行为一致）

        preserve_outdated=True（更新后的增量刷新）：保留上次「检查更新」的 🔄 标记
        和 remote_date，只把 caller 传入的 done_names（本次已成功更新的插件）从
        outdated 集合里摘掉。不这样的话，用户更新完插件就得重新点一次「检查更新」
        才能看到剩下哪些还落后（issue #107 后的体验问题）。
        """
        plugins = list(plugins)
        if preserve_outdated:
            self._outdated_dir_names = {
                dn for dn in self._outdated_dir_names
                if dn not in (self._preserve_drop or set())
            }
        else:
            self._outdated_dir_names = set()
        # 把上一次的勾选状态（_sel）按 dir_name 继承过来：list_installed 返回的是
        # 全新 dict 不带 _sel，直接换 cache 会让「全选 → 更新 → 勾选全丢」。
        prev_sel = {}
        for p in getattr(self, "_all_plugins_cache", []) or []:
            dn = str(p.get("dir_name") or "")
            if dn and p.get("_sel") is not None:
                prev_sel[dn] = bool(p.get("_sel"))
        self._all_plugins_cache = list(plugins)
        # 清掉上次 filter 塞进去的 _outdated/_checked/_remote_date 残留，重新 populate 就是干净新列表
        for p in self._all_plugins_cache:
            for k in ("_outdated", "_checked", "_remote_date"):
                if k in p:
                    try:
                        del p[k]
                    except Exception:
                        p[k] = False if k == "_outdated" else ""
        for p in self._all_plugins_cache:
            dn = str(p.get("dir_name") or "")
            if dn in prev_sel:
                p["_sel"] = prev_sel[dn]
        # 重新扫描后不可复用旧行的 UserRole 和提示文字。勾选已按目录回填，
        # 仅在切筛选条件、数据未变时才复用旧行。
        if preserve_outdated:
            self.list_widget.clear()
        self._render_from_list(plugins, preserve_outdated=preserve_outdated)
        # 首次 populate 后重刷统计 & 重置 Tab/搜索
        self._refresh_stats(plugins)
        # 列表重建后 checkbox 全 unchecked（批量替换不触发 itemChanged），
        # 必须重刷 ActionBar 计数 badge + 按钮显隐，否则 badge 残留旧数字。
        self._refresh_action_bar()
        # Tab/搜索只在**全量**刷新（刷新列表 / 首次进入）时重置。更新后的增量刷新
        # （preserve_outdated=True）保持用户所在的 Tab 和搜索词——用户正是在
        # 「可更新」Tab 里选插件更新的，刷完被踢回「全部」既突兀，又看不到
        # repopulate_preserving_outdated 特意保留的「还剩哪些落后」（2026-10-04 反馈）。
        if preserve_outdated:
            return
        try:
            if getattr(self, "_current_filter", None) != "all":
                self._set_filter("all")
        except Exception:
            pass
        try:
            if getattr(self, "_search_edit", None):
                self._search_edit.blockSignals(True)
                self._search_edit.setText("")
                self._search_edit.blockSignals(False)
        except Exception:
            pass

    def repopulate_preserving_outdated(self, plugins, done_names=None, force_hint=None):
        """更新若干插件后刷新列表：保留上次「检查更新」的结果，只摘掉已更新的。

        done_names：本次成功更新的 dir_name 集合（从 🔄 标记里移除）。其余落后插件
        继续显示 🔄——用户更新完不必再点一次「检查更新」才知道还剩哪些（issue #107
        后的体验问题）。没有做过检查（_outdated_dir_names 为空）时退化成普通 populate。

        实现要点：先算出「摘掉已更新后的剩余集合」，再走 populate(preserve) 重建 item，
        最后**复用 mark_outdated 重新应用完整标记**（双向写 role / 改文本 / 刷统计 /
        重排置顶）。不能只依赖 _render_from_list 的回填——它只写 True 不写 False，
        且不做重排，会让已更新的插件继续挂在「可更新」区（实测复现过）。
        """
        if not self._outdated_dir_names and not force_hint:
            self._preserve_drop = set()
            self.populate(plugins)
            return
        done = {str(d) for d in (done_names or set())}
        # 摘掉本次更新成功的（已经最新了），其余继续标记为可更新
        base_set = set(self._outdated_dir_names) | {str(d) for d in (force_hint or [])}
        remaining = {dn for dn in base_set if dn not in done}
        # 已被卸载/重装换名的 dir_name 不该继续挂标记（列表里已不存在，标记是幽灵）
        live = {str(p.get("dir_name") or p.get("name") or "") for p in (plugins or [])}
        remaining = {dn for dn in remaining if dn in live}
        self._preserve_drop = done
        dates = dict(self._outdated_remote_dates or {})
        self.populate(plugins, preserve_outdated=True)
        # 复用 mark_outdated 完整重应用：双向同步 role/文本/统计 + 可更新置顶重排
        self.mark_outdated(remaining, dates)
        self._preserve_drop = set()

    def set_checking(self, checking: bool):
        """切换「正在检查更新」状态：True = 检查进行中，False = 结束（无论成败）。

        只改 _CHECKING_ROLE，不动 _OUTDATED_ROLE —— 检查期间的旧标记（上一轮结果）
        保留在 item 上，检查完成后 mark_outdated 会覆盖。delegate 里 checking 优先级
        最高，所以用户看到的是「检查中…」而不是过期的「无更新」。
        """
        self._checking = bool(checking)
        for i in range(self.list_widget.count()):
            self.list_widget.item(i).setData(_CHECKING_ROLE, bool(checking))
        try:
            self.list_widget.viewport().update()
        except Exception:
            pass

    def mark_outdated(self, dir_names, remote_dates=None):
        """controller 通过 outdated_reported 推回 → 标记对应项并重排（可更新置顶）。

        新增：同步把 _outdated/_checked/_remote_date 写回 self._all_plugins_cache，
        这样 filter 切换 Tab 时，item 上的过时标志不会丢（_render_from_list 在 filter 模式下会
        从 plugin dict 回填 UserRole）。

        出结果即退出「检查中」：除了逐 item 清 _CHECKING_ROLE，还必须复位页面级
        self._checking——_render_from_list（切 Tab/搜索的重渲染）用它回填 item 的
        _CHECKING_ROLE。原先只清 item 不清标志，一旦调用方漏调 set_checking(False)
        （qt_app on_done 曾因 NameError 漏调），切一次 Tab 全列表就永久卡「检查中」。
        复位收敛到这里，标志的生命周期就不再依赖每个调用方记得关。
        """
        self._checking = False
        self._outdated_dir_names = {str(d) for d in dir_names}
        remote_dates = remote_dates or {}
        # 存一份供 preserve_outdated 刷新复用（更新后局部刷新时不重新查远端日期）
        self._outdated_remote_dates = dict(remote_dates)
        # 先同步回 _all_plugins_cache
        dn_to_plugin = {}
        for p in getattr(self, "_all_plugins_cache", []):
            dn = str(p.get("dir_name") or p.get("name") or "")
            if dn:
                dn_to_plugin[dn] = p
        for dn, p in dn_to_plugin.items():
            is_od = dn in self._outdated_dir_names
            p["_outdated"] = is_od
            p["_checked"] = True
            # 远端日期对整表保留（不再只给 outdated）：delegate 对 outdated 用强调色、
            # 其余用弱化色，一眼能看出「哪些落后」+「各插件远端停在哪天」。
            p["_remote_date"] = remote_dates.get(dn, "")
        # 再更新 list widget 上每个 item 的三个 role + text
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            dir_name = item.data(QtCore.Qt.UserRole + 1)
            is_outdated = str(dir_name) in self._outdated_dir_names
            item.setData(_OUTDATED_ROLE, is_outdated)
            item.setData(_CHECKED_ROLE, True)
            # 检查已出结果 → 无论调用方是否显式 set_checking(False)，这里都清掉
            item.setData(_CHECKING_ROLE, False)
            item.setData(_REMOTE_DATE_ROLE, remote_dates.get(dir_name, ""))
            if is_outdated:
                accent = self.theme_manager.colors.get("btn_primary_bg", "#6366F1")
                base = item.data(QtCore.Qt.UserRole) or {}
                name = base.get("name", item.text())
                enabled = base.get("enabled", True)
                display = name if enabled else tr("common.disabled_2", name=name)
                item.setText(tr("plugins.update_available", display=display))
                item.setForeground(QtGui.QBrush(QtGui.QColor(accent)))
            else:
                # 增量刷新场景：上次标过时文本带「🔄 … [可更新]」，这次已更新完成 →
                # 必须还原成普通文本，否则文本和 role 不一致（role 已 False 但仍显示
                # 「可更新」）。全量检查时这里也安全（初始文本本就是普通名）。
                base = item.data(QtCore.Qt.UserRole) or {}
                name = base.get("name", "")
                enabled = base.get("enabled", True)
                if name:
                    item.setText(name if enabled else tr("common.disabled_2", name=name))
                item.setForeground(QtGui.QBrush(QtGui.QColor(
                    self.theme_manager.colors.get("label", "#E5E7EB"))))
        # 刷新状态卡「可更新」数字
        self._refresh_stats()
        # 重排：outdated 项移到顶部
        self._reorder_outdated_first()

    def _reorder_outdated_first(self):
        """把 outdated 项移到列表顶部，其余按原顺序跟在后面。

        P2-4 meta-review：强制用 [takeItem(0) for _ in range(n)] 从头摘干净，
        再按新序逐个 addItem。**绝对不用 list_widget.clear()**（clear 会释放
        item 对象，与 QListWidgetItem 外部引用或测试 fixture 冲突时直接崩溃）。
        摘出过程 row 单调不变，避免边走边删导致 row 错位。
        """
        lw = self.list_widget
        n = lw.count()
        if not self._outdated_dir_names or n < 2:
            return
        # 先确定每个 item 的新位置（在原始引用还能定位时先拿）
        outdated_items = []
        other_items = []
        for i in range(n):
            item = lw.item(i)
            dn = item.data(QtCore.Qt.UserRole + 1)
            (outdated_items if dn in self._outdated_dir_names else other_items).append(item)
        if not outdated_items or len(outdated_items) == n:
            return
        # 从头连续摘出：takeItem(0) 执行 n 次，稳定清空列表但不释放 items
        _ = [lw.takeItem(0) for _ in range(n)]
        # 按新顺序逐个插回（先 outdated 再 other，各自保留原相对顺序）
        for item in outdated_items:
            lw.addItem(item)
        for item in other_items:
            lw.addItem(item)

    def plugin_names(self):
        """返回所有项的纯 name（向后兼容旧测试）。"""
        return [self._item_name(self.list_widget.item(i)) for i in range(self.list_widget.count())]

    def _item_name(self, item):
        """从 item 取展示用的纯 name（剥掉 🔄 前缀和状态后缀）。"""
        p = item.data(QtCore.Qt.UserRole) or {}
        return p.get("name", item.text())

    def selected_names(self):
        """返回当前勾选项的纯 name 列表（向后兼容）。"""
        names = []
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item.checkState() == QtCore.Qt.Checked:
                names.append(self._item_name(item))
        return names

    def _checked_plugins(self):
        """仅取当前可见的勾选行，保留操作所需的原目录名。"""
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item.checkState() == QtCore.Qt.Checked:
                dn = item.data(QtCore.Qt.UserRole + 1)
                if dn is None:
                    dn = self._item_name(item)
                plugin = item.data(QtCore.Qt.UserRole) or {}
                yield str(dn), bool(plugin.get("enabled", True))

    def selected_dir_names(self, *, enabled=None):
        return [dn for dn, active in self._checked_plugins()
                if enabled is None or active == enabled]

    def toggle_select_all(self):
        """全选 / 取消全选当前列表里的所有插件。

        作用于**当前可见列表**（受 Tab 筛选与搜索框影响），不是所有已装插件——用户
        在「可更新」Tab 点全选，预期是把这批要更新的全勾上，而不是把 60 个插件
        全选出来接着误点卸载。

        文案随状态翻转：全选 → 「取消全选」，全选或取消后都叫全选。
        勾选状态同步回 _all_plugins_cache，切 Tab 时不丢（与 _CHECKED_ROLE 同源）。
        """
        total = self.list_widget.count()
        if total == 0:
            return
        all_checked = all(
            self.list_widget.item(i).checkState() == QtCore.Qt.Checked
            for i in range(total))
        target = QtCore.Qt.Unchecked if all_checked else QtCore.Qt.Checked
        # 屏蔽信号：批量 setCheckState 逐个触发 itemChanged → _refresh_action_bar
        # 被调 N 次，计数/按钮显隐反复闪。
        self.list_widget.blockSignals(True)
        try:
            for i in range(total):
                self.list_widget.item(i).setCheckState(target)
        finally:
            self.list_widget.blockSignals(False)
        # 回写 cache（filter 切 Tab 时靠 _sel 恢复勾选）
        live = {str(self.list_widget.item(i).data(QtCore.Qt.UserRole + 1) or "")
                for i in range(total)}
        for p in getattr(self, "_all_plugins_cache", []):
            dn = str(p.get("dir_name") or "")
            if dn in live:
                p["_sel"] = (target == QtCore.Qt.Checked)
        self._refresh_action_bar()


class PluginController:
    """把 PluginsPage 的信号编排到 PluginService（可单测）。

    依赖注入：run_in_background(fn) 把 fn 丢到工作线程；post_to_ui(fn) 把 fn
    派回 UI 线程。qt_app 侧注入真实现（QThread + signal），测试注入同步替身。
    页面信号→服务调用→更新后刷新 的编排都在这里，故不依赖 qt_app、可 offscreen 测。

    disable/enable/uninstall 的 service 方法接收**单个** target（不是 list），
    这里在 _*_work 里循环逐个调用，与 service 既定 _lifecycle 契约一致。
    """

    def __init__(self, page, plugin_service, run_in_background, post_to_ui, sync_deps=None,
                 get_root=None):
        self.page = page
        self.svc = plugin_service
        self._run_in_background = run_in_background
        self._post_to_ui = post_to_ui
        # 强制更新后复用普通更新的「同步依赖库」流程；qt_app 注入（按 auto_update_deps_var
        # 网关调 update_service.sync_requirements_files）。None 则跳过。
        self._sync_deps = sync_deps
        # 最近一次失败的「原始输出详情」（cm-cli 的 stdout/stderr 尾部，含 traceback）。
        # issue #111：失败弹窗原本只有一句「cm-cli update 退出码 1」，看不到原因。
        # 每次操作开始时清空，失败时写入，由 qt_app 读走弹「带详情」对话框。
        self._last_error_detail = ""
        self._get_root = get_root
        self._root = None
        self._loader = self._create_loader(None) if get_root is None else None
        if get_root is not None:
            page.set_root_available(False)
        page.set_loader(self.load_plugins)
        page.refresh_requested.connect(self._on_refresh)
        page.update_all_requested.connect(self._on_update_all)
        page.update_selected_requested.connect(self._on_update_selected)
        page.disable_selected_requested.connect(self._on_disable_selected)
        page.enable_selected_requested.connect(self._on_enable_selected)
        page.check_updates_requested.connect(self._on_check_updates)

    def _create_loader(self, root, after_load=None):
        from ui_qt.background_loader import BackgroundLoader

        def scan(_report):
            if self._get_root is not None and self._get_root() != root:
                return []
            return self.svc.list_installed()

        def publish(plugins):
            if self._loader is loader and (self._get_root is None or self._get_root() == root):
                self.page.populate(plugins)

        def update_loading(loading):
            nonlocal after_load
            if self._loader is loader:
                self.page.set_loading_state(loading)
            # BackgroundLoader 先派发列表，再结束加载。扫描失败或环境切换也要关闭进度框。
            if not loading and after_load is not None:
                done, after_load = after_load, None
                done()

        loader = BackgroundLoader(
            load_fn=scan,
            on_loaded=publish,
            run_in_background=self._run_in_background,
            post_to_ui=self._post_to_ui,
            on_state_change=update_loading,
        )
        return loader

    def load_plugins(self, force=False, *, after_load=None):
        if self._get_root is not None:
            root = self._get_root()
            if root != self._root:
                self._root = root
                self._loader = self._create_loader(root) if root is not None else None
                self.page.populate([])
            self.page.set_root_available(root is not None)
        if after_load is not None:
            if self._loader is None:
                after_load()
                return
            # 安装前的扫描可能尚未结束。换新 loader，避免 load() 防重入吞掉刷新，
            # 同时由 publish 的身份检查丢弃迟到的旧列表。
            self._loader = self._create_loader(self._root, after_load)
        if self._loader is not None:
            if force:
                self._loader.load()
            else:
                self._loader.load_if_not_loaded()

    def _on_refresh(self):
        self.load_plugins(force=True)

    # ---- 失败详情（issue #111）----
    def last_error_detail(self) -> str:
        """最近一次插件操作失败的原始输出详情（cm-cli 输出尾部，含 traceback）。

        空串 = 上次操作没有可展示的详情（成功 / 服务层没带 error_detail）。
        """
        return self._last_error_detail or ""

    def _clear_error_detail(self):
        """新操作开始时清掉上一次的详情，避免旧详情挂到新失败上。"""
        self._last_error_detail = ""

    def _capture_error_detail(self, res):
        """从 service 返回值里取 error_detail 存起来（非 dict / 无字段时忽略）。"""
        if not isinstance(res, dict):
            return
        detail = res.get("error_detail")
        if detail:
            self._last_error_detail = str(detail)

    def _on_update_all(self):
        self._run_in_background(self._update_all_work)

    def _versions_before(self, names=None):
        try:
            return self.svc.snapshot_versions(names)
        except Exception:
            logger.warning("读取插件更新前版本失败", exc_info=True)
            return {}

    @staticmethod
    def _version_report(before, plugins, *, restart_hint=True):
        """版本号优先。Nightly 的版本号可能没变，此时比较实际提交。"""
        if not isinstance(before, dict) or not before:
            return ""
        after = {p["dir_name"]: p for p in (plugins or [])}
        changes = []
        unchanged = []
        unknown = []
        for name, (old, old_head) in before.items():
            row = after.get(name, {})
            new = row.get("version")
            head = row.get("git_revision")
            if old and new and old != new:
                changes.append(f"{name}  {old} → {new}")
            elif old_head and head and old_head != head:
                changes.append(f"{name}  {new or ''}\nGit {old_head} → {head}")
            elif old and old == new and (not row.get("is_git") or (old_head and head)):
                unchanged.append(tr("plugins.unchanged", name=name, new=new))
            else:
                unknown.append(tr("plugins.version_change_unverified", name=name))
        lines = changes + unchanged + unknown
        if not lines:
            return ""
        logger.info("插件更新版本核对：%s", "；".join(lines))
        hint = tr("plugins.restart_comfyui_to_apply") if changes and restart_hint else ""
        if len(lines) == 1:
            return lines[0] + hint
        summary = tr("plugins.changed_unchanged", value1=len(changes), value3=len(unchanged))
        if unknown:
            summary += tr("plugins.unverified", value1=len(unknown))
        if len(changes) > 3:
            summary += tr("plugins.full_list_in_the_launcher_log")
        return "\n".join([summary, *changes[:3]]) + hint

    def _check_update_result(self, res, names, action, on_retry):
        """统一普通更新的复查、错误详情和强制重试范围。"""
        error = res.get("error") if isinstance(res, dict) else None
        skipped = res.get("skipped") if error else None
        if error and not skipped:
            # 进程失败，无法逐项判断，保留全部更新标记。
            self._capture_error_detail(res)
            return False, list(names), list(names), tr("common.failed_2", action=action, error=error)

        # 个别插件被跳过时，同批其他插件可能已成功。只重试确实仍落后的目录。
        pending = self.svc.outdated_plugins(names)
        if skipped:
            # update all 的结果使用 Manager ID，可能与目录名大小写不同。
            by_id = {n.casefold(): n for n in names}
            missed = {by_id.get(n.casefold(), n) for n in skipped}
            if not missed.issubset(pending):
                self._capture_error_detail(res)
                failed = [n for n in names if n in missed or n in pending]
                return False, failed, list(pending), tr("common.failed_2", action=action, error=error)
        if pending:
            if on_retry is None:
                self._post_to_ui(lambda f=list(pending): self.page.force_update_suggested.emit(f))
            msg = tr("plugins.standard_update_finished_nodes_need_a", value1=len(pending))
        else:
            msg = tr("plugins.node_updates_finished_file_changes_take")
        return True, pending, None, msg

    def run_update_all(self, on_status=None, on_done=None, on_progress=None, on_retry=None):
        """qt_app 触发：带进度回调的「更新全部」。

        on_status(str)/on_done(success, message) 派回 UI 线程。
        on_retry(names, other_count) 可接手仍落后的插件，此时不调用 on_done。
        on_progress(done, total, name)：cm-cli 逐插件进度（流式解析，见
        plugin_service._cmcli_update_progress），派回 UI 线程驱动 k/N 进度条。"""
        def work():
            failed = []
            all_names = []
            force_hint = None  # 失败兜底：把这些插件标为可更新
            self._clear_error_detail()
            try:
                if on_status:
                    self._post_to_ui(lambda: on_status(tr("plugins.updating_all_nodes_and_repairing_pip")))
                before = self._versions_before()
                # 同 run_update_selected：必须看返回值，失败不能报「更新完成」
                if on_progress is not None:
                    def svc_progress(done, total, name):
                        self._post_to_ui(lambda d=done, t=total, n=name: on_progress(d, t, n))
                    res = self.svc.update_all(on_progress=svc_progress)
                else:
                    res = self.svc.update_all()
                # P1-4 meta-review：update_selected 会再跑 outdated_plugins 检测 cm-cli 没更新的
                # 插件（脏树/冲突）并发 force_update_suggested；update_all 缺这一步，漏网
                # 插件永远不被提出来。现在对齐 selected 的行为。
                names = [p["dir_name"] for p in self.svc.list_installed()]
                all_names = list(names)
                # B4 CR：P1-3 TTL 缓存并不覆盖这里的 list_installed —— update_all() 内部
                # 已经整表 evict 过缓存（必须的，HEAD 动了），所以 list_installed() 是全量
                # cache miss，照常跑 ~150 个 git 进程；最终 populate() 吃到这次的热缓存，
                # 实际净增量 +~100 git 子进程，可接受但不是 0。注释别误导后来者。
                ok, failed, force_hint, msg = self._check_update_result(
                    res, names, tr("common.update_all"), on_retry)
            except Exception as e:
                ok = False
                all_names = []
                msg = tr("plugins.update_all_failed", e=e)
            finally:
                # 更新全部 = 全部都算已处理，failed（仍落后）保留 🔄 标记，
                # 其余摘掉——用户更新完不用再点「检查更新」才知道还剩哪些。
                # 先刷列表再报完成（见 run_update_selected 同款注释）。
                def _finish(plugins=None):
                    if ok and failed and on_retry is not None:
                        on_retry(list(failed), len(set(all_names) - set(failed)))
                        return
                    if on_done:
                        report = self._version_report(before, plugins) if ok and not failed else ""
                        # 兼容旧 on_done() 零参数 / 新 on_done(ok, message) 两参数签名。
                        def _safe_on_done(o=bool(ok), m=report or msg):
                            try:
                                on_done(o, m)
                            except TypeError:
                                try:
                                    on_done()
                                except Exception:
                                    pass
                            except Exception:
                                pass
                        try:
                            _safe_on_done()
                        except Exception:
                            pass

                self._populate_preserving_outdated(
                    set(all_names) - set(failed), before_done=_finish,
                    force_hint=force_hint)
        self._run_in_background(work)

    def _update_all_work(self):
        self.svc.update_all()
        # P1-4 meta-review：页面内「更新全部」按钮也做二次检测（与 run_update_all 同模式），
        # 脏树/冲突的插件被提出来，用户能直接看到「有 N 个需要强制更新」提示。
        plugins_list = None
        names = []
        failed = []
        try:
            plugins_list = self.svc.list_installed()
            names = [p["dir_name"] for p in plugins_list]
            failed = self.svc.outdated_plugins(names)
            if failed:
                self._post_to_ui(lambda f=list(failed): self.page.force_update_suggested.emit(f))
        except Exception:
            pass
        # 刷新列表：二次检测已经拿到过最新 plugins_list，直接用它重建，
        # 避免 loader.load() 再调一次 svc.list_installed（P1-4 新二次检测导致双重调用）。
        # 用 repopulate_preserving_outdated：已更新的摘掉 🔄、仍落后的（failed）保留，
        # 用户更新完不必重新点「检查更新」（issue #107 体验问题）。
        if plugins_list is not None:
            self._post_to_ui(
                lambda pl=list(plugins_list), f=list(failed), ns=list(names):
                self.page.repopulate_preserving_outdated(pl, set(ns) - set(f)))
        else:
            self._populate_from_service()

    def run_update_selected(self, names, on_status=None, on_done=None, on_progress=None,
                            on_retry=None):
        """qt_app 触发: 带进度回调的「更新选中」。

        on_status(str): 任务起始时回调一次, 派回 UI 线程.
        on_done(success, message): 任务收尾 (包括异常路径) 都会调, 派回 UI 线程.
          - success: 本次 svc 调用未抛异常（不代表每个插件都成功，已逐个调用 cm-cli）
          - message: 普通更新阶段结果或错误说明
        on_retry(names, other_count) 在列表刷新后交接强制重试，替代 on_done。
        """
        def work():
            failed = []
            force_hint = None  # 非 None：本次要把这些插件标为可更新（失败兜底）
            msg = tr("plugins.node_updates_finished_file_changes_take")
            ok = True
            updated_ok = set(names)  # 默认全算已处理；post-check 会把仍落后的挪进 failed
            self._clear_error_detail()
            try:
                if on_status:
                    label = tr("plugins.updating_selected_nodes", value1=len(names))
                    self._post_to_ui(lambda: on_status(label))
                before = self._versions_before(names)
                # 必须看返回值：update_selected 在 Manager 未安装 / cm-cli 非零
                # 退出时返回 error 非空，原先直接丢弃 → 失败也报「更新完成」，
                # 接着 post-check 发现仍落后又触发强制更新（review H4）。
                if on_progress is not None:
                    def svc_progress(done, total, name):
                        self._post_to_ui(lambda d=done, t=total, n=name: on_progress(d, t, n))
                    res = self.svc.update_selected(names, on_progress=svc_progress)
                else:
                    res = self.svc.update_selected(names)
                ok, failed, force_hint, msg = self._check_update_result(
                    res, names, tr("common.update_selected"), on_retry)
                updated_ok = set(names) - set(failed)
            except Exception as e:
                # 漏 2 meta-review：原 except:pass 把所有异常吞掉，finally 里 on_done()
                # 永远按成功流程走。现在存 error，on_done 带 (False, 异常文案)，
                # 让 qt_app 弹 show_error（非取消）或 registry 标错。
                ok = False
                updated_ok = set()
                msg = tr("plugins.update_selected_failed", e=e)
            finally:
                # 顺序：先把列表刷好（before_done 钩子），再发完成提示。
                # 反过来的话用户看到「完成」时列表还是旧的（反馈：「更新完没刷新，
                # 还是那 6 个」），提示还会一闪而过。
                def _finish(plugins=None):
                    if ok and failed and on_retry is not None:
                        on_retry(list(failed), len(updated_ok))
                        return
                    if on_done:
                        report = self._version_report(before, plugins) if ok and not failed else ""
                        def _safe_on_done(o=bool(ok), m=report or msg):
                            try:
                                on_done(o, m)
                            except TypeError:
                                try:
                                    on_done()
                                except Exception:
                                    pass
                            except Exception:
                                pass
                        try:
                            _safe_on_done()
                        except Exception:
                            pass

                self._populate_preserving_outdated(updated_ok, before_done=_finish,
                                                  force_hint=force_hint)
        self._run_in_background(work)


    def _on_update_selected(self, names):
        self._run_in_background(lambda: self._update_selected_work(names))

    def _update_selected_work(self, names):
        self.svc.update_selected(names)
        failed = self.svc.outdated_plugins(names)
        if failed:
            self._post_to_ui(lambda: self.page.force_update_suggested.emit(failed))
        # 保留 🔄 标记：已成功的摘掉，别的插件的「可更新」不该跟着消失
        self._populate_preserving_outdated({n for n in names if n not in set(failed)})

    # ---- disable / enable（service 单 target，循环调用）----
    def _on_disable_selected(self, dir_names):
        # P2-6 meta-review：默认信号连接入口。生产环境 qt_app 会 disconnect 此默认
        # 连接改连自己的 _do_plugin_disable_selected（带进度 + 后台注册）；
        # 测试 / 无 qt_app 环境则保留默认薄包装：调 run_disable(on_done=None)。
        # 不再直接裸调 _lifecycle_work，统一走新 run_* 路径，保证错误处理一致。
        self.run_disable(list(dir_names))

    def _on_enable_selected(self, dir_names):
        # P2-6 meta-review：同 _on_disable_selected，薄包装 run_enable(on_done=None)
        self.run_enable(list(dir_names))

    def _lifecycle_work(self, op, dir_names):
        for dn in dir_names:
            getattr(self.svc, op)(dn)
        self._populate_from_service()

    # ---- uninstall（破坏性，需 qt_app 二次确认后调 apply_uninstall）----
    def apply_uninstall(self, dir_names):
        """P2-6 meta-review：保留兼容性。生产代码 qt_app 二次确认后应调
        ctrl.run_uninstall（带进度 + 后台注册 + 成功/失败反馈）；旧代码/测试仍
        可用此入口（旧静默实现：_run_in_background → _uninstall_work）。
        保持与老版本完全一致的 svc.uninstall 调用契约，不破坏测试。
        """
        self._run_in_background(lambda: self._uninstall_work(dir_names))

    def _uninstall_work(self, dir_names):
        for dn in dir_names:
            self.svc.uninstall(dn)
        self._populate_from_service()

    # ---- install（qt_app 输入框拿到 spec 后调 request_install）----
    def request_install(self, spec):
        """P2-6 meta-review：保留兼容性。生产代码 qt_app 弹框拿 URL/CNR id
        后应调 ctrl.run_install（带 cm-cli 阶段进度流 + cancel 可树杀）；旧代码/
        测试仍可用此入口（旧静默实现：_run_in_background → _install_work）。
        保持 svc.install（单命令无 streaming）的调用契约，不破坏测试。
        """
        self._run_in_background(lambda: self._install_work(spec))

    def _install_work(self, spec):
        self.svc.install(spec)
        self._populate_from_service()

    # ---- 带反馈版本（qt_app 编排用）：接收 service 返回值，回调 (ok, message) ----
    # 旧 request_install/apply_uninstall/_on_disable_selected/_on_enable_selected 丢弃了
    # service 的 {ok, log, error} 返回值且无 UI 反馈；这些 run_* 把结果组装成
    # (ok, message) 派回 UI 线程，让 qt_app 弹成功/失败提示（仿 run_update_selected）。
    def run_install(self, spec, on_status=None, on_progress=None, on_done=None,
                    cancel_event=None):
        """qt_app 触发：带进度回调的安装。

        on_status(str): 起始状态，派回 UI 线程。
        on_progress(str): cm-cli 输出映射出的阶段文案（克隆/收集依赖/下载/安装/完成），派回 UI 线程。
        on_done(ok, message): 完成回调，派回 UI 线程。
        cancel_event(threading.Event): 透传给 install_streaming，用户取消时 kill cm-cli。
        """
        def work():
            res = {"ok": False, "error": tr("plugins.skipped"), "log": ""}
            self._clear_error_detail()
            try:
                if on_status:
                    self._post_to_ui(lambda: on_status(tr("plugins.installing_with_cm_cli_this_may", spec=spec)))

                def _on_stage(stage):
                    if on_progress:
                        self._post_to_ui(lambda s=stage: on_progress(s))

                res = self.svc.install_streaming(spec, on_stage=_on_stage,
                                                 cancel_event=cancel_event)
                if on_status:
                    self._post_to_ui(lambda: on_status(tr("plugins.refreshing_custom_nodes_in_this_environment")))
                if not on_done and isinstance(res, dict) and res.get("error"):
                    self._capture_error_detail(res)
            except Exception as e:
                res = {"ok": False, "error": str(e), "log": ""}
            finally:
                if on_done:
                    ok = bool(res.get("ok"))
                    err = res.get("error")
                    if ok and res.get("already_installed"):
                        msg = tr("plugins.already_installed_skipped_the_node_count", spec=spec)
                    elif ok:
                        msg = tr("plugins.node_files_installed_restart_comfyui_to", spec=spec)
                    else:
                        msg = tr("plugins.node_installation_failed", spec=spec) + (f"\n{err}" if err else "")
                    def _safe_on_done(o=ok, m=msg):
                        # 等待列表扫描期间可能有其他任务完成，展示本次安装自己的详情。
                        self._clear_error_detail()
                        if not o:
                            self._capture_error_detail(res)
                        try:
                            on_done(o, m)
                        except TypeError:
                            try:
                                on_done()
                            except Exception:
                                pass
                        except Exception:
                            pass
                    self._post_to_ui(lambda: self.load_plugins(force=True, after_load=_safe_on_done))
                else:
                    self._populate_from_service()
        self._run_in_background(work)

    def run_uninstall(self, dir_names, on_status=None, on_done=None):
        """qt_app 触发：带进度回调的卸载（批量逐项）。on_status(str)/on_done(ok, message) 派回 UI 线程。"""
        self._run_batch_with_feedback("uninstall", tr("common.uninstall"), dir_names, on_status, on_done)

    def run_disable(self, dir_names, on_status=None, on_done=None):
        """qt_app 触发：带进度回调的禁用（批量逐项）。on_status(str)/on_done(ok, message) 派回 UI 线程。"""
        self._run_batch_with_feedback("disable", tr("plugins.disable"), dir_names, on_status, on_done)

    def run_enable(self, dir_names, on_status=None, on_done=None):
        """qt_app 触发：带进度回调的启用（批量逐项）。on_status(str)/on_done(ok, message) 派回 UI 线程。"""
        self._run_batch_with_feedback("enable", tr("common.enable"), dir_names, on_status, on_done)

    def _run_batch_with_feedback(self, op, op_label, dir_names, on_status, on_done):
        """uninstall/disable/enable 共用：逐项执行 service.<op> + 逐项进度 + 结果汇总。"""
        def work():
            results = []
            self._clear_error_detail()
            try:
                for i, dn in enumerate(dir_names, 1):
                    if on_status:
                        self._post_to_ui(lambda i=i, dn=dn: on_status(
                            tr("plugins.label", op_label=op_label, i=i, value5=len(dir_names), dn=dn)))
                    try:
                        r = getattr(self.svc, op)(dn)
                    except Exception as e:
                        r = {"ok": False, "error": str(e)}
                    results.append((dn, r))
            finally:
                try:
                    self._populate_from_service()
                except Exception:
                    pass
                if on_done:
                    # r 可能是 None（mock 默认返回值或旧 svc 实现无返回），(r or {}) 防 None
                    failed = [(dn, r) for dn, r in results if not (r or {}).get("ok")]
                    ok = len(failed) == 0 and len(results) == len(dir_names)
                    if ok:
                        msg = tr("plugins.nodes_restart_comfyui_to_apply", op_label=op_label, value3=len(dir_names))
                    else:
                        detail = "; ".join(
                            f"{dn}: {(r or {}).get('error', tr("plugins.no_result_returned"))}" for dn, r in failed
                        )
                        msg = tr("plugins.finished_failed", op_label=op_label, value2=len(failed), value4=len(dir_names), detail=detail)
                    def _safe_on_done(o=bool(ok), m=msg):
                        try:
                            on_done(o, m)
                        except TypeError:
                            try:
                                on_done()
                            except Exception:
                                pass
                        except Exception:
                            pass
                    self._post_to_ui(_safe_on_done)
        self._run_in_background(work)

    # ---- 检查更新（批量 ls-remote，结果回推页面标记）----
    def _on_check_updates(self):
        self._run_in_background(self._check_updates_work)

    def run_check_updates(self, on_progress=None, on_done=None, *, cancel_event=None):
        """qt_app 触发：带逐插件进度的「检查更新」。

        on_progress(current, total, name)：每个插件查完回调（派回 UI 线程）。
        on_done(outdated_list, remote_dates_dict, error)：收尾回调（派回 UI 线程），
        **任何路径都会调用**（含后台异常——error 为异常文案时 outdated/dates 为空集）。
        2026-10-04 修复：原先 work() 里 check_updates/remote_dates 抛异常会直接
        raise 出线程（打包 exe 的 stderr 无处可去、无任何日志），on_done 永不执行
        → 检查弹窗永久冻在最后一格进度（实测 11:02 会话：git 池跑完、remote_dates
        一条命令都没发出）。现在异常也必达 on_done，弹窗能落到完成/错误态。
        额外把「连不上远端」的插件数写进 page._last_unreachable 供 UI 提示。
        """
        check_options = {"cancel_event": cancel_event} if cancel_event is not None else {}

        def cancelled():
            return cancel_event is not None and cancel_event.is_set()

        def work():
            # 进度回调包一层派回 UI 线程
            def svc_progress(cur, tot, name):
                if on_progress and not cancelled():
                    self._post_to_ui(lambda c=cur, t=tot, n=name: on_progress(c, t, n))
            outdated: list = []
            remote_dates: dict = {}
            error: Optional[str] = None
            unreachable: list = []
            try:
                if not cancelled():
                    self._post_to_ui(lambda: self.page.set_checking(not cancelled()))
                    outdated = self.svc.check_updates(on_progress=svc_progress,
                                                      unreachable=unreachable, **check_options)
                    if not cancelled():
                        remote_dates = self.svc.remote_dates(outdated, include_all_git=True, **check_options)
            except CancelledError:
                pass
            except Exception as e:
                logger.exception("插件检查更新后台任务异常")
                error = f"{type(e).__name__}: {e}"

            def finish():
                was_cancelled = cancelled()
                if was_cancelled or error:
                    self.page.set_checking(False)
                else:
                    self.page._last_unreachable = len(unreachable)
                if on_done:
                    if was_cancelled or error:
                        on_done([], {}, error)
                    else:
                        on_done(list(outdated), remote_dates, None)
                elif not was_cancelled and not error:
                    self.page.outdated_reported.emit(list(outdated), remote_dates)

            self._post_to_ui(finish)
        self._run_in_background(work)

    def _check_updates_work(self):
        self._post_to_ui(lambda: self.page.set_checking(True))
        try:
            outdated = self.svc.check_updates()
        except Exception:
            self._post_to_ui(lambda: self.page.set_checking(False))
            raise
        # 对落后的插件取远端 commit 日期（数量少，控制网络成本），随结果一起回推
        # 整表都取（纯本地 git log），理由同 run_check_updates
        remote_dates = self.svc.remote_dates(outdated, include_all_git=True)
        self._post_to_ui(lambda: self.page.outdated_reported.emit(list(outdated), remote_dates))

    # ---- force-update（qt_app 二次确认后调 apply_force_update）----
    def apply_force_update(self, names):
        """用户在二次确认弹窗里同意后调用：强制更新这些插件。"""
        self._run_in_background(lambda: self._force_update_work(names))

    def _force_update_work(self, names):
        results = self.svc.force_update_selected(names)
        # 复用普通更新的「同步依赖库」流程（与内核更新同一套，按 checkbox 网关）
        if self._sync_deps:
            try:
                self._sync_deps()
            except Exception:
                pass
        done_ok = {r.get("name") for r in results
                   if r.get("ok", False) and not r.get("skipped", False)}
        self._populate_preserving_outdated(done_ok)
        return results

    # ---- 漏 1 meta-review：强制更新带反馈版（仿 run_update_selected 契约）----
    def run_force_update(self, names, on_status=None, on_done=None):
        """qt_app 触发: 带进度回调的「强制更新选中」。

        on_status(str): 起始回调, 派回 UI 线程.
        on_done(ok, summary, per_plugin): 收尾 (含异常路径) 都会调, 派回 UI 线程.
          - ok: bool, 全部成功 (即所有结果 ok=True 或 skipped=True)
          - summary: 一行人类文案
          - per_plugin: [{name, ok, skipped, detail}]，逐插件明细（来自 service.force_update_selected）
        """
        def work():
            results: list[dict[str, Any]] = []
            err_msg = None
            try:
                if on_status:
                    label = tr("plugins.force_updating_nodes_git_reset_or", value1=len(names))
                    self._post_to_ui(lambda: on_status(label))
                before = self._versions_before(names)
                results = list(self.svc.force_update_selected(names) or [])
                # 复用普通更新的「同步依赖库」
                if self._sync_deps:
                    try:
                        self._sync_deps()
                    except Exception as e:
                        err_msg = tr("plugins.dependency_sync_failed", e=e)
                ok_count = sum(1 for r in results if r.get("ok", False) and not r.get("skipped", False))
                skip_count = sum(1 for r in results if r.get("skipped", False))
                fail_count = sum(1 for r in results if not r.get("ok", False) and not r.get("skipped", False))
                fail_count += max(0, len(names) - len(results))
                ok_all = fail_count == 0 and not err_msg
                if fail_count:
                    heading = tr("plugins.some_node_updates_failed") if ok_count else tr("plugins.node_update_failed")
                elif not ok_count:
                    heading = tr("plugins.no_nodes_updated")
                elif skip_count:
                    heading = tr("plugins.some_nodes_updated")
                else:
                    heading = tr("plugins.nodes_updated")
                summary = tr("plugins.succeeded_failed_skipped", heading=heading, ok_count=ok_count, fail_count=fail_count, skip_count=skip_count)
                if ok_count:
                    summary += tr("plugins.restart_comfyui_to_apply_node_changes")
                if err_msg:
                    summary = summary + f"；{err_msg}"
                # 用户反馈：强制更新不再弹确认框了（issue #107 那些「正常更新没搞定」的
                # 插件直接处理），但 CNR 插件重装会替换整个目录——这里在结果里说一声，
                # 免得用户手动改过的文件莫名消失却不知情。
                cnr_done = [r.get("name") for r in results
                            if r.get("ok", False) and not r.get("skipped", False)
                            and str(r.get("detail") or "").startswith(tr("plugins.reinstall_from_cnr"))]
                if cnr_done:
                    summary = (summary + tr("plugins.reinstalled_nodes_from_the_registry_the", value1=len(cnr_done)) + ", ".join(cnr_done))
                # B5 CR：GUI 用户必须能看到 per_plugin 的 [警告] 和失败 detail。
                # 原先 qt_app._adapted_done 会把 per_plugin 整个丢掉，强制更新 stash 冲突时
                # 用户看不到任何冲突提示（以为成功了）。这里把 failed + 有警告的 detail
                # 追加到 summary 文本里，保证 show_error / mark_complete 里能一眼看到。
                notable: list[str] = []
                for r in results:
                    name = r.get("name") or "?"
                    detail = r.get("detail") or ""
                    if not r.get("ok", False) and not r.get("skipped", False):
                        if "operation too slow" in detail.lower() or "curl 28" in detail.lower():
                            detail = tr("plugins.remote_fetch_timed_out_try_again", detail=detail)
                        notable.append(tr("plugins.failed", name=name, value2=detail.strip() or tr("plugins.no_error_details_returned")))
                    elif r.get("skipped", False):
                        notable.append(tr("plugins.skipped_2", name=name, value2=detail.strip() or tr("plugins.no_reason_provided")))
                    elif tr("plugins.warning") in detail:
                        notable.append(tr("plugins.warning_2", name=name, value2=detail.strip()))
                if notable:
                    joined = "\n".join("· " + s for s in notable)
                    summary = f"{summary}\n\n{joined}"
            except Exception as e:
                ok_all = False
                summary = tr("plugins.node_update_failed_during_force_retry", e=e)
            finally:
                # 成功的从 🔄 标记里摘掉，失败/跳过的保留（issue #107 体验：更新后
                # 不必重新点「检查更新」才知道还剩哪些落后）。
                # 先刷列表再报完成（见 run_update_selected 同款注释）。
                done_ok = {r.get("name") for r in results
                           if r.get("ok", False) and not r.get("skipped", False)}

                def _finish(plugins=None):
                    # 已在 UI 线程（before_done 由 _post_to_ui 派发进来），直接调
                    if on_done:
                        report = self._version_report(before, plugins, restart_hint=False) if done_ok else ""
                        try:
                            on_done(bool(ok_all), summary + ("\n" + report if report else ""), list(results))
                        except Exception:
                            pass

                self._populate_preserving_outdated(done_ok, before_done=_finish)
        self._run_in_background(work)

    def _populate_from_service(self):
        """取最新已装列表并派回 UI 线程填充页面（刷新 / 更新后都用）。

        走 loader.load()：复用通用加载路径，自带防重入（用户连点不会并发起多次扫描）。
        注意：load() 的防重入对「操作刚完成想立即刷新」也生效——正常情况下操作串行执行，
        调用时前一次加载已完成（is_loading=False），load() 会照常执行。
        """
        self._post_to_ui(lambda: self.load_plugins(force=True))

    def _populate_preserving_outdated(self, done_names=None, before_done=None,
                                      force_hint=None):
        """更新后刷新：保留「检查更新」结果，只摘掉 done_names 里已更新的插件。

        直接取 list_installed 后派回 UI 线程走 page.repopulate_preserving_outdated，
        不走 loader.load()（那是给「刷新」用的全量清空路径）。不保留标记的话，用户
        更新完插件就得重新点「检查更新」才知道还剩哪些落后（issue #107 后的体验问题）。

        before_done：可选回调，**在列表刷好之后、on_done 完成提示之前**触发。
        用户反馈「更新完没刷新，还是那 6 个」+「没有完成提示，得去后台任务看」：
        根因是刷新走 _post_to_ui（Qt 信号派发，异步），而 on_done 紧随其后同步发出，
        于是完成提示先于列表刷新到达，提示还一闪而过。这个钩子保证先刷界面、
        再报完成，顺序与用户预期一致。

        force_hint：可选 dir_name 列表，本次要**强制标为可更新**（更新失败的兜底）。
        之前没检查过时 _outdated_dir_names 是空的，不给 hint 的话刷新会退化成全清空，
        用户看不到任何失败痕迹。
        """
        def work():
            try:
                plugins = self.svc.list_installed()
            except Exception:
                plugins = None
            if plugins is not None:
                def _apply():
                    try:
                        hint = list(force_hint) if force_hint else None
                        self.page.repopulate_preserving_outdated(
                            plugins, list(done_names or set()), force_hint=hint)
                    finally:
                        if before_done is not None:
                            try:
                                before_done(plugins)
                            except Exception:
                                pass
                self._post_to_ui(_apply)
            elif before_done is not None:
                self._post_to_ui(before_done)
        self._run_in_background(work)
