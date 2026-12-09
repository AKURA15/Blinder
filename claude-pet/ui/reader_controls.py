"""书库和阅读器共用的按钮与图标。"""

from pathlib import Path

from PyQt5.QtCore import QAbstractAnimation, QEasingCurve, QRectF, QSize, Qt, QVariantAnimation
from PyQt5.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPixmapCache
from PyQt5.QtSvg import QSvgRenderer
from PyQt5.QtWidgets import (
    QGraphicsDropShadowEffect, QHBoxLayout, QPushButton, QSizePolicy, QStyle, QStyleOptionButton, QWidget,
)


_BOOKMARK_PATH = 'M7.5 3h9a1.5 1.5 0 0 1 1.5 1.5V21l-6-5.2L6 21V4.5A1.5 1.5 0 0 1 7.5 3Z'
_TOOL_ICONS = {
    'settings': '<path d="M10 3h4l.6 2.4 2 .9 2.3-1.1 2 3.5-1.8 1.6v2.4l1.8 1.6-2 3.5-2.3-1.1'
                ' -2 .9L14 20h-4l-.6-2.4-2-.9-2.3 1.1-2-3.5 1.8-1.6v-2.4L3.1 8.7l2-3.5 2.3 1.1'
                ' 2-.9Z"/><circle cx="12" cy="11.5" r="3"/>',
    'more': '<path d="M5 12h.01M12 12h.01M19 12h.01" stroke-width="3.3"/>',
    'contents': '<path d="M8 6h13M8 12h13M8 18h13"/>'
                '<path d="M3 6h.01M3 12h.01M3 18h.01" stroke-width="2.4"/>',
    'bookmark-list': '<rect x="2" y="4.5" width="20" height="15" rx="1.6"/>'
                     '<path d="M15.3 7.5h3.4v6.4L17 12.5l-1.7 1.4Z" fill="currentColor" stroke="none"/>',
    'text-size': '<path d="M2.2 10h10.6M7.5 6v3.6c0 4.2-2.5 7-5.7 8.7m5.7-8.7'
                 'c.6 4 2.5 6.7 5.6 8.7M18.7 11v6.3q0 1-1.6 1M16.5 13.3l-1.1 3'
                 'm5-3 1.4 3" stroke-width="1.45"/>',
    'search': '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m15.2 15.2 5.2 5.2"/>',
    'bookmark': f'<path d="{_BOOKMARK_PATH}"/>',
    'bookmark-filled': f'<path d="{_BOOKMARK_PATH}" fill="currentColor"/>',
}


def reader_icon(name, color='#1c1c1e'):
    key = f'reader-icon:{name}:{color}'
    cached = QPixmapCache.find(key)
    if cached is not None:
        return QIcon(cached)
    if name in _TOOL_ICONS:
        svg = (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" color="{color}">'
            f'<g fill="none" stroke="{color}" stroke-width="1.65" '
            f'stroke-linecap="round" stroke-linejoin="round">{_TOOL_ICONS[name]}</g></svg>'
        )
        pixmap = QPixmap(96, 96)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        QSvgRenderer(svg.encode('utf-8')).render(painter)
        painter.end()
        pixmap.setDevicePixelRatio(4)
    else:
        path = Path(__file__).with_name('web_assets') / 'reader_icons.png'
        atlas = QPixmap(str(path))
        column = ('more', 'grid', 'list', 'check', 'search', 'bookmark').index(name)
        pixmap = atlas.copy(column * 32, 0, 32, 32)
        painter = QPainter(pixmap)
        painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
        painter.fillRect(pixmap.rect(), QColor(color))
        painter.end()
        pixmap.setDevicePixelRatio(2)
    QPixmapCache.insert(key, pixmap)
    return QIcon(pixmap)


