"""首页启动操作区的圆角按钮与咬合动画。"""

from core.i18n import tr
from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import Qt

from core.render_guard import is_safe_ui
from ui_qt.visual_icons import line_icon


ACTION_PANEL_WIDTH = 200


def style_small_action(button, styles, icon_name):
    px = styles._px
    palette = styles.c
    size = px(14)
    selector = 'QPushButton[launchSmallAction="true"]'
    button.setProperty("launchSmallAction", True)
    button.setIcon(line_icon(icon_name, size, palette.get("label_muted")))
    button.setIconSize(QtCore.QSize(size, size))
    button.setMinimumHeight(px(35))
    button.setStyleSheet(f"""
        {selector} {{
            background: {palette.get('btn_secondary_bg')};
            color: {palette.get('btn_secondary_text')};
            border: 1px solid {palette.get('content_border')};
            border-radius: {px(10)}px;
            padding: {px(3)}px {px(3)}px;
            font: {styles._pt(9)}pt "Microsoft YaHei UI";
        }}
        {selector}:hover, {selector}:focus {{
            border-color: {palette.get('btn_secondary_border')};
            background: {palette.get('link_hover_bg')};
        }}
        {selector}:focus {{ border-color: {palette.get('accent')}; }}
        {selector}:pressed {{ background: {palette.get('group_bg')}; }}
        {selector}:disabled {{ color: {palette.get('label_muted')}; }}
    """)


class _RestartButton(QtWidgets.QPushButton):
    def __init__(self, parent):
        super().__init__(tr("launch.restart"), parent)
        self.setObjectName("LaunchRestartButton")
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(tr("h3.restart_comfyui"))
        self.setToolTip(tr("action_buttons.restart_comfyui_when_the_queue_is"))

    def update_theme(self, styles, radius):
        px = styles._px
        self._radius = radius
        self.setFixedSize(px(102), px(42))
        icon_size = px(17)
        self.setIconSize(QtCore.QSize(icon_size, icon_size))
        ink = "#F5EEFF"
        if styles.c.dark:
            top, base, hover, border, highlight = (
                "#352B60", "#211B3A", "#493977", "#7969A3", "#A28BCB"
            )
        else:
            top, base, hover, border, highlight = (
                "#443369", "#2A2046", "#5C4686", "#816BAC", "#9D84C4"
            )
        self.setIcon(line_icon("restart", icon_size, ink))
        self.setStyleSheet(f"""
            QPushButton#LaunchRestartButton {{
                color: {ink};
                background: qlineargradient(x1:0, y1:0, x2:0.65, y2:1, stop:0 {top}, stop:1 {base});
                border: 1px solid {border};
                border-top-color: {highlight};
                border-radius: {radius}px;
                padding: 0;
                font: bold {styles._pt(10)}pt "Microsoft YaHei UI";
            }}
            QPushButton#LaunchRestartButton:hover, QPushButton#LaunchRestartButton:focus {{
                background: qlineargradient(x1:0, y1:0, x2:0.65, y2:1, stop:0 {hover}, stop:1 {base});
                border-color: {highlight};
            }}
            QPushButton#LaunchRestartButton:pressed {{
                background: {base};
                border-color: {border};
            }}
        """)

    def hitButton(self, pos):
        outline = QtGui.QPainterPath()
        outline.addRoundedRect(QtCore.QRectF(self.rect()).adjusted(.5, .5, -.5, -.5),
                               self._radius, self._radius)
        return outline.contains(QtCore.QPointF(pos))


