# -*- coding: utf-8 -*-
"""在气泡文字下方绘制 Windows 实时背景模糊。"""

import ctypes
from ctypes import wintypes

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QPainter
from PyQt5.QtWidgets import QWidget
import win32con
import win32gui
import win32ui
from winrt.runtime import ApartmentType, init_apartment, uninit_apartment
from winrt.windows.system import DispatcherQueue
from winrt.windows.system.interop import create_dispatcher_queue_controller
from winrt.windows.ui.composition import Compositor
from winrt.windows.ui.composition.interop import create_desktop_window_target


_DWMWA_USE_HOSTBACKDROPBRUSH = 17


class _GlassWindow(QWidget):
    def __init__(self, draw_shadows):
        super().__init__(flags=Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                         Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.draw_shadows = draw_shadows
        self.shapes = ()
        self.shadow_strength = 1.0

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        self.draw_shadows(painter, self.shapes, self.shadow_strength)


class NativeBubbleGlass:
    def __init__(self, foreground, draw_shadows):
        self._foreground = foreground
        self._window = _GlassWindow(draw_shadows)
        self._window.setAttribute(Qt.WA_TranslucentBackground)
        self._window.setAttribute(Qt.WA_ShowWithoutActivating)
        self._window.setAttribute(Qt.WA_QuitOnClose, False)
        self._hwnd = int(self._window.winId())
        self._shapes = ()
        self._sprites = []
        self._position = None
        self._queue = self._compositor = self._target = None
        init_apartment(ApartmentType.SINGLE_THREADED)
        try:
            if DispatcherQueue.get_for_current_thread() is None:
                self._queue = create_dispatcher_queue_controller()
            enabled = wintypes.BOOL(True)
            result = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                wintypes.HWND(self._hwnd), _DWMWA_USE_HOSTBACKDROPBRUSH,
                ctypes.byref(enabled), ctypes.sizeof(enabled))
            if result != 0:
                raise OSError(f'DwmSetWindowAttribute: 0x{result & 0xffffffff:08x}')
            self._compositor = Compositor()
            self._target = create_desktop_window_target(self._compositor, self._hwnd)
            self._root = self._compositor.create_container_visual()
            self._brush = self._compositor.create_host_backdrop_brush()
            self._target.root = self._root
        except Exception:
            self.close()
            raise

    @property
    def visible_hwnd(self):
        return self._hwnd if self._window.isVisible() else None

    def sync_position(self, force=False):
        try:
            foreground = int(self._foreground.winId())
            left, top = win32gui.ClientToScreen(foreground, (0, 0))
            _, _, width, height = win32gui.GetClientRect(foreground)
            position = (foreground, left, top, width, height)
            if force or position != self._position:
                win32gui.SetWindowPos(self._hwnd, *position,
                                      win32con.SWP_NOACTIVATE | win32con.SWP_NOOWNERZORDER)
                self._position = position
        except win32gui.error as exc:
            raise OSError(str(exc)) from exc

    def render(self, shapes, ratio, blur_strength, shadow_strength):
        pixels = tuple((rect.x() * ratio, rect.y() * ratio, rect.width() * ratio,
                        rect.height() * ratio, radius * ratio, opacity * blur_strength)
                       for rect, radius, opacity in shapes)
        if pixels != self._shapes:
            while len(self._sprites) < len(pixels):
                sprite = self._compositor.create_sprite_visual()
                geometry = self._compositor.create_rounded_rectangle_geometry()
                sprite.brush = self._brush
                sprite.clip = self._compositor.create_geometric_clip(geometry)
                self._root.children.insert_at_top(sprite)
                self._sprites.append((sprite, geometry))
            for index, (sprite, geometry) in enumerate(self._sprites):
                sprite.is_visible = index < len(pixels)
                if index < len(pixels):
                    left, top, width, height, radius, opacity = pixels[index]
                    sprite.offset = (left, top, 0.0)
                    sprite.size = (width, height)
                    sprite.opacity = opacity
                    geometry.size = (width, height)
                    geometry.corner_radius = (radius, radius)
            self._shapes = pixels
        if shapes != self._window.shapes or shadow_strength != self._window.shadow_strength:
            self._window.shapes = shapes
            self._window.shadow_strength = shadow_strength
            self._window.update()
        self.sync_position()
        if not self._window.isVisible():
            self._window.show()
            self.sync_position(force=True)

    def hide(self):
        self._window.hide()
        self._position = None

    def close(self):
        self._window.close()
        self._target = None
        self._root = self._brush = None
        self._sprites.clear()
        self._compositor = None
        self._queue = None
        uninit_apartment()
