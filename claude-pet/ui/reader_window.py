# -*- coding: utf-8 -*-
"""辅助阅读器窗口 ReaderWindow（第四阶段：qframelesswindow 外壳 + QWebEngine 正文）。

阅读器和桌宠是「同一个朗读功能的两套界面」，本窗口作为 PlaybackEngine 的
第二个视图订阅者（与 PetWindow 并列），共用同一份气泡数据与 TTS。

★ 窗口外壳（qframelesswindow，2026-06-27）：
  FramelessWindow + StandardTitleBar，「自定义客户区 + 右上角高仿原生三按钮 +
  UWP 圆角」，效果同记事本/微信。库免费提供：标题栏三按钮、双击最大化、拖动、
  四边缩放。不置顶（桌宠才置顶），关闭=隐藏（closeEvent 拦截，关阅读器不关桌宠）。

★ QWebEngineView 加载正文网页，按 Python 提供的句子坐标标亮和翻页。
  正文刷新时同步下发当前朗读句，网页经 QWebChannel 回传页码和跳句请求。

★ engine 订阅：新片段刷新正文、推进时高亮当前句并翻到其页。
"""

from PyQt5.QtWidgets import (
    QApplication, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QSizePolicy, QWidget,
)
from PyQt5.QtGui import QColor, QCursor, QPainter
from PyQt5.QtCore import (
    QAbstractAnimation, QEasingCurve, QEvent, QObject, QTimer, Qt, QUrl,
    QVariantAnimation, pyqtSignal, pyqtSlot,
)
from PyQt5.QtWebEngineWidgets import QWebEngineView
from PyQt5.QtWebChannel import QWebChannel

import os
import json
from datetime import datetime
from html import escape
from ctypes import c_short
from ctypes.wintypes import MSG

from qframelesswindow import FramelessWindow, StandardTitleBar
import win32con
import win32gui

from .constants import (
    READER_W, READER_H, READER_MIN_W, READER_MIN_H,
    READER_THEMES, READER_DEFAULT_THEME, READER_FONT_FAMILY, READER_FONT_SIZE, READER_SINGLE_PAGE_RATIO,
)
from .reader_render import reader_character_count, render_ocr, render_reader
from .book_shelf import BookShelfView
from .reader_controls import ReaderButton, ReaderToolButton, ReaderToolPill, reader_icon
from core.app_config import get_reader_glass, get_reader_settings, set_reader_settings
from core.book_library import BookLibraryStore
from core.book_parser import load_book

_HTML_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          'web_assets', 'reader.html')
_HEADER_HEIGHT = 64
_TOOL_DIAMETER = 42
_TOOL_SPACING = 8
_READER_FONTS = {
    'default': ('默认', READER_FONT_FAMILY), 'song': ('宋体', 'SimSun'),
    'kai': ('楷体', 'KaiTi'), 'fangsong': ('仿宋', 'FangSong'),
}
_READER_RANGES = {
    'size': (12, 48, 2), 'line_spacing': (130, 280, 10),
    'letter_spacing': (0, 6, 1), 'margin': (50, 175, 5),
}
_READER_DEFAULTS = {
    'theme': READER_DEFAULT_THEME, 'columns': 2, 'size': READER_FONT_SIZE,
    'font': 'default', 'line_spacing': 190, 'letter_spacing': 0, 'margin': 100,
}
_READER_CHOICES = {'theme': READER_THEMES, 'font': _READER_FONTS, 'columns': (1, 2)}
_RESIZE_BORDER = 8
_WM_ENTERSIZEMOVE = 0x0231
_WM_SIZING = 0x0214
_WM_EXITSIZEMOVE = 0x0232


class _Bridge(QObject):
    """JS ↔ Python 通道：网页把当前页码/总页数回传给 Python。"""

    def __init__(self, owner):
        super().__init__()
        self._owner = owner

    @pyqtSlot(int, int)
    def pageChanged(self, cur, total):
        self._owner._on_page_changed(cur, total)

    @pyqtSlot(int)
    def jumpToSeq(self, seq):
        """4b：网页里 Ctrl+点击某句 → 从那句开始念（限定在当前记录内，replay 语义）。"""
        self._owner._jump_to_seq(seq)

    @pyqtSlot(str, str)
    def bookPositionChanged(self, session, payload):
        self._owner._book_position_changed(session, json.loads(payload))

    @pyqtSlot(int)
    def turnPage(self, direction):
        self._owner.page_turn(direction)

    @pyqtSlot(int)
    def resizeFrameReady(self, request):
        self._owner._resize_frame_ready(request)

    @pyqtSlot(int, str, str)
    def popupAction(self, request, action, value):
        self._owner._popup_action(request, action, json.loads(value))


def _rgb(c):
    """(r,g,b) → 'rgb(r,g,b)' 供 CSS 用。"""
    return f"rgb({c[0]},{c[1]},{c[2]})"


class _BookTitle(ReaderButton):
    activated = pyqtSignal()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.activated.emit()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.activated.emit()
            event.accept()
        else:
            super().keyPressEvent(event)