class ReaderButton(QPushButton):
    def __init__(self, text='', parent=None):
        super().__init__(text, parent)
        self.setCursor(Qt.PointingHandCursor)
        self._keyboard_focus = False
        self._focus_radius = 8

    def focusInEvent(self, event):
        self._keyboard_focus = event.reason() in (
            Qt.TabFocusReason, Qt.BacktabFocusReason, Qt.ShortcutFocusReason,
        )
        super().focusInEvent(event)

    def mousePressEvent(self, event):
        self._keyboard_focus = False
        super().mousePressEvent(event)

    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.state &= ~QStyle.State_HasFocus
        painter = QPainter(self)
        self.style().drawControl(QStyle.CE_PushButton, option, painter, self)
        if self.hasFocus() and self._keyboard_focus:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(QPen(QColor('#2976da'), 2))
            painter.drawRoundedRect(self.rect().adjusted(2, 2, -2, -2),
                                    self._focus_radius, self._focus_radius)


class _ToolShadow(QGraphicsDropShadowEffect):
    def __init__(self, parent):
        super().__init__(parent)
        self._opacity = 1.0

    def set_opacity(self, opacity):
        self._opacity = opacity
        self.update()

    def draw(self, painter):
        if self._opacity == 0:
            return
        painter.save()
        painter.setOpacity(painter.opacity() * self._opacity)
        super().draw(painter)
        painter.restore()


def _add_tool_shadow(widget):
    ratio = widget.devicePixelRatioF()
    shadow = _ToolShadow(widget)
    shadow.setBlurRadius(17 * ratio)
    shadow.setOffset(0, 2 * ratio)
    shadow.setColor(QColor(0, 0, 0, 43))
    widget.setGraphicsEffect(shadow)


def _paint_pill(widget, color, backdrop=None):
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(color)
    radius = widget.height() / 2
    bounds = QRectF(widget.rect())
    if backdrop is not None:
        outline = QPainterPath()
        outline.addRoundedRect(bounds, radius, radius)
        painter.setClipPath(outline)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawPixmap(widget.rect(), backdrop)
    painter.drawRoundedRect(bounds, radius, radius)
    if backdrop is not None:
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QColor(255, 255, 255, 190))
        painter.drawRoundedRect(bounds.adjusted(.5, .5, -.5, -.5), radius - .5, radius - .5)


class ReaderToolPill(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._background = QColor(Qt.white)
        self._backdrop = None
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 3, 4, 3)
        layout.setSpacing(0)
        _add_tool_shadow(self)

    def add_button(self, button):
        self.layout().addWidget(button)

    def set_background(self, color, backdrop=None):
        self._background = QColor(color)
        self._backdrop = backdrop
        self.update()

    def paintEvent(self, event):
        _paint_pill(self, self._background, self._backdrop)


class ReaderToolButton(ReaderButton):
    def __init__(self, height, parent=None, *, text='', width=None, standalone=True):
        super().__init__(text, parent)
        self.setFixedSize(width or height, height)
        self.setIconSize(QSize(22, 22))
        self.setStyleSheet('QPushButton { background: transparent; border: 0; padding: 0; }')
        self._focus_radius = (height - 4) / 2
        self._background = QColor(Qt.white if standalone else Qt.transparent)
        self._backdrop = None
        self._hover = QVariantAnimation(
            self, startValue=0.0, endValue=1.0, duration=110, easingCurve=QEasingCurve.InOutSine,
        )
        self._hover.valueChanged.connect(lambda _: self.update())
        if standalone:
            _add_tool_shadow(self)

    def set_background(self, color, backdrop=None):
        self._background = QColor(color)
        self._backdrop = backdrop
        self.update()

    def enterEvent(self, event):
        self._hover.setDirection(QAbstractAnimation.Forward)
        self._hover.start()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover.setDirection(QAbstractAnimation.Backward)
        self._hover.start()
        super().leaveEvent(event)

    def hideEvent(self, event):
        self._hover.stop()
        self._hover.setCurrentTime(0)
        super().hideEvent(event)

    def paintEvent(self, event):
        shade = (23 if self.isChecked() else 0) + round(18 * self._hover.currentValue())
        color = (self._background.darker(100 + shade * 100 // 255)
                 if self._background.alpha() else QColor(0, 0, 0, shade))
        _paint_pill(self, color, self._backdrop)
        super().paintEvent(event)
