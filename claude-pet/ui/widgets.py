# -*- coding: utf-8 -*-
"""界面控件集合。

桌宠用到的全部小控件，按外观职责聚在一起，方便以后替换样式：
  - FadeWidget      支持 opacity 属性动画的基类
  - DialogBubble    对话框气泡（半透明圆角 + 文字 + 打字机）
  - SettingsButton  右下角圆形设置按钮（带出场动画）
  - InfoOverlay     悬停信息浮层（模型 / 轮次 / token）
  - BubbleArea      气泡裁剪容器（解决滚轮穿透）
  - MouseLabel      老鼠图片标签（处理拖动）

拆分自原 pet_app.py，逻辑未改动。
"""

from PyQt5.QtWidgets import QWidget, QLabel
from PyQt5.QtGui import QColor, QPainter, QFont, QPen, QBrush
from PyQt5.QtCore import (
    Qt, QTimer, QPropertyAnimation, QEasingCurve,
    pyqtProperty, QRect, QPoint, pyqtSignal,
)

from .constants import BUBBLE_W


# ═══════════════════════════════════════════════════════
#  可动画的带透明度 Widget
# ═══════════════════════════════════════════════════════

class FadeWidget(QWidget):
    """支持 opacity 属性动画的 QWidget 基类"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._opacity = 1.0

    def get_opacity(self):
        return self._opacity

    def set_opacity(self, v):
        self._opacity = v
        self.update()

    opacity = pyqtProperty(float, get_opacity, set_opacity)


# ═══════════════════════════════════════════════════════
#  对话框气泡（半透明米白底 + 文字）
# ═══════════════════════════════════════════════════════

class DialogBubble(FadeWidget):
    """一条对话框气泡：半透明圆角矩形 + ≤50字文字。常驻控件，不销毁。
    - highlight=True：深色清晰（正在朗读那条）
    - highlight=False：灰淡（已读/未读历史）
    - 支持打字机逐字浮现（reveal_chars 控制已显示字符数）
    """

    clicked = pyqtSignal(int)   # 点击发出自己的 seq

    def __init__(self, seq=-1, parent=None):
        super().__init__(parent)
        self.seq = seq
        self.text = ""
        self.reveal_chars = 0       # 已显示字符数（打字机效果用）
        self.highlight = True       # 高亮 or 灰淡
        self.setFixedWidth(BUBBLE_W)
        self._update_height()

    def set_text(self, text):
        self.text = text
        self.reveal_chars = 0
        self._update_height()

    def set_highlight(self, on):
        if self.highlight != on:
            self.highlight = on
            self.update()

    def _update_height(self):
        """根据文字估算需要的高度"""
        self.setFixedHeight(self.text_height(self.text))

    @staticmethod
    def text_height(text):
        text_w = BUBBLE_W - 28
        lines = max(1, -(-len(text) * 22 // text_w))
        return max(40, min(32 + lines * 22, 120))

    def paintEvent(self, event):
        if not self.text:
            return

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        op = self._opacity

        if self.highlight:
            bg = QColor(243, 239, 228, int(225 * op))      # 深色清晰
            border = QColor(207, 200, 184, int(200 * op))
            text_c = QColor(74, 74, 74, int(255 * op))
        else:
            bg = QColor(238, 235, 226, int(135 * op))      # 灰淡
            border = QColor(210, 205, 194, int(100 * op))
            text_c = QColor(120, 118, 110, int(190 * op))

        p.setBrush(QBrush(bg))
        p.setPen(QPen(border, 1.5))
        p.drawRoundedRect(self.rect().adjusted(2, 2, -2, -2), 14, 14)

        # 文字（只显示已 reveal 的部分）
        visible = self.text[:self.reveal_chars]
        if visible:
            p.setPen(text_c)
            p.setFont(QFont("Microsoft YaHei", 10))
            p.drawText(self.rect().adjusted(16, 14, -16, -14),
                       Qt.TextWordWrap | Qt.AlignTop | Qt.AlignLeft, visible)

    def mousePressEvent(self, event):
        self.clicked.emit(self.seq)
        event.ignore()  # 事件继续上传到 PetWindow，保证拖动不瞬移


# ═══════════════════════════════════════════════════════
#  设置按钮（右下角圆形，带出场动画）
# ═══════════════════════════════════════════════════════

class SettingsButton(QWidget):
    """右下角圆形设置按钮，带出场动画"""
    clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(28, 28)
        self._entrance_done = False
        self._anim_opacity = 0.0

    def get_anim_opacity(self):
        return self._anim_opacity

    def set_anim_opacity(self, v):
        self._anim_opacity = v
        self.update()

    anim_opacity = pyqtProperty(float, get_anim_opacity, set_anim_opacity)

    def start_entrance(self, from_center, delay=800):
        """出场动画：从老鼠中心移动到右下角，scale 大→小，透明度 低→高"""
        # 起始位置（老鼠中心）
        sx, sy = from_center.x(), from_center.y()
        sz = 60  # 起始大小

        # 目标位置（窗口右下角）
        ex = self.parent().width() - 36
        ey = self.parent().height() - 36

        # 位置动画
        self._geo_anim = QPropertyAnimation(self, b"geometry")
        self._geo_anim.setDuration(500)
        self._geo_anim.setStartValue(QRect(sx - sz // 2, sy - sz // 2, sz, sz))
        self._geo_anim.setEndValue(QRect(ex, ey, 28, 28))
        self._geo_anim.setEasingCurve(QEasingCurve.OutBack)

        # 透明度动画
        self._fade_anim = QPropertyAnimation(self, b"anim_opacity")
        self._fade_anim.setDuration(500)
        self._fade_anim.setStartValue(0.0)
        self._fade_anim.setEndValue(1.0)
        self._fade_anim.setEasingCurve(QEasingCurve.OutCubic)

        # 延时后启动
        QTimer.singleShot(delay, self._geo_anim.start)
        QTimer.singleShot(delay, self._fade_anim.start)

        def on_done():
            self._entrance_done = True
            self.setFixedSize(28, 28)

        self._geo_anim.finished.connect(on_done)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        alpha = int(200 * self._anim_opacity) if not self._entrance_done else 200
        p.setBrush(QColor(243, 239, 228, alpha))
        p.setPen(QPen(QColor(180, 175, 165, alpha), 1.5))
        p.drawEllipse(self.rect().adjusted(2, 2, -2, -2))
        # 齿轮图标（简化：⚙）
        p.setPen(QColor(120, 120, 120, alpha))
        p.setFont(QFont("Segoe UI Symbol", 12))
        p.drawText(self.rect(), Qt.AlignCenter, "⚙")

    def mousePressEvent(self, event):
        self.clicked.emit()
        event.ignore()  # 事件继续上传到 PetWindow，保证拖动不瞬移

# ___WIDGETS_APPEND_MARKER___


# ═══════════════════════════════════════════════════════
#  悬停信息浮层（模型名 / 轮次 / token）
# ═══════════════════════════════════════════════════════

class InfoOverlay(FadeWidget):
    """鼠标悬停老鼠时浮现的模型/轮次/token 信息"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.info_text = ""
        self.setFixedSize(180, 30)
        self._opacity = 0.0

    def set_info(self, text):
        self.info_text = text
        self.update()

    def paintEvent(self, event):
        if not self.info_text or self._opacity <= 0.01:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        alpha = int(160 * self._opacity)
        p.setBrush(QColor(40, 40, 40, alpha))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(self.rect(), 8, 8)
        p.setPen(QColor(220, 220, 220, int(255 * self._opacity)))
        p.setFont(QFont("Microsoft YaHei", 9))
        p.drawText(self.rect().adjusted(8, 0, -8, 0), Qt.AlignCenter, self.info_text)


