# -*- coding: utf-8 -*-
"""用同一块滚动背景对照现版气泡和 Windows 原生玻璃。"""

import math
import sys

import win32ui
from PyQt5.QtCore import QElapsedTimer, Qt, QTimer
from PyQt5.QtGui import QColor, QCursor, QPainter
from PyQt5.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from ui.bubble_frontend import BubbleFrontend


SENTENCE = '正在朗读的文字始终清晰。'
OVERLAY_FLAGS = Qt.Tool | Qt.FramelessWindowHint | Qt.WindowTransparentForInput


class PreviewSentence:
    current = 1

    def cur_seq(self):
        return self.current

    def text_of(self, seq):
        return SENTENCE


class PreviewBubble(QWidget):
    def __init__(self, parent, native=False):
        super().__init__(parent, OVERLAY_FLAGS)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.engine = PreviewSentence()
        self._bubble_reveal = len(SENTENCE)
        self.panel = BubbleFrontend(self, use_native_glass=native)
        self.resize(self.panel.layout_size(parent.size() / 2, 100, 18))
        self.panel.setGeometry(self.rect())
        self.panel.refresh(animate=False)

    def _open_settings(self):
        pass


class GlassPreview(QWidget):
    def __init__(self, screen):
        super().__init__()
        self.setWindowTitle('Blinder 毛玻璃对照')
        self.setFixedSize(820, 380)
        self.move(screen.availableGeometry().center() - self.rect().center())
        self._dark = True
        self._offset = 0.0
        self._rolling = True
        self._elapsed = QElapsedTimer()
        self._elapsed.start()
        self._timer = QTimer(self, interval=16, timerType=Qt.PreciseTimer)
        self._timer.timeout.connect(self._advance)
        self._timer.start()
        self.bubbles = [PreviewBubble(self)]
        self.bubbles.append(PreviewBubble(self, native=True))

        for index, description in enumerate(('取样模糊', 'Windows 实时模糊')):
            label = QLabel(description, self, alignment=Qt.AlignCenter)
            label.setGeometry(24 + 394 * index, 21, 378, 36)
            label.setStyleSheet('background: #1e2432; color: #ffffff; border-radius: 12px; font-size: 16px;')

        self.buttons = []
        for index, (title, action) in enumerate((('暂停滚动', self._toggle_scroll),
                                                  ('切换明暗', self._toggle_dark),
                                                  ('切换圆泡', self._toggle_round),
                                                  ('关闭预览', self.close))):
            button = QPushButton(title, self)
            button.setGeometry(138 + 140 * index, 324, 124, 36)
            button.setStyleSheet('QPushButton {background: #262b38; color: #ffffff; border-radius: 9px; '
                                 'font-size: 15px;} QPushButton:hover {background: #384259;}')
            button.clicked.connect(action)
            self.buttons.append(button)

    def _place_bubbles(self):
        for index, bubble in enumerate(self.bubbles):
            center = self.rect().center()
            center.setX(214 + 394 * index)
            center.setY(180)
            bubble.move(self.mapToGlobal(center) - bubble.rect().center())

    def moveEvent(self, event):
        self._place_bubbles()
        super().moveEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        self._place_bubbles()
        for bubble in self.bubbles:
            bubble.show()
            bubble.raise_()

    def hideEvent(self, event):
        for bubble in self.bubbles:
            bubble.hide()
        super().hideEvent(event)

    def _advance(self):
        if self._rolling:
            self._offset = (self._offset + self._elapsed.restart() * 0.36) % 160
            self.update()

    def _toggle_scroll(self):
        self._rolling = not self._rolling
        self._elapsed.restart()
        self.buttons[0].setText('暂停滚动' if self._rolling else '继续滚动')

    def _toggle_dark(self):
        self._dark = not self._dark
        self.update()

    def _toggle_round(self):
        for bubble in self.bubbles:
            bubble.engine.current = None if bubble.engine.current is not None else 1
            bubble.panel.refresh()

    def paintEvent(self, event):
        painter = QPainter(self)
        palette = ('#10172a', '#493264', '#225462', '#2d3563') if self._dark else (
            '#edf3fc', '#f6c9db', '#a8eadf', '#baaef5')
        start = math.floor(self._offset) - 40
        for row, top in enumerate(range(start - 160, self.height(), 40)):
            painter.fillRect(0, top, self.width(), 40, QColor(palette[row % len(palette)]))


def main():
    if sys.getwindowsversion().build < 22000:
        raise SystemExit('这个预览需要 Windows 11。')
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    app = QApplication(sys.argv)
    screen = app.screenAt(QCursor.pos()) or app.primaryScreen()
    preview = GlassPreview(screen)
    preview.show()
    return app.exec_()


if __name__ == '__main__':
    sys.exit(main())