class ReaderWindow(FramelessWindow):
    """辅助阅读器窗口（qframelesswindow 外壳 + QWebEngineView 正文 + engine 视图订阅）。"""

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.engine = engine

        # qframelesswindow 外壳：高仿原生三按钮 + 圆角 + 四边缩放，效果同记事本/微信。
        self.setTitleBar(StandardTitleBar(self))
        self.titleBar.titleLabel.hide()
        self.titleBar.iconLabel.hide()
        self.setResizeEnabled(True)
        self.setStayOnTop(False)   # 阅读器是普通窗口（桌宠才置顶），最大化不盖桌宠
        self.setWindowTitle("阅读器")
        self.resize(READER_W, READER_H)
        self.setMinimumSize(READER_MIN_W, READER_MIN_H)

        self._reader_settings = self._validated_reader_settings(get_reader_settings())
        self._theme = READER_THEMES[self._reader_settings['theme']]

        # 当前记录标题（第 3 步接真实 ReaderRecord）
        self._title = "阅读器"

        # 底部页码（由网页 _Bridge.pageChanged 驱动）
        self._page_cur = 0
        self._page_total = 0

        self._web_ready = False
        self._ebook_mode = False
        self._book_store = BookLibraryStore()
        self._book_shelf = None
        self._current_book_id = None
        self._book_document = None
        self._normal_record_id = None
        self._ebook_record_id = None
        self._book_position = {}
        self._book_render = None
        self._book_save_timer = QTimer(self)
        self._book_save_timer.setSingleShot(True)
        self._book_save_timer.timeout.connect(self._book_store.save)

        self._header_active = False
        self._popup_anchor = None
        self._popup_kind = ''
        self._popup_request = 0
        self._history_source = ''

        self._setup_ui()
        self._apply_titlebar_theme()

        # 注册为 engine 的第二个视图（与桌宠并列订阅推进事件）
        self.engine.add_view(self)

        # 库的 setStayOnTop 在构造期会内部调一次 self.show()（windows.py:89），
        # 导致阅读器一启动就闪现。这里收尾强制隐藏：阅读器默认隐藏，双击桌宠才唤起。
        self.hide()

    # ═══════════════════════════════════════════════════
    #  UI 搭建
    # ═══════════════════════════════════════════════════

    def _setup_ui(self):
        # QWebEngineView 正文（Chromium 内核，渲染 reader.html）
        self.web = QWebEngineView(self)
        # 背景透明，透出 paintEvent 画的客户区底色（避免加载期白闪）
        self.web.page().setBackgroundColor(Qt.transparent)
        self.web.setAttribute(Qt.WA_TransparentForMouseEvents, False)

        # QWebChannel：网页回传页码
        self._bridge = _Bridge(self)
        self._channel = QWebChannel(self.web.page())
        self._channel.registerObject('bridge', self._bridge)
        self.web.page().setWebChannel(self._channel)

        self.web.loadStarted.connect(self._on_load_started)
        self.web.loadFinished.connect(self._on_load_finished)
        self.web.load(QUrl.fromLocalFile(_HTML_PATH))

        # 库的 setStayOnTop 在构造期已把父窗口 show 过一次；之后在已显示父窗口上
        # 新建的子控件不会自动显示（Qt 行为），必须显式 show（同 PageView 时期的坑）。
        self.web.show()
        self._resize_preview = QLabel(self)
        self._resize_preview.setScaledContents(True)
        self._resize_preview.hide()
        self._resize_request = 0

        self._book_shelf = BookShelfView(self._book_store, self)
        self._book_shelf.book_selected.connect(self.open_book)
        self._book_shelf.arrangement_requested.connect(self._show_arrangement)
        self._book_shelf.arrangement_selected.connect(self._select_arrangement)
        self._book_shelf.hide()

        self._header = QWidget(self)
        toolbar_layout = QGridLayout(self._header)
        toolbar_layout.setContentsMargins(14, 0, 14, 0)
        toolbar_layout.setColumnStretch(1, 1)
        for column in (0, 2):
            toolbar_layout.setColumnMinimumWidth(column, 2 * _TOOL_DIAMETER + _TOOL_SPACING)
        self._normal_title = ReaderButton()
        self._normal_title.setObjectName('readerTitle')
        self._normal_title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._normal_title.clicked.connect(self._toggle_history)
        self._ebook_title = _BookTitle()
        self._ebook_title.setObjectName('readerTitle')
        self._ebook_title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._ebook_title.activated.connect(self.show_book_shelf)
        toolbar_layout.addWidget(self._normal_title, 0, 1)
        toolbar_layout.addWidget(self._ebook_title, 0, 1)
        left = QHBoxLayout()
        left.setSpacing(_TOOL_SPACING)
        self._toc_button = self._tool_button('目录', self._show_toc)
        self._bookmark_button = self._tool_button('书签列表', self._show_bookmarks)
        left.addWidget(self._toc_button)
        left.addWidget(self._bookmark_button)
        left.addStretch()
        toolbar_layout.addLayout(left, 0, 0)

        self._reading_tools = ReaderToolPill(self._header)
        self._text_button = self._tool_button('文字调整', self._show_text_settings, self._reading_tools)
        self._page_bookmark_button = self._tool_button(
            '添加当前页书签', self._toggle_page_bookmark, self._reading_tools,
        )
        self._reading_tools.add_button(self._text_button)
        self._reading_tools.add_button(self._page_bookmark_button)
        toolbar_layout.addWidget(self._reading_tools, 0, 2, Qt.AlignRight | Qt.AlignVCenter)
        self._header_tools = (self._toc_button, self._bookmark_button, self._reading_tools)
        for tool in self._header_tools:
            policy = tool.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            tool.setSizePolicy(policy)
        self._header_fade = QVariantAnimation(
            self, startValue=0.0, endValue=1.0, duration=140, easingCurve=QEasingCurve.InOutSine,
        )
        self._header_fade.valueChanged.connect(self._set_header_tools_opacity)
        self._header_fade.finished.connect(self._update_header_tool_visibility)
        self._set_header_tools_opacity(0.0)
        self._header_timer = QTimer(self, interval=40)
        self._header_timer.timeout.connect(self._update_header_hover)
        self._update_header()

        self._layout_children()

    def _tool_button(self, label, action, group=None):
        parent = self._header if group is None else group
        button = ReaderToolButton(_TOOL_DIAMETER, parent, standalone=group is None)
        button.setAccessibleName(label)
        button.setToolTip(label)
        button.clicked.connect(action)
        return button

    def _layout_children(self):
        """页眉保持固定高度，正文网页负责绘制翻页和底部信息。"""
        top = self.titleBar.height()
        self._header.setGeometry(0, top, self.width(), _HEADER_HEIGHT)
        if hasattr(self, '_book_shelf'):
            self._book_shelf.setGeometry(0, top, max(1, self.width()),
                                         max(1, self.height() - top))
        if not self._ebook_mode or self._current_book_id:
            view = self.web if self._resize_preview.isHidden() else self._resize_preview
            moved = view is self.web and self.web.y() != top + _HEADER_HEIGHT
            view.setGeometry(
                0, top + _HEADER_HEIGHT,
                max(1, self.width()),
                max(1, self.height() - top - _HEADER_HEIGHT),
            )
            if moved and self._web_ready:
                self._js(f'setReaderTop({self.web.y()})')
        self.titleBar.raise_()   # 标题栏（含三按钮）盖在正文之上可点

    def _on_load_started(self):
        self._web_ready = False
        self._close_reader_popups()

    def _on_load_finished(self, ok):
        """网页加载完成，下发最新正文和当前朗读句。"""
        if not ok:
            print('[READER] web load failed')
            return
        self._web_ready = True
        self._js(f'setReaderTop({self.web.y()})')
        self._push_theme()
        self._push_typography()
        self._apply_columns()
        self._refresh_title()
        self._refresh_items()

    # ── JS 调用助手 ──
    def _js(self, code):
        if hasattr(self, 'web'):
            self.web.page().runJavaScript(code)

    def _push_theme(self):
        t = self._theme
        payload = json.dumps({
            'bg': _rgb(t['bg']), 'text': _rgb(t['text']),
            'hl': _rgb(t['hl']), 'faint': _rgb(t['faint']),
            'weight': t.get('weight', 400),
        })
        self._js(f"setTheme({payload})")

    def _apply_columns(self, resize_request=0):
        """应用单/双页：窗口宽 < 屏幕宽 * 比例 时强制单页。"""
        if self.web.isHidden() or (
            not resize_request and not self._resize_preview.isHidden()
        ):
            return
        cols = self._reader_settings['columns']
        try:
            screen = QApplication.screenAt(self.frameGeometry().center()) or QApplication.primaryScreen()
            screen_w = screen.geometry().width()
            if self.width() < screen_w * READER_SINGLE_PAGE_RATIO:
                cols = 1
        except Exception:
            pass
        self._js(f"setColumns({cols}, {self.web.width()}, {self.web.height()}, {resize_request})")

    def _on_page_changed(self, cur, total):
        self._page_cur = cur
        self._page_total = total

    # ═══════════════════════════════════════════════════
    #  窗口行为：关闭 = 隐藏（关阅读器不关桌宠）
    # ═══════════════════════════════════════════════════

    def closeEvent(self, event):
        """点系统关闭按钮时不退出，只隐藏窗口。"""
        self._save_book_progress()
        event.ignore()
        self.hide()

    # ═══════════════════════════════════════════════════
    #  历史记录界面（点标题打开，仿 macOS 全局搜索）
    # ═══════════════════════════════════════════════════

    def _update_header_hover(self):
        point = self.mapFromGlobal(QCursor.pos())
        popup_open = bool(self._popup_kind)
        hovered = (self.isActiveWindow() and 0 <= point.x() < self.width()
                   and 0 <= point.y() < self._header.geometry().bottom() + 1)
        active = hovered or popup_open
        if active != self._header_active:
            self._header_active = active
            self._update_header()

    def _update_header(self):
        showing_shelf = self._ebook_mode and not self._current_book_id
        self._header.setVisible(not showing_shelf)
        self._normal_title.setVisible(not self._ebook_mode)
        self._ebook_title.setVisible(bool(self._current_book_id))
        self._page_bookmark_button.setVisible(bool(self._current_book_id))
        fade = self._header_fade
        if showing_shelf:
            fade.stop()
            fade.setCurrentTime(0)
        elif fade.currentValue() == float(self._header_active):
            fade.stop()
        else:
            fade.setDirection(QAbstractAnimation.Forward if self._header_active else QAbstractAnimation.Backward)
            fade.start()
        self._update_header_tool_visibility()
        red, green, blue = self._theme['text']
        self._header.setStyleSheet(f"""
            #readerTitle {{ color: rgba({red},{green},{blue},143);
                            border: 0; background: transparent; font: bold 13px "Microsoft YaHei"; }}
            #readerTitle:hover {{ color: rgb({red},{green},{blue}); }}
        """)
        if not showing_shelf:
            self._center_title()

    def _set_header_tools_opacity(self, opacity):
        for tool in self._header_tools:
            tool.graphicsEffect().set_opacity(opacity)

    def _update_header_tool_visibility(self):
        showing_reader = not self._ebook_mode or bool(self._current_book_id)
        visible = showing_reader and (self._header_active or self._header_fade.currentValue() > 0)
        for tool in self._header_tools:
            tool.setAttribute(Qt.WA_TransparentForMouseEvents, not self._header_active)
            tool.setVisible(visible and (tool is self._reading_tools or bool(self._current_book_id)))

    def _show_text_settings(self):
        themes = []
        for name, label in (('original', '原始'), ('dark', '安静'), ('paper', '纸张'),
                            ('bold', '粗体'), ('calm', '平静'), ('light', '专注')):
            theme = READER_THEMES[name]
            themes.append((name, label, _rgb(theme['bg']), _rgb(theme['text']), theme.get('weight', 400)))
        self._open_popup('settings', self._reading_tools, {
            'themes': themes, 'fonts': [(name, label) for name, (label, _) in _READER_FONTS.items()],
            'settings': self._reader_settings, 'defaults': _READER_DEFAULTS, 'ranges': _READER_RANGES,
        }, 'right')

    def _toggle_history(self):
        self._open_popup('history', self._normal_title, self._history_rows(''), 'center')

    @staticmethod
    def _history_time(stamp):
        moment = datetime.fromtimestamp(stamp)
        days = (datetime.now().date() - moment.date()).days
        clock = moment.strftime('%H:%M')
        if days == 0:
            return f'今天 {clock}'
        if days == 1:
            return f'昨天 {clock}'
        return f'{moment.month}月{moment.day}日 {clock}'

    def _history_rows(self, keyword):
        keyword = keyword.strip()
        folded = keyword.casefold()
        records = self.engine.list_records(self._history_source or None)
        current = self.engine.display_record_id
        return {
            'source': self._history_source,
            'keyword': keyword,
            'rows': [{
                'id': record.record_id,
                'source': record.source,
                'title': record.preview(90, keyword) or '（空记录）',
                'time': self._history_time(record.created_at),
                'charCount': reader_character_count(
                    record.display_md or ''.join(segment['text'] for segment in record.segments),
                    markdown=bool(record.display_md) and record.source != 'ocr',
                ),
                'interrupted': record.interrupted_at_seq is not None,
                'current': record.record_id == current,
            } for record in records
                if not folded or folded in record.title.casefold()
                or folded in record.display_md.casefold()],
        }

    # ═══════════════════════════════════════════════════
    #  engine view hooks（被引擎广播回调）
    # ═══════════════════════════════════════════════════

    def on_segments_added(self, new_seqs):
        """新气泡到达：刷新正文（同一条记录流式增长，保住当前页不跳回第一页）。"""
        if not self._ebook_mode:
            self._refresh_items(keep_pos=True)

    def on_input_added(self):
        if self._ebook_mode:
            self._leave_ebook_mode()

    def on_display_changed(self):
        """当前篇原文有更新（流式增长）：重渲染富文本（保位，不跳回第一页）。"""
        if not self._ebook_mode:
            self._refresh_items(keep_pos=True)

    def on_record_changed(self, record_id):
        if self._ebook_mode:
            if record_id != self._ebook_record_id:
                self._normal_record_id = record_id
                self.on_idle()
            return
        self._refresh_title()
        self._refresh_items()

    def on_advance(self, seq, animate_from):
        if self._web_ready and (not self._ebook_mode or
                                self.engine.record_id_of_seq(seq) == self._ebook_record_id):
            self._js(f"highlight({seq})")

    def on_idle(self):
        if self._web_ready:
            self._js("highlight(null)")

    def on_reset_for_replay(self):
        self.on_idle()

    def _refresh_items(self, keep_pos=False):
        if not self._web_ready:
            return
        if self._ebook_mode:
            if self._book_render:
                body, anchors = self._book_render
                payload = json.dumps([body, anchors, False, None, self._ebook_record_id, self._book_position])
                self._js(f'setRichContent(...{payload})')
            return
        record = self.engine.current_record()
        display_md = record.display_md if record is not None else self.engine.display_md
        segments = record.segments if record is not None else self.engine.items
        seq = self.engine.cur_seq()
        if record is not None and self.engine.record_id_of_seq(seq) != record.record_id:
            seq = None

        position = json.dumps(keep_pos)
        active_seq = json.dumps(seq)
        if display_md:
            if record is not None and record.source == 'ocr':
                result = render_ocr(display_md, segments)
            else:
                result = render_reader(
                    display_md, segments,
                    preserve_line_breaks=record is not None and record.source == 'clipboard',
                )
            body = json.dumps(result['html'])
            anchors = json.dumps(result['segs'])
            self._js(f"setRichContent({body}, {anchors}, {position}, {active_seq})")
        else:
            items = json.dumps([{'seq': item['seq'], 'text': item['text']} for item in segments])
            self._js(f"setContent({items}, {position}, {active_seq})")

    def _refresh_title(self):
        """标题栏显示当前记录标题（来源 emoji + 正文前 15 字）。"""
        if self._ebook_mode:
            self.set_title(self._book_document.title if self._book_document else '电子书')
            return
        rec = self.engine.current_record()
        title = rec.title if rec is not None else "阅读器"
        self.set_title(title)

    # ═══════════════════════════════════════════════════
    #  外观绘制（整窗底色 + 底部居中真实页码；标题由系统标题栏显示）
    # ═══════════════════════════════════════════════════

    def paintEvent(self, event):
        # UI 就绪前（基类构造期可能触发重绘），交给基类，不碰未初始化的主题
        if not hasattr(self, '_theme'):
            super().paintEvent(event)
            return
        t = self._theme
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        # 整窗填同一底色（含标题栏那一条）：qframelesswindow 标题栏是透明叠层，
        # 底色透上来，于是标题栏与正文背景天然一致（不再露出 Qt 默认灰白）。
        # WebView 背景也设了透明，加载期同样透出此底色，不会白闪。
        showing_shelf = self._ebook_mode and not self._current_book_id
        p.fillRect(self.rect(), QColor('#ffffff') if showing_shelf else QColor(*t['bg']))

        p.end()

    def nativeEvent(self, event_type, message):
        if hasattr(self, '_header_timer') and bytes(event_type) == b'windows_generic_MSG':
            msg = MSG.from_address(int(message))
            code = msg.message
            if code == win32con.WM_NCHITTEST and not self.isMaximized() and not self.isFullScreen():
                hit = self._resize_edge(msg)
                if hit:
                    return True, hit
            elif code == _WM_ENTERSIZEMOVE:
                self._close_reader_popups()
            elif code == _WM_SIZING and not self._book_shelf.isVisible() and self.web.isVisible():
                if not self._resize_preview.isHidden():
                    self._show_resize_preview()
                elif self._web_ready:
                    self._start_resize_preview()
            elif code == _WM_EXITSIZEMOVE:
                if self._resize_preview.isHidden():
                    self._apply_columns()
                else:
                    self._prepare_resize_frame()
        return super().nativeEvent(event_type, message)

    def _resize_edge(self, msg):
        if not msg.hWnd:
            return 0
        screen_point = (c_short(msg.lParam).value, c_short(msg.lParam >> 16).value)
        horizontal, vertical = win32gui.ScreenToClient(msg.hWnd, screen_point)
        _, _, width, height = win32gui.GetClientRect(msg.hWnd)
        border = round(_RESIZE_BORDER * self.devicePixelRatioF())
        column = 0 if horizontal < border else 2 if horizontal >= width - border else 1
        row = 0 if vertical < border else 2 if vertical >= height - border else 1
        return (
            (win32con.HTTOPLEFT, win32con.HTTOP, win32con.HTTOPRIGHT),
            (win32con.HTLEFT, 0, win32con.HTRIGHT),
            (win32con.HTBOTTOMLEFT, win32con.HTBOTTOM, win32con.HTBOTTOMRIGHT),
        )[row][column]

    def _start_resize_preview(self):
        self._close_reader_popups()
        snapshot = self.web.grab()
        if snapshot.isNull():
            return
        size = snapshot.size() / (8 * snapshot.devicePixelRatio())
        self._resize_preview.setPixmap(snapshot.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self._resize_preview.setGeometry(self.web.geometry())
        self._resize_preview.raise_()
        self._show_resize_preview()
        self._resize_preview.repaint()

    def _show_resize_preview(self):
        self._js('beginResize()')
        self._resize_preview.show()
        if self.web.hasFocus():
            self._resize_preview.setFocus(Qt.OtherFocusReason)
        self.web.hide()

    def _finish_resize_preview(self):
        if self._resize_preview.isHidden():
            return
        self.web.setGeometry(self._resize_preview.geometry())
        self.web.show()
        if self.focusWidget() is self._resize_preview:
            self.web.setFocus(Qt.OtherFocusReason)
        self._resize_preview.hide()

    def _prepare_resize_frame(self):
        target = self._resize_preview.geometry()
        self.web.setGeometry(target.translated(0, self.height()))
        self.web.show()
        self._resize_request += 1
        self._js(f'setReaderTop({target.y()})')
        self._apply_columns(self._resize_request)

    def _resize_frame_ready(self, request):
        if request == self._resize_request and self.web.isVisible():
            self._finish_resize_preview()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 基类构造期（setTitleBar/首次 resize）可能先触发本事件，
        # 此时 web 尚未建好，先放行不碰子控件。
        if not hasattr(self, 'web'):
            return
        if self._popup_kind == 'arrangement':
            self._close_reader_popups()
        self._layout_children()
        if self._resize_preview.isHidden():
            self._apply_columns()
        elif not self.web.isHidden():
            self._prepare_resize_frame()
        self._center_title()

    def showEvent(self, event):
        """窗口真正显示时（双击桌宠唤起）重新布局 + 让网页重排版。"""
        super().showEvent(event)
        if hasattr(self, '_header_timer'):
            self._header_timer.start()
            self._layout_children()
            self._apply_columns()

    def hideEvent(self, event):
        if hasattr(self, '_header_timer'):
            self._header_timer.stop()
            self._finish_resize_preview()
            self._close_reader_popups()
        super().hideEvent(event)

    def _close_reader_popups(self):
        if not self._popup_kind:
            return
        arrangement = self._popup_kind == 'arrangement'
        self._popup_kind = ''
        self._popup_anchor = None
        QApplication.instance().removeEventFilter(self)
        if arrangement:
            self._book_shelf.hide_arrangement()
        elif self._web_ready:
            self._js('hideReaderPopup()')

    # ═══════════════════════════════════════════════════
    #  对外设置接口（第 5 步文字设置面板会调）
    # ═══════════════════════════════════════════════════

    @staticmethod
    def _validated_reader_settings(values):
        settings = _READER_DEFAULTS.copy()
        for key, choices in _READER_CHOICES.items():
            value = values.get(key)
            if type(value) is type(settings[key]) and value in choices:
                settings[key] = value
        for key, (minimum, maximum, _) in _READER_RANGES.items():
            value = values.get(key)
            if type(value) is int:
                settings[key] = max(minimum, min(maximum, value))
        return settings

    def _change_reader_settings(self, **changes):
        previous = self._reader_settings
        settings = self._validated_reader_settings({**previous, **changes})
        if settings == previous:
            return
        self._reader_settings = settings
        if settings['theme'] != previous['theme']:
            self._theme = READER_THEMES[settings['theme']]
            self._push_theme()
            if self._popup_kind == 'settings':
                self._js(f"setPopupColors({json.dumps(self._theme['bg'])}, {json.dumps(self._theme['text'])})")
            self._apply_titlebar_theme()
            self.update()
        if any(settings[key] != previous[key] for key in (*_READER_RANGES, 'font')):
            self._push_typography()
        if settings['columns'] != previous['columns']:
            self._apply_columns()
        set_reader_settings(settings)

    def _push_typography(self):
        settings = self._reader_settings
        typography = {key: settings[key] for key in _READER_RANGES}
        typography['font'] = _READER_FONTS[settings['font']][1]
        self._js(f'setReaderTypography({json.dumps(typography)})')

    def set_theme(self, name):
        """切换文字主题。"""
        self._change_reader_settings(theme=name)

    def _apply_titlebar_theme(self):
        """让标题栏文字色 + 三按钮配色随主题走。

        浅色背景用深色按钮/字，深色背景用浅色按钮/字，
        否则深色主题下黑按钮会糊在深背景上看不见。
        qframelesswindow 的标题栏是叠在窗口顶部的子控件，背景透明，
        透出 paintEvent 画的客户区背景色，所以这里只改前景色即可。
        """
        t = self._theme
        showing_shelf = self._ebook_mode and not self._current_book_id
        text_c = QColor('#1d1d1f') if showing_shelf else QColor(*t['text'])
        self._update_header()
        background = QColor(*t['bg']).name()
        for button, icon in ((self._toc_button, 'contents'), (self._bookmark_button, 'bookmark-list')):
            button.setIcon(reader_icon(icon, text_c.name()))
            button.set_background(background)
        self._text_button.setIcon(reader_icon('text-size', text_c.name()))
        self._reading_tools.set_background(background)
        self._sync_page_bookmark()
        # 三按钮：normal 用正文色，hover/pressed 给一点对比底色
        faint = QColor('#96969b') if showing_shelf else QColor(*t['faint'])
        for btn in (self.titleBar.minBtn, self.titleBar.maxBtn):
            if btn is None:
                continue
            try:
                btn.setNormalColor(text_c)
                btn.setHoverColor(text_c)
                btn.setHoverBackgroundColor(QColor(faint.red(), faint.green(),
                                                   faint.blue(), 60))
                btn.setPressedColor(text_c)
                btn.setPressedBackgroundColor(QColor(faint.red(), faint.green(),
                                                     faint.blue(), 90))
            except Exception:
                pass
        self.titleBar.closeBtn.setNormalColor(text_c)

    def set_font_size(self, size):
        """调整正文字号（网页重排版，不影响 engine 切分）。"""
        self._change_reader_settings(size=size)

    def set_columns(self, n):
        """设置单/双页偏好（仍受 70% 强制单页约束）。"""
        self._change_reader_settings(columns=2 if n == 2 else 1)

    def set_title(self, title):
        self._title = title or "阅读器"
        self.setWindowTitle(self._title)
        self._center_title()
        self.update()

    def _center_title(self):
        title = self._ebook_title if self._ebook_mode else self._normal_title
        self._header.layout().activate()
        text = title.fontMetrics().elidedText(self._title, Qt.ElideRight, max(1, title.width() - 8))
        title.setText(text)
        hint = self._title if text != self._title else ''
        if self._ebook_mode:
            hint = f'{hint}\n双击标题返回书库' if hint else '双击标题返回书库'
        title.setToolTip(hint)

    # ═══════════════════════════════════════════════════
    #  翻页（4b：←/→ 打断朗读、从新页第一句念起）
    # ═══════════════════════════════════════════════════

    def page_turn(self, direction):
        """翻页并从新页第一句开始念（4b 核心，←=-1 / →=+1）。

        「翻页」= 把朗读位置往后/往前挪一页（网页 pageTurn 统一了单/双页语义：
        单页每按翻一整页；双页读左页→按→读右页(不翻页)，读右页→按→左右一起翻）。
        网页 pageTurn(dir) 先落地视觉翻页 + 双页变淡，返回目标页「最上方那句」的 seq
        （跨页半句也从它整句念起——用户确认规则）；到头/空白页返回 null → 不动作。
        拿到 seq 后 replay_from 从它排队重念（打断当前朗读，符合需求）。
        """
        if (not self._web_ready or not self._resize_preview.isHidden()
                or (self._ebook_mode and not self._current_book_id)):
            return
        record_id = self.engine.display_record_id
        d = 1 if direction > 0 else -1
        # runJavaScript 异步取返回值：JS 里已完成视觉翻页，回调只负责触发朗读
        self.web.page().runJavaScript(
            f"pageTurn({d})",
            lambda seq: self._on_page_turned(record_id, seq),
        )

    def _on_page_turned(self, record_id, seq):
        """网页翻页回调：seq 为该页第一句（None=到头/空白页不动作）→ 从它重念。"""
        if record_id != self.engine.display_record_id or seq is None:
            return
        try:
            self._jump_to_seq(int(seq))
        except (TypeError, ValueError):
            pass

    def next_page(self):
        self.page_turn(1)

    def prev_page(self):
        self.page_turn(-1)

    def play_current_page(self):
        """从阅读器当前页的第一句开始念（空格空闲时按当前页开始播放，不从头）。

        当前页第一句是网页里的状态（页码在 JS），故 runJavaScript 异步问网页拿 seq，
        回调里 replay_from。跨页半句同样从「碰到本页顶那句」的整句开头念。
        网页没就绪 / 当前页无句子（None）→ 回退引擎默认（toggle_pause 从头念），
        保证任何情况下按空格都有反应。"""
        if self._ebook_mode and not self._current_book_id:
            return
        if self._ebook_mode:
            self.engine.select_book_segments()
        record_id = self.engine.display_record_id
        if not self._web_ready:
            self._on_play_current_page(record_id, None)
            return
        self.web.page().runJavaScript(
            "firstSeqOnCurrentPage()",
            lambda seq: self._on_play_current_page(record_id, seq),
        )

    def _on_play_current_page(self, record_id, seq):
        if record_id != self.engine.display_record_id:
            return
        if seq is None and self._ebook_mode:
            return
        if seq is None:
            # 当前页取不到句子（极早期/空白页）→ 回退引擎默认（从头念）
            self.engine.toggle_pause()
            return
        try:
            self.engine._tts_paused = False
            self._jump_to_seq(int(seq))
        except (TypeError, ValueError):
            self.engine.toggle_pause()

    def toggle_ebook_mode(self):
        """长按空格切换普通阅读器和电子书模式。"""
        if self._ebook_mode:
            self._leave_ebook_mode(return_to=self._normal_record_id)
            return
        self._normal_record_id = self.engine.display_record_id
        self._book_shelf.show_library()
        self.show_book_shelf()

    def _leave_ebook_mode(self, *, return_to=None):
        self._close_reader_popups()
        self._save_book_progress()
        self._ebook_mode = False
        self._current_book_id = None
        self._book_document = None
        self._book_render = None
        self._ebook_record_id = None
        self._book_shelf.hide()
        self._resize_preview.hide()
        self.web.show()
        self._apply_titlebar_theme()
        self.engine.close_book_segments(return_to)
        self._layout_children()
        self._apply_columns()
        self._refresh_title()
        self._refresh_items()

    def show_book_shelf(self):
        self._close_reader_popups()
        self._save_book_progress()
        self.engine.close_book_segments(self._normal_record_id)
        self._ebook_mode = True
        self._current_book_id = None
        self._book_document = None
        self._book_render = None
        self._ebook_record_id = None
        self._resize_preview.hide()
        self._book_shelf.show()
        self._book_shelf.setFocus(Qt.OtherFocusReason)
        self.web.hide()
        self._page_cur = 0
        self._page_total = 0
        self._apply_titlebar_theme()
        self.set_title('电子书')
        self._layout_children()
        self.update()

    def open_book(self, book_id):
        entry = self._book_store.get(book_id)
        if entry is None or not os.path.isfile(entry.path):
            return False
        try:
            document = load_book(entry.path)
            chapters = []
            anchors = []
            texts = []
            sections = []
            toc_starts = {chapter_id for chapter_id, _, _ in document.toc}
            block_offset = 0
            for chapter in document.chapters:
                chapter_id = chapter.chapter_id
                sections.append((chapter_id, len(texts), not toc_starts or chapter_id in toc_starts))
                result = render_reader(chapter.text, (), book_segments=texts,
                                       block_offset=block_offset, book_images=document.images)
                body = result['html']
                chapters.append(f'<section data-book-chapter="{escape(chapter.chapter_id)}">{body}</section>')
                anchors.extend(result['segs'])
                block_offset += result['blocks']
            if not any(chapter.text.strip() for chapter in document.chapters):
                raise ValueError('此书没有可显示的正文')
        except Exception as exc:
            QMessageBox.warning(self, '无法打开电子书', str(exc))
            return False
        self._close_reader_popups()
        self._save_book_progress()
        self._ebook_mode = True
        normal_record = self._normal_record_id
        record = self.engine.open_book_segments(texts, sections, chapter_id=entry.progress.get('chapter_id'))
        self._normal_record_id = normal_record
        for anchor in anchors:
            anchor['seq'] = record.segments[anchor['seq']]['seq']
        self._book_render = (''.join(chapters), anchors)
        self._current_book_id = book_id
        self._book_document = document
        self._ebook_record_id = record.record_id
        self._book_position = dict(entry.progress)
        self._book_store.mark_opened(book_id)
        self._book_store.save()
        self._book_shelf.hide()
        self.web.show()
        self._sync_page_bookmark()
        self._apply_titlebar_theme()
        self._layout_children()
        self._apply_columns()
        self._refresh_title()
        self._refresh_items()
        return True

    def _save_book_progress(self):
        self._book_save_timer.stop()
        self._book_store.save()

    def _book_position_changed(self, session, position):
        if session == self._ebook_record_id and self._current_book_id:
            self._book_position = position
            self._sync_page_bookmark()
            if self.engine.cur_idx < 0 or self.engine.display_record_id != session:
                self.engine.select_book_chapter(position.get('chapter_id'))
            self._book_store.set_progress(self._current_book_id, position)
            if not self._book_save_timer.isActive():
                self._book_save_timer.start(1000)

    def _jump_book_position(self, position):
        if self._web_ready:
            if self.engine.display_record_id == self._ebook_record_id:
                self.engine.stop_all()
            self.engine.select_book_chapter(position.get('chapter_id'))
            self._js(f'jumpInBook({json.dumps(position)})')

    def _jump_to_seq(self, seq):
        if self._ebook_mode:
            if not self._ebook_record_id or self.engine.record_id_of_seq(seq) != self._ebook_record_id:
                return
        elif seq not in self.engine.display_seqs():
            return
        self.engine.replay_from(seq)

    def accepts_reader_shortcuts(self):
        return self.isActiveWindow() and not self.has_text_input_focus()

    def has_text_input_focus(self):
        return (bool(self._popup_kind)
                or (self.isActiveWindow() and isinstance(QApplication.focusWidget(), QLineEdit)))

    def handle_play_shortcut(self):
        if self._ebook_mode and self.isActiveWindow():
            if self._current_book_id:
                if self.engine.display_record_id == self._ebook_record_id and self.engine.cur_idx >= 0:
                    self.engine.toggle_pause()
                else:
                    self.play_current_page()
            return True
        return False

    def switch_normal_record(self, direction):
        if not self._ebook_mode:
            self.engine.switch_record(direction)

    def shutdown(self):
        self._save_book_progress()

    def _show_toc(self):
        if self._book_document is not None:
            self._open_popup('toc', self._toc_button, {
                'entries': self._book_document.toc, 'chapter': self._book_position.get('chapter_id'),
                'session': self._ebook_record_id,
            }, 'left')

    def eventFilter(self, watched, event):
        if getattr(self, '_popup_kind', ''):
            arrangement = self._popup_kind == 'arrangement'
            if watched is self and event.type() == QEvent.WindowDeactivate:
                self._close_reader_popups()
            elif arrangement and event.type() == QEvent.KeyPress and event.key() == Qt.Key_Escape:
                self._close_reader_popups()
                return True
            elif event.type() == QEvent.MouseButtonPress:
                point = self.mapFromGlobal(event.globalPos())
                target = self.childAt(point)
                popup = self._book_shelf.arrangement_panel if arrangement else self.web
                in_popup = target is popup or (target is not None and popup.isAncestorOf(target))
                anchor = self._popup_anchor
                in_button = anchor.rect().contains(anchor.mapFrom(self, point))
                if not in_popup and not in_button:
                    self._close_reader_popups()
                    if arrangement and self._book_shelf.geometry().contains(point):
                        return True
        return super().eventFilter(watched, event)

    def _show_bookmarks(self):
        if not self._ebook_mode or not self._current_book_id:
            return
        book = self._book_store.get(self._current_book_id)
        if book is None:
            return
        self._open_popup('bookmarks', self._bookmark_button, book.bookmarks, 'left')

    def _show_arrangement(self):
        shelf = self._book_shelf
        if self._popup_kind == 'arrangement':
            self._close_reader_popups()
        elif shelf.isVisible() and shelf.arrangement.isVisible():
            self._close_reader_popups()
            self._popup_kind = 'arrangement'
            self._popup_anchor = shelf.arrangement
            QApplication.instance().installEventFilter(self)
            shelf.show_arrangement()

    def _select_arrangement(self, value):
        self._close_reader_popups()
        self._book_shelf.select_arrangement(value)

    def _open_popup(self, kind, anchor, data, align):
        toggle = self._popup_kind == kind
        self._close_reader_popups()
        if (toggle or not self._web_ready or not self._resize_preview.isHidden()
                or not self.web.isVisible()):
            return
        self._popup_kind = kind
        self._popup_anchor = anchor
        self._popup_request += 1
        request = self._popup_request
        QApplication.instance().installEventFilter(self)
        origin = anchor.mapTo(self, anchor.rect().topLeft()) - self.web.pos()
        params = [request, kind, data, [origin.x(), anchor.width(), align],
                  self._theme['bg'], self._theme['text'], *get_reader_glass()]

        def opened(ok):
            if request != self._popup_request or self._popup_kind != kind:
                return
            if not ok:
                self._close_reader_popups()
            else:
                self.web.setFocus(Qt.PopupFocusReason)

        self.web.page().runJavaScript(f'showReaderPopup(...{json.dumps(params)})', opened)

    def _popup_action(self, request, action, value):
        kind = self._popup_kind
        if not kind or request != self._popup_request:
            return
        if action in ('close', 'escape'):
            anchor = self._popup_anchor
            self._close_reader_popups()
            if action == 'escape':
                anchor.setFocus(Qt.PopupFocusReason)
        elif kind == 'toc' and action == 'jump':
            if self._book_document is not None and 0 <= value < len(self._book_document.toc):
                chapter = self._book_document.toc[value][0]
                self._close_reader_popups()
                self._jump_book_position({'chapter_id': chapter})
        elif kind == 'bookmarks':
            self._bookmark_popup_action(action, value)
        elif kind == 'history':
            if action == 'filter':
                self._history_source, keyword = value
                rows = self._history_rows(keyword)
                self._js(f'updateHistoryRows({request}, {json.dumps(rows)})')
            elif action == 'record':
                self._close_reader_popups()
                self.engine.open_record(value)
        elif kind == 'settings':
            if action == 'size':
                self.set_font_size(value)
            elif action == 'columns':
                self.set_columns(value)
            elif action == 'theme':
                self.set_theme(value)
            elif action == 'typography':
                key, setting = value
                if key in ('line_spacing', 'letter_spacing', 'margin', 'font'):
                    self._change_reader_settings(**{key: setting})
            elif action == 'reset':
                self._change_reader_settings(**_READER_DEFAULTS)

    def _bookmark_popup_action(self, action, value):
        if action == 'add':
            if self._add_page_bookmark():
                self._close_reader_popups()
            return
        book = self._book_store.get(self._current_book_id)
        bookmark = next((item for item in book.bookmarks if item.get('id') == value), None) if book else None
        if bookmark is None:
            return
        if action == 'jump':
            self._close_reader_popups()
            self._jump_book_position(bookmark)
        elif action == 'delete':
            self._book_store.remove_bookmark(self._current_book_id, value)
            self._book_store.save()
            self._sync_page_bookmark()
            self._js(f'updateBookmarkRows({self._popup_request}, {json.dumps(book.bookmarks)})')

    def _current_page_bookmark(self):
        book = self._book_store.get(self._current_book_id)
        position = self._book_position
        if book and 'block' in position:
            keys = ('chapter_id', 'block', 'offset', 'image')
            return next((bookmark for bookmark in book.bookmarks
                         if all(bookmark.get(key) == position.get(key) for key in keys)), None)
        return None

    def _add_page_bookmark(self):
        position = self._book_position
        if not self._current_book_id or 'block' not in position:
            return False
        if self._current_page_bookmark() is None:
            title = next((title for chapter, title, _ in self._book_document.toc
                          if chapter == position['chapter_id']), '')
            label = ' · '.join(dict.fromkeys(part for part in (title, position.get('label')) if part))
            self._book_store.add_bookmark(self._current_book_id, position,
                                          label or f'第 {self._page_cur or 1} 页附近')
            self._book_store.save()
            self._sync_page_bookmark()
        return True

    def _toggle_page_bookmark(self):
        bookmark = self._current_page_bookmark()
        if bookmark is None:
            self._add_page_bookmark()
            return
        self._book_store.remove_bookmark(self._current_book_id, bookmark['id'])
        self._book_store.save()
        self._sync_page_bookmark()

    def _sync_page_bookmark(self):
        saved = self._current_page_bookmark() is not None
        button = self._page_bookmark_button
        color = QColor(*self._theme['text']).name()
        button.setIcon(reader_icon('bookmark-filled' if saved else 'bookmark', color))
        label = '移除当前页书签' if saved else '添加当前页书签'
        button.setAccessibleName(label)
        button.setToolTip(label)
