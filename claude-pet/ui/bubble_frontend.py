# -*- coding: utf-8 -*-
"""桌面朗读气泡的绘制、背景采样和鼠标交互。"""

from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
from math import ceil
import sys

from PyQt5.QtCore import (Qt, QEasingCurve, QEvent, QPointF, QRect, QRectF, QSize,
                         QTimer, QVariantAnimation)
from PyQt5.QtGui import (QColor, QFont, QFontMetrics, QFontMetricsF, QImage, QLinearGradient,
                        QPainter, QPainterPath, QPalette, QPen, QTextLayout, QTextOption)
from PyQt5.QtWidgets import QApplication, QToolButton, QWidget

from .constants import PANEL_GAP, TYPEWRITER_MS
from .reader_controls import reader_icon


_WDA_NONE = 0
_WDA_EXCLUDEFROMCAPTURE = 0x11
_GLASS_SAMPLE_INTERVAL = 33
_LIGHT_SAMPLE_INTERVAL = 150


def _blend_color(dark, light, mix):
    return QColor(*(round(start + (end - start) * mix)
                    for start, end in zip(dark.getRgb(), light.getRgb())))


def _capture_desktop(window_id, offset, size, backdrop_id=None):
    """取样期间让 Windows 把气泡从屏幕捕获中排除。"""
    import win32con
    import win32gui
    import win32ui

    desktop = memory = bitmap = None
    excluded = []
    set_affinity = ctypes.windll.user32.SetWindowDisplayAffinity
    try:
        origin_x, origin_y = win32gui.ClientToScreen(window_id, (0, 0))
        position = (origin_x + offset[0], origin_y + offset[1])
        if sys.getwindowsversion().build >= 19041:
            for target in (window_id, backdrop_id):
                if target is not None:
                    hwnd = wintypes.HWND(target)
                    if not set_affinity(hwnd, _WDA_EXCLUDEFROMCAPTURE):
                        return QImage()
                    excluded.append(hwnd)
            ctypes.windll.dwmapi.DwmFlush()
        width, height = size
        desktop = win32gui.GetDC(0)
        source = win32ui.CreateDCFromHandle(desktop)
        memory = source.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(source, width, height)
        memory.SelectObject(bitmap)
        memory.BitBlt((0, 0), (width, height), source, position, win32con.SRCCOPY)
        info = bitmap.GetInfo()
        if info['bmBitsPixel'] != 32:
            return QImage()
        pixels = bitmap.GetBitmapBits(True)
        return QImage(pixels, width, height, info['bmWidthBytes'], QImage.Format_RGB32).copy()
    finally:
        try:
            if memory is not None:
                memory.DeleteDC()
            if bitmap is not None:
                win32gui.DeleteObject(bitmap.GetHandle())
            if desktop is not None:
                win32gui.ReleaseDC(0, desktop)
        finally:
            for hwnd in reversed(excluded):
                set_affinity(hwnd, _WDA_NONE)


