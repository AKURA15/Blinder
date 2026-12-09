# -*- coding: utf-8 -*-
"""电子书模式的文件夹页和书库页。"""

import os
from collections import OrderedDict
from zlib import crc32

from PyQt5.QtCore import (
    QAbstractAnimation, QEasingCurve, QEvent, QObject, QRect, QRectF, QRunnable, QSize, Qt, QThreadPool, QTimer,
    QVariantAnimation, pyqtSignal,
)
from PyQt5.QtGui import (
    QColor, QFont, QImage, QImageReader, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRegion,
)
from PyQt5.QtWidgets import (
    QApplication, QFileDialog, QFrame, QGraphicsBlurEffect, QGraphicsDropShadowEffect, QGraphicsScene, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QProgressBar, QScrollArea, QSizePolicy,
    QStackedWidget, QVBoxLayout,
    QWidget,
)

from core.app_config import get_reader_glass
from .reader_controls import ReaderButton, ReaderToolButton, ReaderToolPill, reader_icon


_GRID_SPACING = 34
_GRID_TARGET_WIDTH = 210
_GRID_MAX_WIDTH = 300
_PLACEHOLDER_COLORS = ('#e8e2d9', '#dfe6e0', '#e6dfe4', '#dfe3ea', '#eae4d8', '#e2e0d8')
_COVER_CACHE_BYTES = 48 * 1024 * 1024
_SHELF_SIDE_MARGIN = 25
_TOOLBAR_TOP = 8
_BODY_TOP = _TOOLBAR_TOP + 48 + 14
_TOP_FADE_HEIGHT = 64
_GLASS_BLUR = 18


class _CoverResult(QObject):
    loaded = pyqtSignal(tuple, QImage)


class _CoverLoad(QRunnable):
    def __init__(self, key, callback):
        super().__init__()
        self.key = key
        self.result = _CoverResult()
        self.result.loaded.connect(callback, Qt.QueuedConnection)

    def run(self):
        _, path, _, _, width = self.key
        reader = QImageReader(path)
        size = reader.size()
        bounds = QSize(width, round(width * 1.56))
        if size.isValid() and (size.width() > bounds.width() or size.height() > bounds.height()):
            reader.setScaledSize(size.scaled(bounds, Qt.KeepAspectRatio))
        self.result.loaded.emit(self.key, reader.read())


class _CoverCache(QObject):
    ready = pyqtSignal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self._pixmaps = OrderedDict()
        self._pending = set()
        self._bytes = 0

    def get(self, book, width):
        key = (book.book_id, book.cover_path, book.mtime, book.size, width)
        if key in self._pixmaps:
            self._pixmaps.move_to_end(key)
            return self._pixmaps[key][0]
        if key not in self._pending:
            self._pending.add(key)
            QThreadPool.globalInstance().start(_CoverLoad(key, self._store))
        return None

    def _store(self, key, image):
        self._pending.remove(key)
        pixmap = QPixmap.fromImage(image)
        size = max(1024, pixmap.width() * pixmap.height() * 4)
        while self._pixmaps and self._bytes + size > _COVER_CACHE_BYTES:
            self._bytes -= self._pixmaps.popitem(last=False)[1][1]
        self._pixmaps[key] = (pixmap, size)
        self._bytes += size
        self.ready.emit(key[0])

    def forget_missing(self):
        for key in [key for key, (pixmap, _) in self._pixmaps.items() if pixmap.isNull()]:
            self._bytes -= self._pixmaps.pop(key)[1]


