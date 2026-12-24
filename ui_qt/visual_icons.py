"""Themeable 24-unit SVG icons used by launcher controls."""
from PyQt5 import QtCore, QtGui, QtSvg

_PATHS = {
    "globe": '<circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/>',
    "external": '<path d="M14 4h6v6m0-6L10 14m0-9H5a1 1 0 0 0-1 1v13a1 1 0 0 0 1 1h13a1 1 0 0 0 1-1v-5"/>',
    "tv": '<rect x="2.5" y="6" width="19" height="15" rx="4"/><path d="m7 2 4 4m6-4-4 4m-5 6v3m8-3v3"/>',
    "video": '<rect x="2" y="5" width="20" height="14" rx="4"/><path d="m10 9 5 3-5 3z" fill="currentColor"/>',
    "code": '<path d="m7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16"/>',
    "book": '<path d="M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5q-6-2-10 1v14"/>',
    "launch": '<path fill="currentColor" stroke="none" d="M8.7 5.8 18.2 11.1Q19.8 12 18.2 12.9L8.7 18.2Q7.2 19 7.2 17.25V6.75Q7.2 5 8.7 5.8Z"/>',
    "starting": '<path d="M20 12a8 8 0 1 1-8-8"/>',
    "restart": '<path d="M19 11a7 7 0 1 0-2 6M19 5v6h-6"/>',
    "layers": '<path d="m12 3 9 5-9 5-9-5zm-9 9 9 5 9-5m-18 4 9 5 9-5"/>',
    "help": '<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.6 2.6 0 0 1 5 .8c0 1.7-2.5 2-2.5 3.7m0 3h.01"/>',
    "archive": '<path d="M5 8v12h14V8M3.5 4h17v4h-17zM10 12h4"/>',
    "folder": '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
    "puzzle": '<path d="M4 9h4V5h3a2 2 0 1 0 4 0h3v4h2a2 2 0 1 1 0 4h-2v6h-5v-2a2 2 0 1 0-4 0v2H4v-4a2 2 0 1 0 0-4z"/>',
    "terminal": '<rect x="3" y="4.5" width="18" height="15" rx="2"/><path d="m7 9 3 3-3 3m6 0h4"/>',
    "commit": '<path d="M3 12h5m8 0h5"/><circle cx="12" cy="12" r="4"/>',
    "update": '<path d="M12 3v12m-4-4 4 4 4-4M4 16v4h16v-4"/>',
    "tasks": '<rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 4V2h6v2m-6 7 1.5 1.5L14 9m-5 7h6"/>',
    "settings": '<path d="M4 7h16M4 12h16M4 17h16"/><path d="M9 4v6m6-1v6m-6-1v6"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-8h.01"/>',
    "logs": '<path d="M6 3h9l4 4v14H6zm8 0v5h5M9 12h7m-7 4h7"/>',
    "screen": '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M12 17v4m-4 0h8"/>',
    "chip": '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 3v3m6-3v3m-6 12v3m6-3v3M3 9h3m-3 6h3m12-6h3m-3 6h3"/>',
    "image": '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8" cy="9" r="1.5"/><path d="m3 17 5-4 4 3 4-5 5 5"/>',
    "moon": '<path d="M20 15a8.5 8.5 0 0 1-11-11A8.5 8.5 0 1 0 20 15z"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>',
    "browser": '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18m-14-2h.01m3 0h.01"/>',
    "trash": '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13m-8 3v7m4-7v7"/>',
    "tag": '<path d="M3 4h8l9 9-7 7-9-9zm5 4h.01"/>',
    "key": '<circle cx="8.5" cy="9" r="4"/><path d="m11.5 12 8 8m-4-4 2-2m0 4 2-2"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="2"/>',
    "copy": '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/>',
    "database": '<ellipse cx="12" cy="6" rx="8" ry="3"/><path d="M4 6v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0"/>',
    "workflow": '<rect x="3" y="3" width="6" height="6" rx="1.5"/><rect x="15" y="15" width="6" height="6" rx="1.5"/><path d="M6 9v6a3 3 0 0 0 3 3h6m-4-3 3 3-3 3"/>',
    "flame": '<path d="M12 3c1 4 1 6 4 8 1-.5 2-2 2-3 2 3 3 5 2 8a8 8 0 0 1-16-1c0-3 2-6 4-8 0 2 1 3 2 3 2-2 2-4 2-7z"/>',
}

_ACCENTS = {
    "violet": ("#BAA5EE", "#6C49A3"),
    "blue": ("#9FBFE4", "#35658E"),
    "mint": ("#8ECDB7", "#256B58"),
    "amber": ("#E0BF8A", "#8C5B29"),
    "rose": ("#DDA6BC", "#9B4C68"),
}


def icon_accent(name, dark, *, selected=False):
    color = _ACCENTS[name][0 if dark else 1]
    if not selected:
        return color
    accent = QtGui.QColor(color)
    return (accent.lighter(113) if dark else accent.darker(114)).name()


def _pixmap(name, size, color, spacing=0):
    if not isinstance(color, str) or not color:
        color = "#64748B"
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'fill="none" stroke="{color}" stroke-width="1.7" stroke-linejoin="round" '
        f'stroke-linecap="round">{_PATHS[name].replace("currentColor", color)}</svg>'
    )
    renderer = QtSvg.QSvgRenderer(QtCore.QByteArray(svg.encode("ascii")))
    pixmap = QtGui.QPixmap(size + spacing, size)
    pixmap.fill(QtCore.Qt.transparent)
    painter = QtGui.QPainter(pixmap)
    renderer.render(painter, QtCore.QRectF(0, 0, size, size))
    painter.end()
    return pixmap


def line_icon(name, size, color, selected=None, *, spacing=0):
    icon = QtGui.QIcon(_pixmap(name, size, color, spacing))
    if selected:
        icon.addPixmap(_pixmap(name, size, selected, spacing), QtGui.QIcon.Normal, QtGui.QIcon.On)
    return icon


def set_line_icon(button, name, styles, *, size=16, color=None, selected=None, spacing=0):
    size = styles._px(size)
    spacing = styles._px(spacing) if spacing else 0
    button.setIcon(line_icon(name, size, color or styles.c.get("label_muted"), selected, spacing=spacing))
    button.setIconSize(QtCore.QSize(size + spacing, size))