def _blur_background(window_id, offset, size, blurred_size, backdrop_id=None):
    frame = _capture_desktop(window_id, offset, size, backdrop_id)
    if not frame.isNull():
        return frame.scaled(*blurred_size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    return frame


class BubbleFrontend(QWidget):
    def __init__(self, parent, use_native_glass=True):
        super().__init__(parent)
        self.setMouseTracking(True)
        self._hovered = False
        self._history_seq = None
        self._history_offset = 0.0
        self._history_cards = []
        self._history_bounds = QRectF()
        self._history_progress = 1.0
        self._press = None
        self._dragging = False
        self._skip_release = False
        self._current = None
        self._target_rect = QRectF()
        self._origin_rect = QRectF()
        self._origin_radius = 0.0
        self._target_radius = 0.0
        self._transition = 1.0
        self._fade_in_text = False
        self._outgoing_card = None
        self._slide_progress = 1.0
        self._hover_opacity = 0.0
        self._breath = 0.0
        self._frame = QImage()
        self._frame_bounds = QRect()
        self._light = None
        self._theme_mix = float(self.palette().color(QPalette.Window).lightness() > 127)
        self._native_glass = None
        self._try_native_glass = (use_native_glass and sys.platform == 'win32' and
                                  sys.getwindowsversion().build >= 22000 and
                                  QApplication.platformName() == 'windows')
        self.window().installEventFilter(self)
        self._capture_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix='bubble-backdrop')
        self._capture_pending = None
        self._capture_generation = 0
        QApplication.instance().aboutToQuit.connect(self._stop_capture_worker)
        self._text_height = 0
        self._text_layout = None
        self.settings = QToolButton(self)
        self.settings.setIconSize(QSize(17, 17))
        self.settings.setToolTip('气泡设置')
        self.settings.setAccessibleName('气泡设置')
        self.settings.setFixedSize(30, 30)
        self.settings.clicked.connect(parent._open_settings)
        self.settings.hide()

        self._width_growth = self._animation(self._update_shape, 0, QEasingCurve.OutQuad)
        self._breathing = self._animation(self._set_breath, 2400, QEasingCurve.InOutSine)
        self._breathing.setStartValue(0.0)
        self._breathing.setKeyValueAt(0.5, 0.22)
        self._breathing.setEndValue(0.0)
        self._breathing.setLoopCount(-1)
        self._morph = self._animation(self._set_transition, 210, QEasingCurve.OutCubic)
        self._morph.setStartValue(0.0)
        self._morph.setEndValue(1.0)
        self._morph.finished.connect(self._start_idle_breathing)
        self._sentence_slide = self._animation(self._set_slide_progress, 350, QEasingCurve.OutCubic)
        self._sentence_slide.setStartValue(0.0)
        self._sentence_slide.setEndValue(1.0)
        self._sentence_slide.finished.connect(self._clear_sentence_slide)
        self._theme_transition = self._animation(self._set_theme_mix, 260, QEasingCurve.InOutSine)
        self._hover_fade = self._animation(self._set_hover_opacity, 150, QEasingCurve.OutCubic)
        self._history_expand = self._animation(self._set_history_progress, 240, QEasingCurve.OutCubic)
        self._history_expand.setStartValue(0.0)
        self._history_expand.setEndValue(1.0)
        self._capture_timer = QTimer(self, interval=_GLASS_SAMPLE_INTERVAL, timerType=Qt.PreciseTimer)
        self._capture_timer.timeout.connect(self._sample_background)
        self._single_click = QTimer(self, singleShot=True)
        self._single_click.timeout.connect(self._activate_card)
        self._pending_seq = None

    def _animation(self, callback, duration, curve):
        animation = QVariantAnimation(self, duration=duration, easingCurve=QEasingCurve(curve))
        animation.valueChanged.connect(callback)
        return animation

    def _set_breath(self, value):
        self._breath = value
        self._position_settings()
        self.update()

    def _start_idle_breathing(self):
        if self._current is None and self._transition >= 1.0 and self.isVisible():
            self._breathing.start()

    def _set_transition(self, value):
        self._transition = value
        self._update_shape()

    def _update_shape(self):
        self._position_settings()
        self.update()

    def _set_slide_progress(self, value):
        self._slide_progress = value
        self._position_settings()
        self.update()

    def _clear_sentence_slide(self):
        self._sentence_slide.stop()
        self._outgoing_card = None
        self._set_slide_progress(1.0)

    def _set_theme_mix(self, value):
        self._theme_mix = value
        if self.settings.isVisible():
            self._style_settings_button()
        self.update()

    def _set_hover_opacity(self, value):
        self._hover_opacity = value
        self.update()

    def _set_history_progress(self, value):
        self._history_progress = value
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        if self._try_native_glass:
            self._try_native_glass = False
            try:
                from .bubble_glass import NativeBubbleGlass
                self._native_glass = NativeBubbleGlass(self.window(), self._draw_shadows)
                self._capture_timer.setInterval(_LIGHT_SAMPLE_INTERVAL)
            except (ImportError, OSError, RuntimeError) as exc:
                print(f'[气泡] Windows 实时模糊不可用，使用取样模糊。{exc}')
        self._start_idle_breathing()
        self._capture_timer.start()
        self._sample_background()

    def hideEvent(self, event):
        if self._native_glass is not None:
            self._native_glass.hide()
        self._capture_timer.stop()
        self._capture_generation += 1
        self._frame = QImage()
        self._breathing.stop()
        self._breath = 0.0
        self._morph.stop()
        self._width_growth.stop()
        self._clear_sentence_slide()
        self._theme_transition.stop()
        if self._light is not None:
            self._set_theme_mix(float(self._light))
        self._hover_fade.stop()
        self._transition = 1.0
        self._single_click.stop()
        self._press = None
        self._dragging = False
        self._skip_release = False
        self._hovered = False
        self._hover_opacity = 0.0
        self.reset_scroll()
        self.settings.hide()
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        if self._native_glass is not None and self._native_glass.visible_hwnd is not None:
            if watched is self.window() and event.type() in (
                    QEvent.Move, QEvent.Resize, QEvent.WindowActivate, QEvent.ZOrderChange):
                self.update()
        return super().eventFilter(watched, event)

    def layout_size(self, available, scale, font_size):
        self._scale = scale / 100
        self._stack_gap = max(4, round(7 * self._scale))
        self._font = QFont('Microsoft YaHei')
        self._font.setPixelSize(font_size)
        self._font.setStyleStrategy(QFont.PreferAntialias | QFont.NoSubpixelAntialias)
        self._font.setHintingPreference(QFont.PreferNoHinting)
        self._max_width = max(72, min(round(488 * self._scale), available.width() - 36))
        self._max_height = max(52, min(8 * QFontMetrics(self._font).lineSpacing() + 44,
                                       available.height() - 126))
        return QSize(self._max_width + 36, self._max_height + 126)

    @property
    def hovered(self):
        return self._hovered

    def reset_scroll(self):
        if self._history_seq is None:
            return
        self._history_seq = None
        self._history_offset = 0.0
        self._history_cards.clear()
        self._history_bounds = QRectF()
        self._history_expand.stop()
        self.settings.setVisible(self._hovered and self.isVisible())
        self.update()

    def _layout_sentence(self, text, width=None):
        padding = round(22 * self._scale)
        if width is None:
            metrics = QFontMetricsF(self._font)
            width = min(self._max_width, max(72, round(124 * self._scale),
                                            ceil(metrics.horizontalAdvance(text)) + 2 * padding))
        layout = QTextLayout(text, self._font)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        text_height = 0
        line = layout.createLine()
        while line.isValid():
            line.setLineWidth(max(1, width - 2 * padding))
            line.setPosition(QPointF(0, text_height))
            text_height += line.height()
            line = layout.createLine()
        layout.endLayout()
        height = min(self._max_height, max(round(50 * self._scale),
                                           text_height + round(28 * self._scale)))
        radius = height / 2 if layout.lineCount() <= 1 else min(29, height / 3)
        return QRectF(0, 0, width, height), radius, layout, text_height

    def refresh(self, animate=True, *, start_typing=False):
        owner = self.parent()
        engine = owner.engine
        current = engine.cur_seq()
        was_idle = self._current is None
        changed = current != self._current
        starting_shape = None
        if not animate or changed:
            if animate and not self._target_rect.isEmpty():
                starting_shape = self._playback_shape()
            if was_idle and current is not None:
                self._breathing.stop()
                self._breath = 0.0
            self._clear_sentence_slide()
            self._morph.stop()
            self._width_growth.stop()
            self._transition = 1.0
            self._fade_in_text = False
            if (starting_shape is not None and not was_idle and current is not None and
                    self.isVisible() and self._history_seq is None):
                self._outgoing_card = (*starting_shape, self._text_layout, self._text_height)

        self._current = current
        center = QRectF(self.rect()).center()
        growth = None
        if current is None:
            self._text_layout = None
            diameter = round(54 * self._scale)
            rect = QRectF(0, 0, diameter, diameter)
            radius = diameter / 2
        else:
            text = engine.text_of(current)
            visible_text = text[:owner._bubble_reveal]
            width = self._target_rect.width()
            if changed or not animate or start_typing:
                full_rect, _, full_layout, _ = self._layout_sentence(text)
                width = full_rect.width()
                if start_typing and animate and self.isVisible() and text:
                    start_width = max(72, round(124 * self._scale))
                    if was_idle and starting_shape is not None:
                        start_width = starting_shape[0].width()
                    elif self._fade_in_text and self._transition < 1.0:
                        start_width = self._center_shape()[0].width()
                    if start_width < width:
                        first_line_chars = min(len(text), full_layout.lineAt(0).textLength())
                        duration = max(100, min(650, first_line_chars * TYPEWRITER_MS * 2 // 3))
                        growth = (start_width, duration)
            rect, radius, self._text_layout, self._text_height = self._layout_sentence(
                visible_text, width=width)
        rect.moveCenter(center)
        resizing = (animate and not changed and current is not None and self.isVisible() and
                    self._history_seq is None and
                    (rect != self._target_rect or radius != self._target_radius))
        if resizing:
            starting_shape = self._center_shape()
        self._target_rect, self._target_radius = rect, radius
        if resizing or (starting_shape is not None and was_idle != (current is None)):
            self._morph.stop()
            self._origin_rect, self._origin_radius = starting_shape
            self._fade_in_text = was_idle
            duration = 100 if resizing else 210
            curve = QEasingCurve.Linear if resizing else QEasingCurve.OutCubic
            self._morph.setDuration(duration)
            self._morph.setEasingCurve(QEasingCurve(curve))
            self._transition = 0.0
            self._morph.start()
        elif changed and self._outgoing_card is not None:
            self._slide_progress = 0.0
            self._sentence_slide.start()
        elif current is None:
            self._start_idle_breathing()
        if growth is not None:
            start_width, duration = growth
            self._width_growth.setDuration(duration)
            self._width_growth.setStartValue(float(start_width))
            self._width_growth.setEndValue(rect.width())
            self._width_growth.start()
        if current is not None and self._width_growth.state() == QVariantAnimation.Running:
            self._origin_rect.setLeft(rect.left())
            self._origin_rect.setRight(rect.right())
            if visible_text == text:
                self._width_growth.setCurrentTime(self._width_growth.duration())
        if self._history_seq is not None:
            self._layout_history()
        self._update_shape()

    def _position_settings(self):
        top_right = self._playback_shape()[0].topRight()
        self.settings.move(round(top_right.x()) - 16, round(top_right.y()) - 15)

    def _layout_history(self, delta=0.0):
        engine = self.parent().engine
        seqs = engine.display_seqs()
        index = bisect_left(seqs, self._history_seq)
        if index >= len(seqs) or seqs[index] != self._history_seq:
            self.reset_scroll()
            return
        layouts = {}

        def layout_at(row):
            if row not in layouts:
                layouts[row] = self._layout_sentence(engine.text_of(seqs[row]))
            return layouts[row]

        def distance(first, second):
            return (layout_at(first)[0].height() + layout_at(second)[0].height()) / 2 + PANEL_GAP

        offset = self._history_offset + delta
        while offset > 0 and index > 0:
            gap = distance(index, index - 1)
            if offset < gap:
                break
            index -= 1
            offset -= gap
        while offset < 0 and index < len(seqs) - 1:
            gap = distance(index, index + 1)
            if -offset < gap:
                break
            index += 1
            offset += gap
        if index == 0:
            offset = min(0.0, offset)
        if index == len(seqs) - 1:
            offset = max(0.0, offset)
        self._history_seq, self._history_offset = seqs[index], offset

        viewport = QRectF(self.rect())
        center_x = self._target_rect.center().x()

        def card_at(row, center_y):
            rect, radius, layout, text_height = layout_at(row)
            rect = QRectF(rect)
            rect.moveCenter(QPointF(center_x, center_y))
            return seqs[row], rect, radius, layout, text_height

        center_y = self._target_rect.center().y() + offset
        cards = [card_at(index, center_y)]
        for direction in (-1, 1):
            row, middle = index, center_y
            while 0 <= row + direction < len(seqs):
                middle += direction * distance(row, row + direction)
                row += direction
                card = card_at(row, middle)
                if not card[1].intersects(viewport):
                    break
                cards.append(card)
        self._history_cards = sorted(cards, key=lambda card: card[0])
        bounds = QRectF()
        for _, rect, *_ in self._history_cards:
            bounds = bounds.united(rect)
        self._history_bounds = self._history_bounds.united(bounds).intersected(viewport)
        self.update()

    def _shown_history_cards(self):
        progress = self._history_progress
        if progress >= 1.0:
            return [(*card, 1.0) for card in self._history_cards]
        center_y = self._target_rect.center().y()
        anchor = self._current if self._current is not None else self._history_seq
        cards = sorted(self._history_cards, key=lambda card: abs(card[1].center().y() - center_y),
                       reverse=True)
        shown = []
        for seq, rect, corner, layout, text_height in cards:
            distance = center_y - rect.center().y()
            offset = max(-36, min(36, distance)) * (1.0 - progress)
            opacity = 1.0 if seq == anchor else progress ** 2
            shown.append((seq, rect.translated(0, offset), corner, layout, text_height, opacity))
        return shown

    def _stack_shapes(self, center, radius):
        if self._current is None or self._hover_opacity <= 0.01:
            return []
        shapes = []
        for above, below, opacity in ((0, 2, 0.47), (0, 1, 0.73), (1, 0, 0.60)):
            inset = min(12 * self._scale, center.width() * 0.07) * (above + below)
            gap = self._stack_gap * self._hover_opacity
            rect = center.adjusted(inset, -above * gap, -inset, below * gap)
            shapes.append((rect, min(radius, rect.width() / 2), opacity * self._hover_opacity))
        return shapes

    def _center_shape(self):
        progress = self._transition
        end = self._target_rect
        if progress >= 1.0:
            rect = QRectF(end)
            radius = self._target_radius
        else:
            start = self._origin_rect
            rect = QRectF(start.x() + (end.x() - start.x()) * progress,
                          start.y() + (end.y() - start.y()) * progress,
                          start.width() + (end.width() - start.width()) * progress,
                          start.height() + (end.height() - start.height()) * progress)
            radius = self._origin_radius + (self._target_radius - self._origin_radius) * progress
        if self._width_growth.state() == QVariantAnimation.Running:
            center = rect.center()
            rect.setWidth(self._width_growth.currentValue())
            rect.moveCenter(center)
        return rect, radius

    def _breathing_shape(self):
        center, radius = self._center_shape()
        if self._current is not None or self._transition < 1.0:
            return center, radius
        breath = self._breath * radius
        return center.adjusted(-breath, -breath, breath, breath), radius + breath

    def _slide_distance(self, incoming):
        outgoing = self._outgoing_card[0]
        return outgoing.bottom() + PANEL_GAP - incoming.top()

    def _playback_shape(self):
        rect, radius = self._breathing_shape()
        if self._outgoing_card is not None:
            rect.translate(0, self._slide_distance(rect) * (1.0 - self._slide_progress))
        return rect, radius

    def _outgoing_shape(self):
        rect, radius, *_ = self._outgoing_card
        return rect.translated(0, -self._slide_distance(self._breathing_shape()[0]) *
                               self._slide_progress), radius

    @staticmethod
    def _glass_path(rect, radius):
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        return path

    @classmethod
    def _draw_shadows(cls, painter, shapes, strength):
        if not shapes:
            return
        glass = QPainterPath()
        for rect, radius, _ in shapes:
            glass = glass.united(cls._glass_path(rect, radius))
        background = QPainterPath()
        background.addRect(QRectF(painter.viewport()))
        painter.save()
        painter.setClipPath(background.subtracted(glass), Qt.IntersectClip)
        for rect, radius, opacity in shapes:
            painter.setOpacity(opacity * strength)
            for spread, alpha in ((7, 5), (5, 8), (3, 11), (1, 16)):
                shadow = rect.translated(0, 3).adjusted(-spread, 0, spread, spread)
                painter.fillPath(cls._glass_path(shadow, radius + spread), QColor(0, 0, 0, alpha))
        painter.restore()

    def _stop_capture_worker(self):
        self._capture_timer.stop()
        self._capture_worker.shutdown(wait=False, cancel_futures=True)
        if self._native_glass is not None:
            self._native_glass.close()
            self._native_glass = None

    def _sample_background(self):
        if self._target_rect.isEmpty():
            return
        if self._capture_pending is not None:
            future, bounds, screen, generation = self._capture_pending
            if not future.done():
                return
            self._capture_pending = None
            if generation == self._capture_generation and screen is self._current_screen():
                try:
                    frame = future.result()
                except Exception:
                    frame = QImage()
                self._use_background(frame, bounds)

        bounds = self._target_rect
        backdrop_id = None
        if self._native_glass is None:
            bounds = bounds.united(self._history_bounds).united(self._playback_shape()[0])
            if self._outgoing_card is not None:
                old_rect = self._outgoing_card[0]
                distance = self._slide_distance(self._breathing_shape()[0])
                bounds = bounds.united(old_rect)
                bounds = bounds.united(old_rect.translated(0, -distance))
            bounds = bounds.intersected(QRectF(self.rect())).toAlignedRect()
            bounds.adjust(-4, -self._stack_gap - 4, 4, self._stack_gap * 2 + 4)
        else:
            bounds = bounds.toAlignedRect()
            backdrop_id = self._native_glass.visible_hwnd
        screen = self._current_screen()
        if screen is None:
            return
        screen_rect = QRect(self.mapFromGlobal(screen.geometry().topLeft()), screen.geometry().size())
        bounds = bounds.intersected(screen_rect)
        if bounds.isEmpty():
            return
        window = self.window()
        ratio = window.devicePixelRatioF()
        offset = self.mapTo(window, bounds.topLeft())
        size = (max(1, round(bounds.width() * ratio)), max(1, round(bounds.height() * ratio)))
        blurred_size = ((8, 8) if self._native_glass is not None else
                        (max(1, bounds.width() // 11), max(1, bounds.height() // 11)))
        future = self._capture_worker.submit(_blur_background, int(window.winId()),
                                             (round(offset.x() * ratio), round(offset.y() * ratio)),
                                             size, blurred_size, backdrop_id)
        global_bounds = QRect(self.mapToGlobal(bounds.topLeft()), bounds.size())
        self._capture_pending = (future, global_bounds, screen, self._capture_generation)

    def _current_screen(self):
        return QApplication.screenAt(self.mapToGlobal(self.rect().center()))

    def _use_background(self, frame, bounds):
        light = self._light
        if not frame.isNull():
            center = self._target_rect.toAlignedRect()
            center.moveTopLeft(self.mapToGlobal(center.topLeft()))
            center = center.intersected(bounds).translated(-bounds.topLeft())
            ratio_x = frame.width() / bounds.width()
            ratio_y = frame.height() / bounds.height()
            sample = frame.copy(round(center.x() * ratio_x), round(center.y() * ratio_y),
                                round(center.width() * ratio_x), round(center.height() * ratio_y))
            if not sample.isNull():
                sample = sample.scaled(8, 8, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
                colors = (sample.pixelColor(x, y) for x in range(8) for y in range(8))
                brightness = sum(0.2126 * color.redF() + 0.7152 * color.greenF() +
                                 0.0722 * color.blueF() for color in colors) / 64
                threshold = 0.5 if self._light is None else (0.43 if self._light else 0.57)
                light = brightness >= threshold
            if self._native_glass is None:
                self._frame = frame
                self._frame_bounds = bounds
        elif light is None:
            light = self.palette().color(QPalette.Window).lightness() > 127
        if light != self._light:
            initial = self._light is None
            self._light = light
            self._theme_transition.stop()
            if initial:
                self._set_theme_mix(float(light))
            else:
                self._theme_transition.setStartValue(self._theme_mix)
                self._theme_transition.setEndValue(float(light))
                self._theme_transition.start()
        self.update()

    def _style_settings_button(self):
        mix = self._theme_mix
        if self.settings.property('lightGlass') == mix:
            return
        self.settings.setProperty('lightGlass', mix)
        fill = _blend_color(QColor('#e52a2a33'), QColor('#e9ffffff'), mix)
        text = _blend_color(QColor('#f7f7fc'), QColor('#1a1a20'), mix)
        border = _blend_color(QColor('#68ffffff'), QColor('#58ffffff'), mix)
        self.settings.setIcon(reader_icon('settings', text.name()))
        self.settings.setStyleSheet(
            f'QToolButton {{background: {fill.name(QColor.HexArgb)}; '
            f'border: 1px solid {border.name(QColor.HexArgb)}; border-radius: 15px;}}'
            'QToolButton:hover {border-color: #d9ffffff;}'
        )

    def paintEvent(self, event):
        if self._target_rect.isEmpty():
            return
        center, radius = self._playback_shape()
        outgoing = None
        if self._history_seq is not None:
            history = self._shown_history_cards()
            shapes = [(rect, corner, opacity * (1.0 if seq == self._current else 0.82))
                      for seq, rect, corner, _, _, opacity in history]
        else:
            stack = self._stack_shapes(center, radius)
            shapes = [*stack, (center, radius, 1.0)]
            if self._outgoing_card is not None:
                outgoing = (*self._outgoing_shape(), 1.0 - self._slide_progress)
                shapes.insert(0, outgoing)
        mix = self._theme_mix
        blur_strength = 1.0 - 0.08 * mix
        shadow_strength = 0.80 + 0.20 * mix
        if self._native_glass is not None:
            try:
                self._native_glass.render(shapes, self.window().devicePixelRatioF(),
                                          blur_strength, shadow_strength)
            except (OSError, RuntimeError) as exc:
                print(f'[气泡] Windows 实时模糊已切换为取样模糊。{exc}')
                self._native_glass.close()
                self._native_glass = None
                self._capture_generation += 1
                self._capture_timer.setInterval(_GLASS_SAMPLE_INTERVAL)
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing |
                               QPainter.SmoothPixmapTransform)
        if self._native_glass is None:
            self._draw_shadows(painter, shapes, shadow_strength)
        text_color = _blend_color(QColor(250, 250, 252), QColor(58, 58, 63), mix)
        painter.setFont(self._font)
        if self._history_seq is not None:
            painter.fillRect(self._history_bounds, QColor(0, 0, 0, 1))
            for (_, rect, corner, layout, text_height, fade), (_, _, opacity) in zip(history, shapes):
                self._draw_glass(painter, rect, corner, opacity, blur_strength)
                painter.setOpacity(fade)
                self._draw_text(painter, rect, layout, text_height, text_color)
                painter.setOpacity(1.0)
            return
        covered = self._glass_path(center, radius)
        if outgoing is not None:
            rect, corner, opacity = outgoing
            _, _, layout, text_height = self._outgoing_card
            self._draw_glass(painter, rect, corner, opacity, blur_strength)
            painter.setOpacity(opacity)
            self._draw_text(painter, rect, layout, text_height, text_color)
            painter.setOpacity(1.0)
            covered = covered.united(self._glass_path(rect, corner))
        for rect, corner, opacity in reversed(stack):
            outline = self._glass_path(rect.adjusted(-1, -1, 1, 1), corner + 1)
            painter.save()
            painter.setClipPath(outline.subtracted(covered))
            self._draw_glass(painter, rect, corner, opacity, blur_strength)
            painter.restore()
            covered = covered.united(outline)
        self._draw_glass(painter, center, radius, 1.0, blur_strength)
        if self._text_layout is not None:
            target_size = None if self._fade_in_text else self._target_rect.size()
            if self._fade_in_text:
                painter.setOpacity(self._transition)
            self._draw_text(painter, center, self._text_layout, self._text_height, text_color,
                            target_size=target_size)

    def _draw_text(self, painter, rect, layout, text_height, color, target_size=None):
        padding = round(22 * self._scale)
        height = rect.height()
        if target_size is not None:
            width_lag = max(0, target_size.width() - rect.width())
            padding = max(7, padding - width_lag / 2)
            height = target_size.height()
        top = max(7, (height - text_height) / 2)
        text_rect = rect.adjusted(padding, top, -padding, -7)
        painter.save()
        painter.setPen(color)
        painter.setClipRect(text_rect)
        layout.draw(painter, text_rect.topLeft())
        painter.restore()

    def _draw_glass(self, painter, rect, radius, opacity, blur_strength):
        mix = self._theme_mix
        path = self._glass_path(rect, radius)
        painter.save()
        painter.setOpacity(opacity)
        painter.setClipPath(path, Qt.IntersectClip)
        if not self._frame.isNull():
            local = QRect(self.mapFromGlobal(self._frame_bounds.topLeft()), self._frame_bounds.size())
            painter.setOpacity(opacity * blur_strength)
            painter.drawImage(QRectF(local), self._frame)
            painter.setOpacity(opacity)
        tint = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        tint.setColorAt(0, _blend_color(QColor(35, 36, 44, 156), QColor(255, 255, 255, 148), mix))
        tint.setColorAt(1, _blend_color(QColor(20, 20, 27, 145), QColor(248, 246, 253, 105), mix))
        painter.fillPath(path, tint)
        painter.restore()
        painter.save()
        painter.setOpacity(opacity)
        edge = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        edge.setColorAt(0, QColor(255, 255, 255, round(110 + 90 * mix)))
        edge.setColorAt(0.5, QColor(255, 255, 255, round(38 + 8 * mix)))
        edge.setColorAt(1, QColor(255, 255, 255, round(91 + 64 * mix)))
        painter.strokePath(path, QPen(edge, 1.1))
        painter.restore()

    def _card_at(self, pos):
        if self._history_seq is not None:
            shapes = [(seq, rect, radius)
                      for seq, rect, radius, _, _, opacity in reversed(self._shown_history_cards())
                      if opacity >= 0.1]
        else:
            center, radius = self._playback_shape()
            shapes = [(self._current, center, radius)]
            if self._outgoing_card is not None and self._slide_progress < 0.90:
                shapes.append((self._current, *self._outgoing_shape()))
        for seq, rect, radius in shapes:
            path = QPainterPath()
            path.addRoundedRect(rect.adjusted(-2, -2, 2, 2), radius + 2, radius + 2)
            if path.contains(QPointF(pos)):
                return True, seq
        return False, None

    def contains_global(self, pos):
        local = self.mapFromGlobal(pos)
        if self._history_seq is not None:
            return self.isVisible() and self._history_bounds.contains(QPointF(local))
        center, radius = self._playback_shape()
        return self.isVisible() and (
            self._card_at(local)[0] or
            any(self._glass_path(rect, corner).contains(QPointF(local))
                for rect, corner, _ in self._stack_shapes(center, radius) if self._hovered) or
            (self.settings.isVisible() and self.settings.geometry().contains(local))
        )

    def set_hovered(self, hovered):
        if not self.isVisible() or self._dragging:
            return
        changed = hovered != self._hovered
        self._hovered = hovered
        if not hovered:
            self.reset_scroll()
        if not changed:
            return
        if hovered:
            self._style_settings_button()
        self.settings.setVisible(hovered and self._history_seq is None)
        self._hover_fade.stop()
        self._hover_fade.setStartValue(self._hover_opacity)
        self._hover_fade.setEndValue(float(hovered))
        self._hover_fade.start()
        if hovered:
            self._sample_background()

    def wheelEvent(self, event):
        event.accept()
        pixels = event.pixelDelta().y()
        delta = pixels or event.angleDelta().y() * 0.35
        if not delta or not self.parent()._bubble_history_scroll:
            return
        if self._history_seq is not None:
            self._layout_history(delta)
        elif self._hovered or self.contains_global(event.globalPos()):
            seqs = self.parent().engine.display_seqs()
            if seqs:
                self.set_hovered(True)
                self._clear_sentence_slide()
                self._history_seq = self._current if self._current in seqs else seqs[-1]
                self._history_bounds = self._target_rect.adjusted(0, -self._stack_gap, 0, 2 * self._stack_gap)
                self.settings.hide()
                self._single_click.stop()
                self._layout_history()
                self._set_history_progress(0.0)
                self._history_expand.start()
                self._sample_background()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self._card_at(event.pos())[0]:
            self._press = event.globalPos()
            self._dragging = False
            self._skip_release = False
            self._single_click.stop()
            event.accept()
        else:
            event.ignore()

    def mouseMoveEvent(self, event):
        if self._history_seq is not None or self._press is None or not event.buttons() & Qt.LeftButton:
            return
        if self._dragging or (event.globalPos() - self._press).manhattanLength() >= QApplication.startDragDistance():
            owner = self.parent()
            self._dragging = True
            owner.move(owner.pos() + event.globalPos() - self._press)
            self._press = event.globalPos()
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        hit, seq = self._card_at(event.pos())
        if self._dragging:
            self.parent()._size_bubble_frontend(self.mapToGlobal(self.rect().center()))
            self._sample_background()
        elif self._press is not None and not self._skip_release and hit and seq is not None:
            self._pending_seq = seq if self._history_seq is not None else None
            self._single_click.start(QApplication.doubleClickInterval())
        self._press = None
        self._dragging = self._skip_release = False

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton and self._card_at(event.pos())[0]:
            self._single_click.stop()
            self._skip_release = True
            self.parent()._on_pet_double_clicked()

    def _activate_card(self):
        engine = self.parent().engine
        if self._pending_seq is None:
            if engine.cur_seq() is not None:
                engine.toggle_pause()
        elif self._pending_seq in engine.display_seqs():
            engine.replay_from(self._pending_seq)