class _PageTransition(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.snapshot = QPixmap()
        self.progress = 0.0
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.hide()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(event.rect(), Qt.white)
        painter.setOpacity(0.25 + 0.75 * self.progress)
        painter.drawPixmap(0, round(8 * (1 - self.progress)), self.snapshot)


class _TopFade(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFixedHeight(_TOP_FADE_HEIGHT)

    def paintEvent(self, event):
        fade = QLinearGradient(0, 1, 0, self.height())
        fade.setColorAt(0, Qt.white)
        fade.setColorAt(.38, QColor(255, 255, 255, 172))
        fade.setColorAt(1, QColor(255, 255, 255, 0))
        painter = QPainter(self)
        painter.fillRect(event.rect(), fade)


class _ElidedLabel(QLabel):
    def __init__(self, text, parent=None):
        super().__init__(parent)
        self.full_text = text
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setText(text)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        text = self.fontMetrics().elidedText(self.full_text, Qt.ElideRight, self.width())
        self.setText(text)
        self.setToolTip(self.full_text if text != self.full_text else '')


class _BookCover(QWidget):
    def __init__(self, book, cache, compact=False):
        super().__init__()
        self.book = book
        self.cache = cache
        self.compact = compact
        if compact:
            self.setFixedSize(52, 76)

    def _cover_pixmap(self):
        book = self.book
        if not book.cover_path:
            return None
        width = round((52 if self.compact else _GRID_MAX_WIDTH) * self.devicePixelRatioF())
        return self.cache.get(book, width)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        bounds = self.rect().adjusted(6, 0, -6, -6)
        pixmap = self._cover_pixmap()
        alignment = Qt.AlignHCenter | Qt.AlignTop
        has_image = pixmap is not None and not pixmap.isNull()
        if has_image:
            size = pixmap.size().scaled(bounds.size(), Qt.KeepAspectRatio)
        else:
            size = QSize(min(bounds.width(), round(bounds.height() / 1.48)), bounds.height())
        bounds = self.style().alignedRect(Qt.LeftToRight, alignment, size, bounds)
        painter.setRenderHint(QPainter.Antialiasing)
        for spread, dy, opacity in ((6, 3, 8), (4, 2, 11), (2, 1, 15), (1, 1, 20)):
            shadow = bounds.translated(1, dy).adjusted(-spread + 2, 0, spread, spread)
            path = QPainterPath()
            path.addRoundedRect(QRectF(shadow), 2, 2)
            painter.fillPath(path, QColor(0, 0, 0, opacity))
        if has_image:
            painter.drawPixmap(bounds, pixmap)
            painter.fillRect(bounds.left(), bounds.top(), 3, bounds.height(), QColor(0, 0, 0, 20))
            return
        color_index = crc32(self.book.title.encode('utf-8')) % len(_PLACEHOLDER_COLORS)
        cover_color = QColor(_PLACEHOLDER_COLORS[color_index])
        inner = bounds.adjusted(1, 1, -1, -1)
        painter.fillRect(bounds, cover_color.darker(112))
        painter.fillRect(inner, cover_color)
        painter.fillRect(inner.left(), inner.top(), 5, inner.height(), cover_color.darker(118))
        painter.setPen(QColor('#5c5a56'))
        font_size = 7 if self.compact else max(9, min(13, bounds.width() // 12))
        painter.setFont(QFont('Microsoft YaHei', font_size, QFont.DemiBold))
        inset = 6 if self.compact else 14
        text_area = bounds.adjusted(inset, inset, -inset, -inset)
        title = self.book.title
        flags = Qt.AlignCenter | Qt.TextWordWrap
        metrics = painter.fontMetrics()
        title_bounds = metrics.boundingRect(text_area, flags, title)
        if (self.compact or title_bounds.height() > text_area.height()
                or title_bounds.width() > text_area.width()):
            title = metrics.elidedText(title, Qt.ElideRight, text_area.width())
        painter.drawText(text_area, flags, title)


class _BookProgress(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(2)
        self.bar.setAccessibleName('阅读进度')
        self.percent = QLabel()
        self.percent.setObjectName('bookPercent')
        self.percent.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        layout.addWidget(self.bar, 1)
        layout.addWidget(self.percent)

    def setValue(self, value):
        value = max(0, min(100, value))
        if self.bar.value() != value:
            self.bar.setValue(value)
            self.percent.setText(f'{value}%')


class _BookCard(ReaderButton):
    def __init__(self, book, cache, parent=None):
        super().__init__(parent=parent)
        self.book_id = book.book_id
        self.setObjectName('bookCard')
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(book.title)
        self.setToolTip(f'{book.title}\n{book.author}' if book.author else book.title)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 4)
        layout.setSpacing(8)
        self.cover = _BookCover(book, cache)
        self.cover.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout.addWidget(self.cover)
        self.progress = _BookProgress()
        self.progress.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.progress.setMaximumWidth(124)
        layout.addWidget(self.progress, 0, Qt.AlignHCenter)

    def set_card_size(self, width, cover_height):
        self.cover.setFixedHeight(cover_height)
        self.setFixedSize(width, cover_height + 42)


class _ArrangementRow(ReaderButton):
    def __init__(self, parent):
        super().__init__(parent=parent)
        self._hover = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=110,
                                        easingCurve=QEasingCurve.InOutSine)
        self._hover.valueChanged.connect(lambda _: self.update())

    def enterEvent(self, event):
        self._hover.setDirection(QAbstractAnimation.Forward)
        self._hover.start()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover.setDirection(QAbstractAnimation.Backward)
        self._hover.start()
        super().leaveEvent(event)

    def paintEvent(self, event):
        shade = (38 if self.isChecked() else 0) + round(26 * self._hover.currentValue())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(0, 0, 0, shade))
        painter.drawRoundedRect(QRectF(self.rect()), 10, 10)
        painter.end()
        super().paintEvent(event)


class _ArrangementPanel(QWidget):
    selected = pyqtSignal(object)

    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedWidth(188)
        self.setAccessibleName('排列')
        self.backdrop = QPixmap()
        shadow = QGraphicsDropShadowEffect(self)
        ratio = self.devicePixelRatioF()
        shadow.setBlurRadius(25 * ratio)
        shadow.setOffset(0, 5 * ratio)
        shadow.setColor(QColor(0, 0, 0, 62))
        self.setGraphicsEffect(shadow)
        self.setStyleSheet('''
            #arrangementHeading { font-size: 17px; font-weight: bold; color: #616165;
                                  border-bottom: 1px solid rgba(0, 0, 0, 65); }
            #arrangementGroup { font-size: 15px; padding-left: 10px; }
            #arrangementRow { background: transparent; padding: 0; }
            #arrangementRow QLabel { font-size: 14px; font-weight: bold; }
        ''')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(7, 6, 7, 8)
        layout.setSpacing(0)
        title = QLabel('排列', self, alignment=Qt.AlignCenter)
        title.setObjectName('arrangementHeading')
        title.setFixedHeight(32)
        layout.addWidget(title)
        layout.addSpacing(3)

        self.rows = {}
        for label, value in (('网格', True), ('列表', False), ('最近阅读', 'recent'),
                             ('书名', 'title'), ('作者', 'author')):
            if value == 'recent':
                group = QLabel('排序方式', self)
                group.setObjectName('arrangementGroup')
                group.setFixedHeight(30)
                layout.addWidget(group)
            button = _ArrangementRow(self)
            button.setObjectName('arrangementRow')
            button.setAccessibleName(label)
            button.setCheckable(True)
            button.setMinimumHeight(28)
            button.setMaximumHeight(38)
            line = QHBoxLayout(button)
            line.setContentsMargins(10, 0, 10, 0)
            line.setSpacing(8)
            mark = QLabel(alignment=Qt.AlignCenter)
            mark.setFixedWidth(14)
            mark.setAttribute(Qt.WA_TransparentForMouseEvents)
            line.addWidget(mark)
            name = QLabel(label)
            name.setAttribute(Qt.WA_TransparentForMouseEvents)
            line.addWidget(name, 1)
            button.clicked.connect(lambda checked, value=value: self.selected.emit(value))
            layout.addWidget(button, 1)
            self.rows[value] = (button, mark)
        self.hide()

    def set_selection(self, grid, sort):
        for value, (button, mark) in self.rows.items():
            selected = value in (grid, sort)
            button.setChecked(selected)
            mark.setText('✓' if selected else '')

    def focusNextPrevChild(self, forward):
        buttons = [button for button, mark in self.rows.values()]
        current = QApplication.focusWidget()
        if current in buttons:
            step = 1 if forward else -1
            index = (buttons.index(current) + step) % len(buttons)
        else:
            index = 0 if forward else -1
        reason = Qt.TabFocusReason if forward else Qt.BacktabFocusReason
        buttons[index].setFocus(reason)
        return True

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        bounds = QRectF(self.rect())
        outline = QPainterPath()
        outline.addRoundedRect(bounds, 16, 16)
        painter.setClipPath(outline)
        painter.drawPixmap(0, 0, self.backdrop)
        painter.setPen(QPen(QColor(0, 0, 0, 55)))
        painter.drawRoundedRect(bounds.adjusted(.5, .5, -.5, -.5), 15.5, 15.5)


class _FolderRowWidget(ReaderButton):
    """一行文件夹：图标 + 名称 + 书数 + 展开箭头。"""
    toggled_expand = pyqtSignal(object)  # emits self

    def __init__(self, label, book_count, parent=None):
        super().__init__(parent=parent)
        self.setObjectName('folderRow')
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(56)
        self._expanded = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 0, 14, 0)
        layout.setSpacing(12)

        # 文件夹图标（用 emoji 或纯色矩形占位）
        self._icon_label = QLabel('📁')
        self._icon_label.setFixedSize(32, 32)
        self._icon_label.setAlignment(Qt.AlignCenter)
        self._icon_label.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._icon_label.setStyleSheet('font-size: 22px;')
        layout.addWidget(self._icon_label)

        info = QVBoxLayout()
        info.setSpacing(1)
        self.setAccessibleName(label)
        self._name_label = _ElidedLabel(label)
        self._name_label.setObjectName('folderName')
        self._name_label.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._count_label = QLabel(f'{book_count} 项')
        self._count_label.setObjectName('folderCount')
        self._count_label.setAttribute(Qt.WA_TransparentForMouseEvents)
        info.addWidget(self._name_label)
        info.addWidget(self._count_label)
        layout.addLayout(info, 1)

        self._arrow = QLabel('›')
        self._arrow.setObjectName('folderArrow')
        self._arrow.setFixedWidth(16)
        self._arrow.setAlignment(Qt.AlignCenter)
        self._arrow.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout.addWidget(self._arrow)

        self.clicked.connect(lambda: self.toggled_expand.emit(self))

    def set_expanded(self, expanded):
        self._expanded = expanded
        self._arrow.setText('⌄' if expanded else '›')

    def update_count(self, book_count):
        self._count_label.setText(f'{book_count} 项')


class _BookRowFolder(ReaderButton):
    """文件夹内的书行：小封面 + 书名 + 作者/格式，缩进显示。"""

    def __init__(self, book, cache, parent=None):
        super().__init__(parent=parent)
        self.book_id = book.book_id
        self.setObjectName('folderBookRow')
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(book.title)
        self.setFixedHeight(68)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(58, 8, 14, 8)  # 左边 58px 实现缩进
        layout.setSpacing(12)

        cover = _BookCover(book, cache, compact=True)
        cover.setFixedSize(34, 50)
        self.cover = cover
        cover.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout.addWidget(cover, 0, Qt.AlignVCenter)

        info = QVBoxLayout()
        info.setSpacing(2)
        title = _ElidedLabel(book.title)
        title.setObjectName('folderBookTitle')
        title.setAttribute(Qt.WA_TransparentForMouseEvents)
        sub = _ElidedLabel(book.author or book.format.upper())
        sub.setObjectName('folderBookSub')
        sub.setAttribute(Qt.WA_TransparentForMouseEvents)
        info.addWidget(title)
        info.addWidget(sub)
        layout.addLayout(info, 1)


class _FolderView(QWidget):
    """文件夹页：可就地展开折叠的文件夹列表，展开后直接列出里面的书。"""
    book_selected = pyqtSignal(str)

    def __init__(self, store, cover_cache, parent=None):
        super().__init__(parent)
        self.store = store
        self._cover_cache = cover_cache
        self._books = []
        self._expanded = set()   # 展开的 root 路径集合
        self._covers = {}

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        self._container = QWidget()
        self._container.setObjectName('folderContainer')
        self._layout = QVBoxLayout(self._container)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self._scroll.setWidget(self._container)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._scroll)

    def set_books(self, books):
        self._books = books
        self.rebuild()

    def rebuild(self):
        # 清空旧内容
        self._covers.clear()
        while self._layout.count():
            item = self._layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

        store = self.store
        books_by_folder = {}
        for book in self._books:
            key = (book.root, os.path.dirname(book.relative_path))
            books_by_folder.setdefault(key, []).append(book)

        if not store.roots:
            empty = QLabel('打开「添加文件夹」添加电子书所在的位置。')
            empty.setObjectName('shelfEmpty')
            empty.setAlignment(Qt.AlignCenter)
            empty.setWordWrap(True)
            self._layout.addWidget(empty)
            self._layout.addStretch(1)
            return

        children = {}
        for root in store.roots:
            for folder in sorted(store.folders.get(root, ()), key=str.casefold):
                children.setdefault((root, os.path.dirname(folder)), []).append(folder)

        def add_folder(layout, root, relative):
            key = (root, relative)
            books = books_by_folder.get(key, ())
            subfolders = children.get(key, ())
            path = os.path.join(root, relative) if relative else root
            label = os.path.basename(os.path.normpath(path)) or path
            folder_row = _FolderRowWidget(label, len(books) + len(subfolders))
            folder_row.setToolTip(path)
            expanded = key in self._expanded
            folder_row.set_expanded(expanded)
            layout.addWidget(folder_row)

            # 分隔线
            sep = QWidget()
            sep.setFixedHeight(1)
            sep.setObjectName('folderSep')
            layout.addWidget(sep)

            content = QWidget()
            content_layout = QVBoxLayout(content)
            content_layout.setContentsMargins(18, 0, 0, 0)
            content_layout.setSpacing(0)
            for subfolder in subfolders:
                add_folder(content_layout, root, subfolder)
            for book in books:
                row = _BookRowFolder(book, self._cover_cache)
                row.clicked.connect(lambda _, bid=book.book_id: self.book_selected.emit(bid))
                content_layout.addWidget(row)
                self._covers[book.book_id] = row.cover

                sep2 = QWidget()
                sep2.setFixedHeight(1)
                sep2.setObjectName('folderSepIndent')
                content_layout.addWidget(sep2)
            layout.addWidget(content)
            content.setVisible(expanded)
            folder_row.toggled_expand.connect(lambda _: self._toggle_folder(key, folder_row, content))

        for root in store.roots:
            add_folder(self._layout, root, '')
        self._layout.addStretch(1)

    def _toggle_folder(self, key, folder_row, content):
        expanded = key not in self._expanded
        if expanded:
            self._expanded.add(key)
        else:
            self._expanded.discard(key)
        folder_row.set_expanded(expanded)
        content.setVisible(expanded)

    def update_covers(self, book_id):
        cover = self._covers.get(book_id)
        if cover is not None:
            cover.update()