class _LaunchMark(QtWidgets.QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._state = None
        self._spinner = QtCore.QVariantAnimation(self)
        self._spinner.setStartValue(0.0)
        self._spinner.setEndValue(360.0)
        self._spinner.setDuration(900)
        self._spinner.setLoopCount(-1)
        self._spinner.valueChanged.connect(lambda _: self.update())

        self._pulse = QtCore.QVariantAnimation(self)
        self._pulse.setStartValue(0.0)
        self._pulse.setKeyValueAt(.5, 1.0)
        self._pulse.setEndValue(0.0)
        self._pulse.setDuration(2200)
        self._pulse.setLoopCount(-1)
        self._pulse.valueChanged.connect(lambda _: self.update())

    def set_state(self, state, size):
        self._state = state
        self.setFixedSize(size, size)
        self._icon = line_icon("launch", size, "#FFFFFF")
        self._update_motion()
        self.update()

    def _update_motion(self):
        visible = self.isVisible()
        for animation, active in (
            (self._spinner, visible and self._state == "starting"),
            (self._pulse, visible and self._state == "running" and not is_safe_ui()),
        ):
            if active:
                if animation.state() == QtCore.QAbstractAnimation.Stopped:
                    animation.start()
            else:
                animation.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self._update_motion()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._update_motion()

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        if self._state == "starting":
            painter.setRenderHint(QtGui.QPainter.Antialiasing)
            bounds = QtCore.QRectF(self.rect())
            inset = bounds.width() * .18
            arc = bounds.adjusted(inset, inset, -inset, -inset)
            stroke = max(1.8, bounds.width() * .085)
            pen = QtGui.QPen(QtGui.QColor(221, 209, 255, 67), stroke, Qt.SolidLine, Qt.RoundCap)
            painter.setPen(pen)
            painter.drawEllipse(arc)
            pen.setColor(QtGui.QColor("#F8F2FF"))
            painter.setPen(pen)
            angle = self._spinner.currentValue() or 0
            painter.drawArc(arc, round((90 - angle) * 16), -235 * 16)
            return

        if self._state != "running":
            self._icon.paint(painter, self.rect())
            return

        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        phase = float(self._pulse.currentValue() or 0)
        center = QtCore.QRectF(self.rect()).center()
        radius = self.width() * (.34 + .15 * phase)
        halo = QtGui.QRadialGradient(center, radius)
        halo.setColorAt(0, QtGui.QColor(20, 89, 61, 55))
        halo.setColorAt(1, QtGui.QColor(20, 89, 61, 0))
        painter.setBrush(halo)
        painter.drawEllipse(center, radius, radius)
        painter.setBrush(QtGui.QColor("#14593D"))
        painter.drawEllipse(center, self.width() * .17, self.height() * .17)


class LaunchBlockButton(QtWidgets.QPushButton):
    def __init__(self, styles):
        super().__init__()
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        self.setToolTip(tr("action_buttons.start_or_stop_the_comfyui_service"))

        self._layout = QtWidgets.QVBoxLayout(self)
        self._layout.addStretch(1)
        self._mark = _LaunchMark(self)
        self._layout.addWidget(self._mark, 0, Qt.AlignHCenter)
        self.status_label = QtWidgets.QLabel(tr("launch.start"), alignment=Qt.AlignCenter)
        self.action_label = QtWidgets.QLabel(alignment=Qt.AlignCenter)
        for label in (self.status_label, self.action_label):
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
            self._layout.addWidget(label, 0, Qt.AlignHCenter)
        self.action_label.hide()
        self._layout.addStretch(1)

        self.restart = _RestartButton(self)
        self._state = None
        self._progress = 0.0
        self._outline = QtGui.QPainterPath()
        self._slide = QtCore.QVariantAnimation(self)
        self._slide.valueChanged.connect(self._set_progress)
        self._slide.finished.connect(self._settle)
        self.update_theme(styles)
        self.set_launch_state("idle")

    def update_theme(self, styles):
        self._styles = styles
        px = styles._px
        self._gap = px(6)
        self._restart_bottom_gap = px(4)
        self._radius = px(12)
        self.setMinimumHeight(px(159))
        self._layout.setSpacing(px(5))
        self.restart.update_theme(styles, px(10))
        self._update_status()
        self._set_progress(self._progress)

    def _update_status(self):
        styles = self._styles
        self._mark.set_state(self._state, styles._px(25))
        ink = "#231436" if self._state == "running" else "#FFFFFF"
        self.status_label.setStyleSheet(
            f'font: bold {styles._pt(15)}pt "Microsoft YaHei UI"; color: {ink}; background: transparent;'
        )
        font = f'font: {styles._pt(9)}pt "Microsoft YaHei UI";'
        if self._state == "starting":
            self.action_label.setStyleSheet(
                f"{font} font-weight: bold; color: #FFFFFF; background: #48356D;"
                f"border: 1px solid #9B80C7; border-radius: {styles._px(8)}px;"
                f"padding: {styles._px(3)}px {styles._px(9)}px;"
            )
        else:
            action_ink = "#35204E" if self._state == "running" else "#E7DDF9"
            self.action_label.setStyleSheet(f"{font} color: {action_ink}; background: transparent;")

    def set_launch_state(self, state):
        if state == self._state:
            return
        self._state = state
        self.setAccessibleName({
            "idle": tr("action_buttons.start_comfyui"),
            "running": tr("action_buttons.stop_comfyui"),
            "starting": tr("action_buttons.stop_comfyui_during_startup"),
        }.get(state, tr("action_buttons.start_or_stop_comfyui")))
        self._update_status()

        self._slide.stop()
        running = state == "running"
        target = float(running)
        if not self.isVisible() or is_safe_ui() or self._progress == target:
            self._settle()
            return
        if self.restart.hasFocus():
            self.setFocus(Qt.OtherFocusReason)
        self.restart.setEnabled(False)
        self.restart.show()
        easing = QtCore.QEasingCurve(QtCore.QEasingCurve.OutBack if running else QtCore.QEasingCurve.InOutCubic)
        if running:
            easing.setOvershoot(.8)
        with QtCore.QSignalBlocker(self._slide):
            self._slide.setEasingCurve(easing)
            self._slide.setDuration(290 if running else 185)
            self._slide.setStartValue(self._progress)
            self._slide.setEndValue(target)
        self._slide.start()

    def _settle(self):
        running = self._state == "running"
        self._set_progress(float(running))
        self.restart.setVisible(running)
        self.restart.setEnabled(running)

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._slide.state() == QtCore.QAbstractAnimation.Running:
            self._slide.stop()
            self._settle()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._set_progress(self._progress)

    def _set_progress(self, progress):
        self._progress = progress
        notch_depth = self.restart.height() + self._restart_bottom_gap
        travel = notch_depth + self._gap
        self.restart.move(0, self.height() + self._gap - round(travel * progress))
        self._outline = self._build_outline()
        inset = self._styles._px(9)
        offset = round(max(0.0, min(1.0, progress)) * notch_depth)
        self._layout.setContentsMargins(inset, inset, inset, inset + offset)
        self.update()

    def _build_outline(self):
        bounds = QtCore.QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        left, top, right, bottom = bounds.left(), bounds.top(), bounds.right(), bounds.bottom()
        notch_top = self.restart.y() - self._gap + .5
        path = QtGui.QPainterPath()
        rad = self._radius
        if notch_top >= bottom:
            path.addRoundedRect(bounds, rad, rad)
            return path

        notch_right = self.restart.width() + self._gap + .5
        inner = min(rad, (bottom - notch_top) / 2)
        path.moveTo(left + rad, top)
        path.lineTo(right - rad, top)
        path.quadTo(right, top, right, top + rad)
        path.lineTo(right, bottom - rad)
        path.quadTo(right, bottom, right - rad, bottom)
        path.lineTo(notch_right + inner, bottom)
        path.quadTo(notch_right, bottom, notch_right, bottom - inner)
        path.lineTo(notch_right, notch_top + inner)
        path.quadTo(notch_right, notch_top, notch_right - inner, notch_top)
        path.lineTo(left + rad, notch_top)
        path.quadTo(left, notch_top, left, notch_top - rad)
        path.lineTo(left, top + rad)
        path.quadTo(left, top, left + rad, top)
        path.closeSubpath()
        return path

    def hitButton(self, pos):
        return self._outline.contains(QtCore.QPointF(pos))

    def mouseMoveEvent(self, event):
        self.setCursor(Qt.PointingHandCursor if self.hitButton(event.pos()) else Qt.ArrowCursor)
        super().mouseMoveEvent(event)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        running = self._state == "running"
        running_colors = ("#B38DF8", "#9D75ED") if self._styles.c.dark else ("#C4A1FF", "#A784F3")
        start, end = {
            "running": running_colors,
            "starting": ("#564282", "#342754"),
        }.get(self._state, ("#6C50B5", "#433077"))
        gradient = QtGui.QLinearGradient(0, 0, self.width(), self.height())
        hover = self.underMouse() and self.hitButton(self.mapFromGlobal(QtGui.QCursor.pos()))
        for stop, tone in enumerate((start, end)):
            color = QtGui.QColor(tone)
            if self.isDown() or not self.isEnabled():
                color = color.darker(114)
            elif hover:
                color = color.lighter(107)
            gradient.setColorAt(stop, color)
        painter.fillPath(self._outline, gradient)

        if not is_safe_ui():
            sheen = QtGui.QRadialGradient(self.width() * .30, 0, self.width() * .78)
            sheen.setColorAt(0, QtGui.QColor(199, 181, 250, 17) if running else QtGui.QColor(224, 201, 255, 26))
            sheen.setColorAt(1, Qt.transparent)
            painter.fillPath(self._outline, sheen)

        if self.hasFocus():
            pen = QtGui.QPen(QtGui.QColor("#573B8C" if running else "#D7CBFF"), 1.5)
        elif running:
            pen = QtGui.QPen(QtGui.QColor("#CDAEF9"), 1)
        else:
            edge = QtGui.QLinearGradient(0, 0, 0, self.height())
            edge.setColorAt(0, QtGui.QColor(255, 255, 255, 46))
            edge.setColorAt(.5, QtGui.QColor(255, 255, 255, 15))
            edge.setColorAt(1, QtGui.QColor(0, 0, 0, 68))
            pen = QtGui.QPen(QtGui.QBrush(edge), 1)
        painter.strokePath(self._outline, pen)