# ═══════════════════════════════════════════════════════
#  气泡容器（解决滚轮穿透问题）
# ═══════════════════════════════════════════════════════

class BubbleArea(QWidget):
    """气泡裁剪容器。仅在展开/收起过渡时绘制肉眼不可见的底色(alpha=1)，
    让 Windows 把缝隙也当作"实心区域"，阻止滚轮事件穿透到桌面下层窗口。
    收起完成后不画底色，让透明区域可穿透，不影响正常桌面操作。"""

    def paintEvent(self, event):
        parent = self.parent()
        if not parent or (not getattr(parent, '_expanded', False)
                          and not getattr(parent, '_collapsing', False)):
            return
        p = QPainter(self)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.fillRect(self.rect(), QColor(0, 0, 0, 1))
        p.end()


# ═══════════════════════════════════════════════════════
#  老鼠 Label（含悬停动画 + 信息浮现）
# ═══════════════════════════════════════════════════════

class MouseLabel(QLabel):
    """老鼠图片标签。悬停检测由主窗口全局轮询，这里处理拖动 + 双击。
    不再设置 WA_TransparentForMouseEvents——否则展开历史时点老鼠会穿透到身后气泡。"""

    doubleClicked = pyqtSignal()   # 双击老鼠：打开/唤起阅读器

    def __init__(self, pet_window):
        super().__init__(pet_window)
        self._pet = pet_window

    def mousePressEvent(self, event):
        """记录拖动起点（直接操作 PetWindow._drag_pos，不向上传播避免重复）"""
        if event.button() == Qt.LeftButton:
            self._pet._drag_pos = event.globalPos() - self._pet.pos()

    def mouseMoveEvent(self, event):
        """拖动窗口"""
        if event.buttons() & Qt.LeftButton:
            self._pet.move(event.globalPos() - self._pet._drag_pos)

    def mouseDoubleClickEvent(self, event):
        """双击老鼠：打开/唤起阅读器窗口"""
        if event.button() == Qt.LeftButton:
            self.doubleClicked.emit()