class BookShelfView(QWidget):
    book_selected = pyqtSignal(str)
    arrangement_requested = pyqtSignal()
    arrangement_selected = pyqtSignal(object)

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self._grid_mode = True
        self._sort_by = 'recent'
        self._grid_size = None
        self._grid = None
        self._cards = []
        self._progress_bars = {}
        self._covers = {}
        self._cover_cache = _CoverCache(self)
        self._cover_cache.ready.connect(self._cover_ready)
        self._render_key = None
        self.setAttribute(Qt.WA_StyledBackground)
        self._build_ui()
        self.refresh()

    def _build_ui(self):
        self.setStyleSheet("""
            BookShelfView, #shelfBody, QScrollArea, #libraryPage, #folderContainer { background: #fff; }
            QWidget { font-family: "Microsoft YaHei"; font-size: 13px; color: #1d1d1f; }
            QPushButton { border: 0; padding: 7px 12px; border-radius: 15px; background: #f3f3f5; }
            QPushButton:hover { background: #e8e8ed; }
            #shelfNavText { font-weight: bold; }
            #shelfTitle { font-size: 32px; font-weight: bold; }
            #shelfStatus, #shelfEmpty, #bookAuthor { color: #66666b; }
            #bookPercent { font-size: 10px; min-width: 30px; color: #a4a4ac;
                           font-family: "Segoe UI", "Microsoft YaHei"; }
            #bookTitle { font-size: 16px; font-weight: bold; }
            #bookCard { background: transparent; padding: 0; border-radius: 12px; border: 0; }
            #bookCard:hover { background: rgba(0,0,0,0.035); }
            #bookRow { background: transparent; padding: 0; border-radius: 10px; border-bottom: 1px solid #f0f0f3; }
            #bookRow:hover { background: #f5f5f7; }
            QProgressBar { background: #e9e9ec; border: 0; border-radius: 1px; }
            QProgressBar::chunk { background: #a8a8b0; border-radius: 1px; }
            QLineEdit { background: #f5f5f7; border: 1px solid #ededf0; border-radius: 9px; padding: 8px 10px; }
            QLineEdit:focus { border-color: #8c8c94; }
            QScrollArea { border: 0; }
            QScrollBar:vertical { width: 9px; background: #fff; }
            QScrollBar::handle:vertical { background: #c5c5ca; border-radius: 3px; min-height: 28px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
            #folderRow { background: transparent; padding: 0; border-radius: 0; }
            #folderRow:hover { background: #f5f5f7; }
            #folderName { font-size: 15px; font-weight: bold; }
            #folderCount { font-size: 12px; color: #8e8e93; }
            #folderArrow { font-size: 20px; color: #8e8e93; }
            #folderSep { background: #ededf0; }
            #folderSepIndent { background: #f5f5f7; margin-left: 58px; }
            #folderBookRow { background: #fff; padding: 0; border-radius: 0; }
            #folderBookRow:hover { background: #f0f0f4; }
            #folderBookTitle { font-size: 14px; font-weight: bold; }
            #folderBookSub { font-size: 12px; color: #8e8e93; }
            #shelfEmpty { color: #8e8e93; padding: 32px; }
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(_SHELF_SIDE_MARGIN, 0, _SHELF_SIDE_MARGIN, 0)

        self.body_viewport = QWidget(self)
        root.addWidget(self.body_viewport)
        self._top_fade = _TopFade(self)
        nav = self._nav = ReaderToolPill(self)
        self.folder_button = ReaderToolButton(42, nav, text='文件夹', width=72, standalone=False)
        self.library_button = ReaderToolButton(42, nav, text='书库', width=60, standalone=False)
        for button in (self.folder_button, self.library_button):
            button.setObjectName('shelfNavText')
        self.search_button = ReaderToolButton(42, nav, standalone=False)
        self.search_button.setIcon(reader_icon('search'))
        self.search_button.setAccessibleName('搜索')
        self.search_button.setToolTip('搜索')
        for button in (self.folder_button, self.library_button, self.search_button):
            button.setCheckable(True)
            nav.add_button(button)
        nav.adjustSize()
        self.folder_button.clicked.connect(lambda: self._show_page(0))
        self.library_button.clicked.connect(self.show_library)
        self.search_button.clicked.connect(lambda: self._show_page(2))
        self.arrangement = ReaderToolButton(48, self)
        self.arrangement.setIcon(reader_icon('more'))
        self.arrangement.setAccessibleName('排列')
        self.arrangement.setToolTip('排列')
        self.arrangement.clicked.connect(self.arrangement_requested)
        for tool in (nav, self.folder_button, self.library_button, self.search_button, self.arrangement):
            tool.installEventFilter(self)
        self._glass_scene = QGraphicsScene(self)
        self._glass_source = self._glass_scene.addPixmap(QPixmap())
        self._glass_blur = QGraphicsBlurEffect()
        self._glass_blur.setBlurHints(QGraphicsBlurEffect.QualityHint)
        self._glass_source.setGraphicsEffect(self._glass_blur)
        self._glass_timer = QTimer(self, singleShot=True, interval=16)
        self._glass_timer.timeout.connect(self._update_glass)
        self.arrangement_panel = _ArrangementPanel(self)
        self.arrangement_panel.selected.connect(self.arrangement_selected)
        self._arrangement_glass = None

        self.body = QWidget(self.body_viewport)
        self.body.setObjectName('shelfBody')
        self.body.setAttribute(Qt.WA_StyledBackground)
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(14)
        self._transition_overlay = _PageTransition(self.body_viewport)
        self._transition = QVariantAnimation(self)
        self._transition.setDuration(180)
        self._transition.setStartValue(0.0)
        self._transition.setEndValue(1.0)
        self._transition.setEasingCurve(QEasingCurve.OutCubic)
        self._transition.valueChanged.connect(self._animate_body)
        self._transition.finished.connect(self._stop_transition)

        self.heading = QWidget()
        heading = QHBoxLayout(self.heading)
        heading.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel()
        self.title.setTextFormat(Qt.PlainText)
        self.title.setObjectName('shelfTitle')
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        heading.addWidget(self.title, 1)
        self.back_button = ReaderButton('返回文件夹')
        self.back_button.clicked.connect(lambda: self._show_page(0))
        heading.addWidget(self.back_button)
        self.add_button = ReaderButton('添加文件夹')
        self.add_button.clicked.connect(self._add_folder)
        heading.addWidget(self.add_button)
        self.refresh_button = ReaderButton('刷新')
        self.refresh_button.clicked.connect(self.refresh)
        heading.addWidget(self.refresh_button)
        self.body_layout.addWidget(self.heading)

        self.search = QLineEdit()
        self.search.setPlaceholderText('搜索书名或作者')
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._search_changed)
        self.body_layout.addWidget(self.search)
        self.status = QLabel()
        self.status.setObjectName('shelfStatus')
        self.body_layout.addWidget(self.status)

        self.pages = QStackedWidget()
        self.folder_view = _FolderView(self.store, self._cover_cache)
        self.folder_view.book_selected.connect(self.book_selected)
        self.pages.addWidget(self.folder_view)

        self.library_page = QWidget()
        self.library_page.setObjectName('libraryPage')
        self.library_layout = QVBoxLayout(self.library_page)
        self.library_layout.setContentsMargins(0, 0, 0, 0)
        self.library_layout.setSpacing(0)
        self._library_header = QWidget()
        header_layout = QVBoxLayout(self._library_header)
        header_layout.setContentsMargins(0, _BODY_TOP, 0, 14)
        header_layout.setSpacing(14)
        self.library_layout.addWidget(self._library_header)
        self._library_header.hide()
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidget(self.library_page)
        self.scroll.verticalScrollBar().valueChanged.connect(self._scroll_changed)
        self.scroll.verticalScrollBar().rangeChanged.connect(self._queue_glass)
        self.scroll.installEventFilter(self)
        self.pages.addWidget(self.scroll)
        self.body_layout.addWidget(self.pages, 1)
        self.body_viewport.installEventFilter(self)
        self._page_index = None
        self._show_page(0)

    def show_library(self):
        self._show_page(1)

    def _show_page(self, index):
        changed = self._page_index != index
        self._page_index = index
        self.pages.setCurrentIndex(0 if index == 0 else 1)
        self.folder_button.setChecked(index == 0)
        self.library_button.setChecked(index == 1)
        self.search_button.setChecked(index == 2)
        self.title.setText(('文件夹', '书架', '搜索')[index])
        self.title.setToolTip('')
        self.add_button.setVisible(index == 0)
        self.refresh_button.setVisible(index == 0)
        self.back_button.hide()
        self.arrangement.setVisible(index != 0)
        self.search.setVisible(index == 2)
        self._set_scroll_header(index == 1)
        if index == 2:
            self.search.setFocus()
        if self.isVisible():
            self._render_books()
        self.scroll.verticalScrollBar().setValue(0)
        if changed and self.isVisible():
            self.body_layout.activate()
            self._transition_overlay.setGeometry(self.body.geometry())
            self._transition_overlay.snapshot = self.body.grab()
            self._animate_body(0)
            self._transition_overlay.raise_()
            self._transition_overlay.show()
            self._transition.start()

    def _set_scroll_header(self, enabled):
        header = self._library_header
        if enabled == header.isHidden():
            status_visible = not self.status.isHidden()
            if enabled:
                self.body_layout.removeWidget(self.heading)
                self.body_layout.removeWidget(self.status)
                header.layout().addWidget(self.heading)
                header.layout().addWidget(self.status)
            else:
                header.layout().removeWidget(self.heading)
                header.layout().removeWidget(self.status)
                self.body_layout.insertWidget(0, self.heading)
                self.body_layout.insertWidget(2, self.status)
            self.heading.show()
            self.status.setVisible(status_visible)
            header.setVisible(enabled)
        self._top_fade.setVisible(enabled)
        self._layout_body()
        self._queue_glass()

    def _layout_body(self):
        bounds = self.body_viewport.rect()
        if self._library_header.isHidden():
            bounds.setTop(_BODY_TOP)
        self.body.setGeometry(bounds)

    def _scroll_changed(self):
        self._stop_transition()
        if not self._library_header.isHidden() or self.arrangement_panel.isVisible():
            self._queue_glass()

    def _queue_glass(self):
        if self.isVisible() and not self._glass_timer.isActive():
            self._glass_timer.start()

    def _update_glass(self):
        viewport = self.scroll.viewport()
        for tool in (self._nav, self.arrangement):
            if tool.isVisible():
                if self._library_header.isHidden():
                    backdrop = QPixmap(tool.size())
                    backdrop.fill(Qt.white)
                else:
                    bounds = QRect(viewport.mapFrom(self, tool.pos()), tool.size())
                    backdrop = self._glass_backdrop(viewport, bounds, _GLASS_BLUR, 102)
                tool.set_background(Qt.transparent, backdrop)
        if self.arrangement_panel.isVisible():
            self._update_arrangement_glass()

    def _glass_backdrop(self, source, bounds, radius, tint):
        backdrop = QPixmap(bounds.size())
        backdrop.fill(Qt.white)
        padding = round(radius * 2)
        sample = bounds.adjusted(-padding, -padding, padding, padding)
        clipped = sample.intersected(source.rect())
        if clipped.isEmpty():
            return backdrop
        frame = QPixmap(sample.size())
        frame.fill(Qt.white)
        source.render(frame, clipped.topLeft() - sample.topLeft(), QRegion(clipped))
        self._glass_blur.setEnabled(radius > 0)
        self._glass_blur.setBlurRadius(radius)
        self._glass_source.setPixmap(frame)
        painter = QPainter(backdrop)
        crop = QRectF(padding, padding, bounds.width(), bounds.height())
        self._glass_scene.render(painter, QRectF(backdrop.rect()), crop)
        painter.fillRect(backdrop.rect(), QColor(255, 255, 255, tint))
        painter.end()
        return backdrop

    def show_arrangement(self):
        self._stop_transition()
        panel = self.arrangement_panel
        panel.set_selection(self._grid_mode, self._sort_by)
        anchor = self.arrangement.geometry()
        top = anchor.bottom() + 10
        panel.setGeometry(anchor.right() + 1 - panel.width(), top, panel.width(),
                          min(269, self.height() - top - 12))
        self._arrangement_glass = get_reader_glass()
        self._update_arrangement_glass()
        panel.raise_()
        panel.show()
        panel.setFocus(Qt.PopupFocusReason)

    def _update_arrangement_glass(self):
        panel = self.arrangement_panel
        transparency, blur = self._arrangement_glass
        bounds = QRect(self.body_viewport.mapFrom(self, panel.pos()), panel.size())
        panel.backdrop = self._glass_backdrop(self.body_viewport, bounds, blur * .18,
                                              round(255 * (1 - transparency / 100)))
        panel.update()

    def hide_arrangement(self):
        if self.arrangement.isVisible():
            self.arrangement.setFocus(Qt.OtherFocusReason)
        self.arrangement_panel.hide()

    def _animate_body(self, progress):
        self._transition_overlay.progress = progress
        self._transition_overlay.update()

    def _stop_transition(self):
        self._transition.stop()
        self._transition_overlay.hide()
        self._transition_overlay.snapshot = QPixmap()

    def select_arrangement(self, value):
        if isinstance(value, bool):
            self._set_grid_mode(value)
        else:
            self._set_sort(value)

    def _set_grid_mode(self, enabled):
        self._grid_mode = enabled
        self._render_books()

    def _set_sort(self, field):
        self._sort_by = field
        self._render_books()

    def _search_changed(self, _text):
        self._render_books()
        self.scroll.verticalScrollBar().setValue(0)

    def _add_folder(self):
        path = QFileDialog.getExistingDirectory(self, '选择电子书文件夹')
        if path and self.store.add_root(path):
            self.refresh()

    def refresh(self):
        self._books = self.store.scan()
        self._cover_cache.forget_missing()
        self.update_views()

    def update_views(self):
        self.status.setVisible(not self.store.roots or bool(self.store.scan_errors))
        self.status.setText('打开「文件夹」添加电子书所在的位置。' if not self.store.roots
                            else f'有 {len(self.store.scan_errors)} 项无法读取')
        self.status.setToolTip('\n'.join(map(str, self.store.scan_errors[:10])))
        self._render_folders()
        self._render_key = None
        self._render_books()

    def _render_folders(self):
        self.folder_view.set_books(self._books)


    def _books_for_view(self):
        query = self.search.text() if self.search_button.isChecked() else ''
        books = self.store.search(query, books=self._books)
        if self._sort_by == 'author':
            books.sort(key=lambda book: (not book.author, book.author.casefold(), book.title.casefold()))
        elif self._sort_by == 'recent':
            books.sort(key=lambda book: book.progress.get('updated_at', 0), reverse=True)
        return books

    def _clear_layout(self):
        while self.library_layout.count() > 1:
            item = self.library_layout.takeAt(1)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self._grid = None
        self._cards = []
        self._grid_size = None
        self._progress_bars.clear()
        self._covers.clear()

    def _cover_ready(self, book_id):
        cover = self._covers.get(book_id)
        if cover is not None:
            cover.update()
            if not self._library_header.isHidden() or self.arrangement_panel.isVisible():
                self._queue_glass()
        self.folder_view.update_covers(book_id)

    def _render_books(self):
        self._stop_transition()
        if self.pages.currentWidget() is not self.scroll:
            return
        books = self._books_for_view()
        key = (self._grid_mode, tuple(book.book_id for book in books),
               not books and self.search_button.isChecked())
        if key != self._render_key:
            self._clear_layout()
            self._build_books(books)
            self._render_key = key
        for book in books:
            self._progress_bars[book.book_id].setValue(round(float(book.progress.get('ratio', 0)) * 100))
        self._queue_glass()

    def _build_books(self, books):
        if not books:
            empty = QLabel('没有匹配的电子书' if self.search_button.isChecked() else '这里还没有电子书')
            empty.setObjectName('shelfEmpty')
            empty.setAlignment(Qt.AlignCenter)
            self.library_layout.addWidget(empty, 1)
            return
        if self._grid_mode:
            container = QWidget()
            grid = QGridLayout(container)
            grid.setContentsMargins(0, 10, 0, 16)
            grid.setSpacing(_GRID_SPACING)
            grid.setAlignment(Qt.AlignTop | Qt.AlignLeft)
            self.library_layout.addWidget(container)
            self._grid = grid
            self._cards = [_BookCard(book, self._cover_cache, container) for book in books]
            for card in self._cards:
                card.clicked.connect(lambda checked, book_id=card.book_id: self.book_selected.emit(book_id))
                self._progress_bars[card.book_id] = card.progress
                self._covers[card.book_id] = card.cover
            self._resize_grid()
        else:
            for book in books:
                row = ReaderButton()
                row.setObjectName('bookRow')
                row.setAccessibleName(book.title)
                row.setCursor(Qt.PointingHandCursor)
                row.setFixedHeight(104)
                row.clicked.connect(lambda checked, book_id=book.book_id: self.book_selected.emit(book_id))
                row_layout = QHBoxLayout(row)
                row_layout.setContentsMargins(10, 14, 10, 14)
                row_layout.setSpacing(14)
                cover = _BookCover(book, self._cover_cache, compact=True)
                self._covers[book.book_id] = cover
                cover.setAttribute(Qt.WA_TransparentForMouseEvents)
                row_layout.addWidget(cover, 0, Qt.AlignLeft | Qt.AlignVCenter)
                info = QVBoxLayout()
                info.setSpacing(2)
                title = _ElidedLabel(book.title)
                title.setObjectName('bookTitle')
                author = _ElidedLabel(book.author or book.format.upper())
                author.setObjectName('bookAuthor')
                progress = _BookProgress()
                progress.setFixedWidth(124)
                progress.setAttribute(Qt.WA_TransparentForMouseEvents)
                self._progress_bars[book.book_id] = progress
                info.addWidget(title)
                info.addWidget(author)
                info.addWidget(progress, 0, Qt.AlignLeft)
                row_layout.addLayout(info, 1)
                self.library_layout.addWidget(row)
        self.library_layout.addStretch(1)

    def _resize_grid(self):
        available = self.scroll.maximumViewportSize().width() - self.scroll.verticalScrollBar().sizeHint().width()
        target = max(_GRID_TARGET_WIDTH, min(_GRID_MAX_WIDTH, available // 5 - _GRID_SPACING))
        columns = max(1, (available + _GRID_SPACING) // (target + _GRID_SPACING))
        width = max(60, min(_GRID_MAX_WIDTH, (available + _GRID_SPACING) // columns - _GRID_SPACING))
        header_height = 0 if self._library_header.isHidden() else self._library_header.sizeHint().height()
        cover_height = min(round((width - 16) * 1.48), max(96, self.scroll.height() - header_height - 65))
        if self._grid_size == (columns, width, cover_height):
            return
        previous_columns = self._grid_size[0] if self._grid_size else 0
        self._grid_size = (columns, width, cover_height)
        grid = self._grid
        if columns != previous_columns:
            while grid.count():
                grid.takeAt(0)
            for index, card in enumerate(self._cards):
                grid.addWidget(card, index // columns, index % columns)
        for card in self._cards:
            card.set_card_size(width, cover_height)

    def eventFilter(self, watched, event):
        if watched is self.body_viewport and event.type() == QEvent.Resize:
            self._stop_transition()
            self._layout_body()
        if watched is self.scroll and event.type() == QEvent.Resize and self._grid is not None:
            self._resize_grid()
        if (event.type() == QEvent.Wheel and not self._library_header.isHidden()
                and watched in (self._nav, self.folder_button, self.library_button,
                                self.search_button, self.arrangement)):
            return QApplication.sendEvent(self.scroll.viewport(), event)
        return super().eventFilter(watched, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._top_fade.resize(self.width(), _TOP_FADE_HEIGHT)
        self._nav.move((self.width() - self._nav.width()) // 2, _TOOLBAR_TOP)
        self.arrangement.move(self.width() - _SHELF_SIDE_MARGIN - self.arrangement.width(), _TOOLBAR_TOP)
        self._queue_glass()

    def showEvent(self, event):
        super().showEvent(event)
        self._render_books()

    def hideEvent(self, event):
        self._glass_timer.stop()
        self._stop_transition()
        super().hideEvent(event)
