# -*- coding: utf-8 -*-
"""桌宠主窗口 PetWindow。

PyQt5 透明无边框置顶窗口。第四阶段第 1 步重构：
  - 播放状态机（气泡数据列表 / 待播队列 / 当前下标 / TTS 排队推进 / 暂停 / 重播）
    已抽到 core/playback_engine.py，由桌宠和阅读器共用。
  - 本窗口只负责【渲染】：常驻气泡控件、统一 _relayout()、打字机、悬停展开/收起、
    滚轮浏览+回弹、切换动画、来源图标。播放推进通过实现 engine 的 view hooks 回调完成。

★ engine 决定「什么时候轮到哪条、什么时候请求 TTS」；本窗口决定「长什么样」。
  渲染/滚动/动画逻辑与重构前完全一致，未改动。
"""

import os
import json
import traceback
import urllib.request
from PyQt5.QtWidgets import QApplication, QWidget, QLabel
from PyQt5.QtGui import QColor, QPainter, QFont, QCursor
from PyQt5.QtCore import (
    Qt, QTimer, QPropertyAnimation, QEasingCurve,
    pyqtProperty, QRect, QPoint, QEvent,
)

from core.app_config import get_bubble_appearance, set_bubble_appearance
from core.playback_engine import PlaybackEngine
from .bubble_frontend import BubbleFrontend
from .constants import (
    FRAME_SIZE, WINDOW_W, WINDOW_H, BUBBLE_W,
    POLL_INTERVAL, TYPEWRITER_MS, PANEL_GAP, SERVER,
)
from .widgets import (
    DialogBubble, SettingsButton, InfoOverlay, BubbleArea, MouseLabel,
)


_CLASSIC_EMOJI = {'agent': '🤖', 'clipboard': '📋', 'ocr': '🔍'}
_IDLE_EMOJI = '💬'


class PetWindow(QWidget):
    """PyQt5 透明桌宠主窗口（渲染层 + engine view hooks）"""

    def __init__(self, engine=None):
        super().__init__()

        # 透明无边框置顶
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedSize(WINDOW_W, WINDOW_H)

        # 拖动相关
        self._drag_pos = QPoint()

        # ── 共享播放核心（桌宠/阅读器共用）──
        # 本窗口作为 engine 的一个视图订阅者（鸭子类型：实现 on_* 系列回调）。
        # engine 推进时广播给所有订阅视图（桌宠 + 将来的阅读器），天然同步。
        self.engine = engine or PlaybackEngine()
        self.engine.add_view(self)
        self.tts = self.engine.tts   # 兼容别名（外观/调试用）

        # ── 阅读器联动（#4/#5）──
        # 阅读器窗口由 main.py 创建并注入；桌宠不负责创建它。
        self._reader = None            # ReaderWindow 实例（set_reader 注入）
        self._reader_active = False    # 阅读器在前台 → 桌宠气泡隐藏（TTS 仍照常推进）

        # ── 常驻气泡控件（渲染层；数据在 engine._items）──
        self._bubbles = {}         # seq -> DialogBubble（常驻控件，不销毁）

        # ── 历史面板（悬停展开）渲染状态 ──
        self._expanded = False     # 悬停展开历史
        self._collapsing = False   # 展开→收起过渡中（视觉还在渐隐，逻辑已切回收起）
        self._user_scrolled = False # 用户手动滚动了历史面板
        self._scroll = 0           # 展开时的滚轮偏移
        self._scroll_min = 0       # 滚动下限（负值，看到最后一条）
        self._scroll_max = 0       # 滚动上限（正值，看到第一条）
        self._bounce_timer = QTimer()  # 过滚回弹定时器（单次）
        self._bounce_timer.setSingleShot(True)
        self._bounce_timer.timeout.connect(self._bounce_back)

        # ── 打字机 ──
        self._typewriter = QTimer()
        self._typewriter.timeout.connect(self._tick_typewriter)

        # ── 状态（label 用，由后端 /state 轮询驱动）──
        self._pet_state = "idle"       # idle | thinking | reading | ...
        self._state_info = {"model": "--", "turn": 0, "tokens": {"input": 0, "output": 0}}

        # ── 构建界面 ──
        self._setup_ui()

        # ── 后端轮询 ──
        self._poll_timer = QTimer()
        self._poll_timer.timeout.connect(self._poll)
        self._poll_timer.start(POLL_INTERVAL)

        # ── 启动后做一次轮询 ──
        QTimer.singleShot(100, self._poll)

        # ── 定位右下角 ──
        self._position_window()

        self.mouse.raise_()
        self._bubble_frontend = None
        self._bubble_style = 'classic'
        self._bubble_reveal = 0
        self._bubble_anchor = None
        self._classic_position = self.pos()
        self._apply_bubble_appearance(*get_bubble_appearance())

    def paintEvent(self, event):
        """展开历史时 / 收起过渡中：整个窗口画一层肉眼不可见的底色(alpha=1)，
        防止透明像素在 Windows 层面把滚轮事件穿透到桌面。
        收起完成后不画，让透明区域可穿透，不影响正常桌面操作。"""
        if self._bubble_style == 'liquid' or (not self._expanded and not self._collapsing):
            return
        p = QPainter(self)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.fillRect(self.rect(), QColor(0, 0, 0, 1))
        p.end()

    # ═══════════════════════════════════════════════════
    #  engine view hooks（播放推进时被 engine 回调，本窗口负责渲染）
    # ═══════════════════════════════════════════════════

    def on_segments_added(self, new_seqs):
        """新片段到达：为每个新 seq 建常驻气泡控件（数据已在 engine._items）。"""
        if self._bubble_style == 'liquid':
            if self._bubble_frontend.isVisible():
                self._bubble_frontend.refresh()
        else:
            self._ensure_bubbles(new_seqs)

    def on_book_segments_removed(self, seqs):
        for seq in seqs:
            bubble = self._bubbles.pop(seq, None)
            if bubble is not None:
                bubble.hide()
                bubble.deleteLater()

    def on_book_chapter_changed(self):
        if self._bubble_style == 'liquid':
            self._refresh_bubble_record()
            return
        self._typewriter.stop()
        self._bounce_timer.stop()
        if hasattr(self, '_bounce_anim'):
            self._bounce_anim.stop()
        self._user_scrolled = False
        self._scroll = 0
        if self._expanded and not self._reader_active and self._cur_seq() is None:
            self._relayout()

    def _ensure_bubbles(self, seqs):
        """确保给定的每个 seq 都有常驻气泡控件，没有就按需补建。

        ★ 跨重启旧记录修复：本次运行没收到过的句子（如磁盘加载的旧记录、
          历史里打开的早先记录）从未经过 on_segments_added，故 _bubbles 里没有
          它们的控件。展开排版时若直接 _bubbles[seq] 会 KeyError 崩溃。
          这里统一按需补建，文字由 engine.text_of 兜底（_items 没有则查记录仓库）。"""
        for seq in seqs:
            if seq in self._bubbles:
                continue
            b = DialogBubble(seq, self.bubble_area)
            b.set_text(self.engine.text_of(seq))
            b.set_highlight(False)   # 默认灰淡，轮到朗读时才高亮
            b.clicked.connect(self._on_bubble_clicked)
            b.installEventFilter(self)   # 捕获滚轮，防穿透卡死
            b.hide()
            self._bubbles[seq] = b

    def on_advance(self, seq, animate_from):
        """推进到某条（engine 已设好 cur_idx）：按展开/收起/过渡三态渲染。
        与原 _advance_to_next 的 UI 分支完全一致。"""
        if self._bubble_style == 'liquid':
            self._typewriter.stop()
            self._bubble_reveal = 0
            self._bubble_frontend.refresh(start_typing=not self._bubble_frontend.hovered)
            if self._bubble_frontend.hovered:
                self._show_full_bubble()
            else:
                self._typewriter.start(TYPEWRITER_MS)
            return
        self._update_classic_icon()
        self._ensure_bubbles([seq])
        cur = self._bubbles[seq]
        cur.set_highlight(True)

        if self._expanded and not self._collapsing:
            # 展开态：整段显示，不打字机。先刷新高亮显示，TTS 推迟一拍再播，
            # 让界面立刻更新高亮气泡，消除"点了之后卡一会儿才高亮"的体感卡顿
            if self._user_scrolled:
                # 用户正在手动浏览历史：补偿 _scroll，让所有气泡保持原位不动
                self._scroll += PANEL_GAP + cur.height()
            cur.reveal_chars = len(cur.text)
            self._relayout()
            cur.update()
            QTimer.singleShot(0, self.engine.start_speaking)
        elif self._collapsing:
            # 收起过渡中：只更新逻辑状态，不操作 UI 位置。
            # finish_collapse() 会在渐隐动画结束后负责最终放置和显示。
            for s, b in self._bubbles.items():
                if s != seq:
                    b.hide()
            cur.reveal_chars = 0
            cur.set_opacity(1.0)
            cur.hide()  # 暂隐藏，等 finish_collapse 再定位+显示
            self._typewriter.start(TYPEWRITER_MS)
        elif self._reader_active:
            # 阅读器在前台：桌宠气泡全程隐藏，但打字机照常跑（驱动 TTS 推进）。
            # 打字机 tick 里 b.update() 对隐藏控件无害，跑完照常 start_speaking。
            self._hide_all_bubbles()
            cur.reveal_chars = 0
            self._typewriter.start(TYPEWRITER_MS)
        else:
            # 收起态：只显示当前，打字机 + 切换动画
            # 先隐藏除旧气泡外的其它（旧气泡留着做退出动画）
            for s, b in self._bubbles.items():
                if s != seq and s != animate_from:
                    b.hide()
            cur.reveal_chars = 0
            cur.set_opacity(1.0)
            self._place_current_bubble()
            old = self._bubbles.get(animate_from) if animate_from is not None else None
            if old is not None and old is not cur:
                self._animate_switch(old, cur)
            else:
                cur.show()
                cur.raise_()
            self._typewriter.start(TYPEWRITER_MS)

    def on_idle(self):
        """队列播完进入 idle：展开/过渡态重排版，否则隐藏全部气泡。"""
        self.mouse.setText(_IDLE_EMOJI)
        if self._bubble_style == 'liquid':
            self._typewriter.stop()
            self._bubble_reveal = 0
            self._bubble_frontend.refresh()
        elif self._expanded or self._collapsing:
            self._relayout()
        else:
            self._hide_all_bubbles()

    def on_dehighlight(self, seq):
        """某条退居历史，取消高亮。"""
        b = self._bubbles.get(seq)
        if b is not None:
            b.set_highlight(False)

    def on_record_changed(self, record_id):
        """当前显示记录切换（推进到新记录的句子 / 历史里打开某条）：桌宠气泡跟着换。

        需求 §2：桌宠历史只显示当前打开那条记录的气泡，换记录时跟着换。
        - 隐藏所有不属于新记录的气泡（旧记录气泡不残留 → 修「新记录加入后旧气泡还在」）。
        - 阅读器在前台：桌宠不显示气泡。
        - 展开/过渡态：重排版（_relayout 已只排当前记录）。
        - 收起态：新记录里若有正在朗读的高亮句，贴头顶显示；否则不显示（历史里
          打开未朗读的记录 → 收起态桌宠无气泡，符合「打开不自动朗读」）。
        """
        if self._bubble_style == 'liquid':
            self._refresh_bubble_record()
            return
        self._update_classic_icon()

        seqs = self._visible_seqs()
        # ★ 朗读中手动切记录 = 取消朗读（引擎已 stop_playback）：停打字机 + 清掉
        #   所有旧高亮，否则被取消那句的高亮/打字机会残留在桌宠上。
        self._typewriter.stop()
        for b in self._bubbles.values():
            b.set_highlight(False)
        # 切记录后用户滚动偏移失效，归零（避免新记录沿用旧记录的滚动位置）
        self._user_scrolled = False
        self._scroll = 0
        vis = set(seqs)
        for s, b in self._bubbles.items():
            if s not in vis:
                b.hide()
        if self._reader_active:
            self._hide_all_bubbles()
            return
        if self._expanded or self._collapsing:
            self._relayout()
        else:
            cur_seq = self._cur_seq()
            if cur_seq is not None and cur_seq in vis:
                self._place_current_bubble()
                cur = self._bubbles.get(cur_seq)
                if cur is not None:
                    cur.set_highlight(True)
                    cur.set_opacity(1.0)
                    cur.reveal_chars = len(cur.text)
                    cur.show()
                    cur.raise_()
            else:
                self._hide_all_bubbles()

    def _update_classic_icon(self):
        record = self.engine.current_record() if self._cur_seq() is not None else None
        source = record.source if record else None
        self.mouse.setText(_CLASSIC_EMOJI.get(source, _IDLE_EMOJI))

    def _refresh_bubble_record(self):
        self._typewriter.stop()
        seq = self._cur_seq()
        self._bubble_reveal = len(self.engine.text_of(seq)) if seq is not None else 0
        self._bubble_frontend.reset_scroll()
        self._bubble_frontend.refresh()

    def on_reset_for_replay(self):
        """重播复位：停打字机、归零滚动、清所有高亮。"""
        self._typewriter.stop()
        if self._bubble_style == 'liquid':
            self._bubble_frontend.reset_scroll()
            return
        self._user_scrolled = False
        self._scroll = 0
        for b in self._bubbles.values():
            b.set_highlight(False)

    def on_paused(self):
        self.lbl_status.setText("⏸ 已暂停")

    def on_resumed(self):
        self.lbl_status.setText("")

    def should_resume_speak(self, seq):
        """恢复播放前：当前气泡是否已显示完整（打字机跑完）。"""
        if self._bubble_style == 'liquid':
            return self._bubble_reveal >= len(self.engine.text_of(seq))
        b = self._bubbles.get(seq)
        return b is not None and b.reveal_chars >= len(b.text)

    # ═══════════════════════════════════════════════════
    #  UI 搭建
    # ═══════════════════════════════════════════════════

    def _setup_ui(self):
        self.mouse = MouseLabel(self)
        self.mouse.resize(FRAME_SIZE, FRAME_SIZE)
        self.mouse.setAlignment(Qt.AlignCenter)
        emoji_font = QFont("Segoe UI Emoji")
        emoji_font.setPixelSize(round(FRAME_SIZE * 0.75))
        self.mouse.setFont(emoji_font)
        self.mouse.setText(_IDLE_EMOJI)
        self.mouse.doubleClicked.connect(self._on_pet_double_clicked)   # 双击开/唤起阅读器
        mx = (WINDOW_W - FRAME_SIZE) // 2
        my = WINDOW_H - FRAME_SIZE - 20
        self.mouse.move(mx, my)
        self._mouse_x, self._mouse_y = mx, my

        # 气泡容器：所有气泡都是它的子控件（超出自动裁掉）。
        # 容器向下延伸覆盖老鼠身体，这样「未读气泡」往下排时会和老鼠重叠；
        # 再把老鼠 raise 到容器之上，未读气泡就被老鼠挡在身后（需求：沉到老鼠背后）。
        self.bubble_area = BubbleArea(self)
        bx = (WINDOW_W - BUBBLE_W) // 2
        area_h = my + int(FRAME_SIZE * 0.75)
        self.bubble_area.setGeometry(bx, 0, BUBBLE_W, area_h)
        self.bubble_area.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.bubble_area.installEventFilter(self)   # 捕获滚轮，防穿透卡死
        # 高亮气泡底部锚点（容器坐标=窗口坐标，容器 top=0）：
        # 比老鼠头顶(my)略往下一点点，让高亮气泡更贴近老鼠
        self._anchor_bottom = my + 8
        # 展开渐变透明度系数（0=收起，1=完全展开）
        self._panel_alpha = 0.0

        # 状态文字（老鼠下方）
        self.lbl_status = QLabel(self)
        self.lbl_status.setAlignment(Qt.AlignCenter)
        self.lbl_status.setStyleSheet(
            "color: rgba(200,200,200,180); font-size: 11px; "
            "font-family: 'Microsoft YaHei'; background: transparent;"
        )
        self.lbl_status.setFixedWidth(WINDOW_W)
        self.lbl_status.move(0, my + FRAME_SIZE + 2)
        self.lbl_status.setText("")

        # 悬停信息浮层
        self.info_overlay = InfoOverlay(self)
        self.info_overlay.move(70, my - 35)
        self.info_overlay.hide()

        # 设置按钮（仅悬停时出现）：贴在老鼠右下角
        self.btn_settings = SettingsButton(self)
        self.btn_settings.clicked.connect(self._open_settings)
        self.btn_settings._entrance_done = True
        self.btn_settings.setFixedSize(34, 34)
        gx = mx + FRAME_SIZE - 30
        gy = my + FRAME_SIZE - 40
        self.btn_settings.move(gx, gy)
        self.btn_settings.set_anim_opacity(0.0)
        self.btn_settings.hide()

        # 用全局光标轮询判断是否还在「老鼠∪气泡区∪齿轮」并集内
        self._hover_timer = QTimer()
        self._hover_timer.timeout.connect(self._check_hover)
        self._hover_timer.start(80)

    # ═══════════════════════════════════════════════════
    #  位置
    # ═══════════════════════════════════════════════════

    def _position_window(self):
        screen = QApplication.primaryScreen().geometry()
        self.move(screen.width() - WINDOW_W - 60,
                  screen.height() - WINDOW_H - 80)

    def _size_bubble_frontend(self, anchor=None):
        screen = QApplication.screenAt(anchor) if anchor is not None else QApplication.primaryScreen()
        if screen is None:
            screen = self.windowHandle().screen() if self.windowHandle() else QApplication.primaryScreen()
        available = screen.availableGeometry()
        size = self._bubble_frontend.layout_size(available, self._bubble_scale, self._bubble_font_size)
        if anchor is None:
            anchor = available.bottomRight() - QPoint(size.width() // 2 + 16, 124)
        half_width = size.width() // 2
        half_height = min(size.height() // 2, 108)
        x = max(available.left() + half_width, min(available.right() - half_width, anchor.x()))
        y = max(available.top() + half_height, min(available.bottom() - half_height, anchor.y()))
        self.setFixedSize(size)
        self.move(QPoint(x - half_width, y - size.height() // 2))
        self._bubble_frontend.setGeometry(self.rect())
        self._bubble_frontend.refresh(animate=False)

    def _apply_bubble_appearance(self, style, scale, font_size, history_scroll):
        previous = self._bubble_style
        self._bubble_scale = scale
        self._bubble_font_size = font_size
        self._bubble_history_scroll = history_scroll
        self._bubble_style = style
        seq = self._cur_seq()
        if style == 'liquid':
            if self._bubble_frontend is None:
                self._bubble_frontend = BubbleFrontend(self)
            if previous != style:
                self._classic_position = self.pos()
                for name in ('_fade_anims', '_switch_anims'):
                    for animation in getattr(self, name, ()):
                        animation.stop()
                self._bounce_timer.stop()
                if hasattr(self, '_bounce_anim'):
                    self._bounce_anim.stop()
                self._expanded = self._collapsing = False
                for widget in (self.mouse, self.lbl_status, self.info_overlay,
                               self.btn_settings, self.bubble_area):
                    widget.hide()
                bubble = self._bubbles.get(seq)
                self._bubble_reveal = (bubble.reveal_chars if bubble is not None else
                                       len(self.engine.text_of(seq)) if seq is not None else 0)
            else:
                self._bubble_anchor = self.mapToGlobal(self.rect().center())
            if not history_scroll:
                self._bubble_frontend.reset_scroll()
            self._size_bubble_frontend(self._bubble_anchor)
            self._bubble_frontend.setVisible(not self._reader_active)
        elif previous != style:
            was_typing = self._typewriter.isActive()
            self._bubble_anchor = self.mapToGlobal(self.rect().center())
            self._bubble_frontend.hide()
            self.setFixedSize(WINDOW_W, WINDOW_H)
            self.move(self._classic_position)
            self.bubble_area.show()
            self.lbl_status.show()
            self.mouse.show()
            self.mouse.raise_()
            self._hide_all_bubbles()
            if seq is not None:
                self._ensure_bubbles((seq,))
            self.on_record_changed(self.engine.display_record_id)
            if was_typing and seq is not None:
                self._bubbles[seq].reveal_chars = self._bubble_reveal
                self._typewriter.start(TYPEWRITER_MS)
        self.update()

    # ═══════════════════════════════════════════════════
    #  阅读器联动（#4 双击开/唤起；#5 前台时抑制桌宠气泡）
    # ═══════════════════════════════════════════════════

    def set_reader(self, reader):
        """注入阅读器窗口实例（由 main.py 创建并接线）。
        监听其显示/隐藏，用于 #5 抑制桌宠气泡。"""
        self._reader = reader
        if reader is not None:
            reader.installEventFilter(self)

    def _on_pet_double_clicked(self):
        """双击桌面前端：恢复或显示阅读器，并将它置前。"""
        reader = self._reader
        if reader is None:
            print('[PET] double-click: no reader injected, ignore')
            return
        if reader.isMinimized():
            reader.setWindowState(reader.windowState() & ~Qt.WindowMinimized)
        if not reader.isVisible():
            reader.show()
        reader.raise_()
        reader.activateWindow()
        self._update_reader_active()

    def _update_reader_active(self):
        """根据阅读器是否为当前聚焦窗口更新抑制标志；切换时刷新桌宠气泡显示。"""
        active = self._reader is not None and self._reader.isActiveWindow()
        if active == self._reader_active:
            return
        self._reader_active = active
        if self._bubble_style == 'liquid':
            self._bubble_frontend.refresh()
            self._bubble_frontend.setVisible(not active)
            return
        print(f'[PET] reader_active -> {active}')
        if active:
            # 阅读器接管显示：收起历史面板并隐藏所有气泡（TTS 不受影响）
            if self._expanded:
                self._collapse()
            self._hide_all_bubbles()
        else:
            # 阅读器退场：恢复当前正在朗读那条气泡的收起态显示
            cur_seq = self._cur_seq()
            if cur_seq is not None and not self._expanded:
                cur = self._bubbles.get(cur_seq)
                if cur is not None:
                    cur.set_highlight(True)
                    cur.set_opacity(1.0)
                    cur.reveal_chars = len(cur.text)
                    self._place_current_bubble()
                    cur.show()
                    cur.raise_()

    # ═══════════════════════════════════════════════════
    #  轮询后端
    # ═══════════════════════════════════════════════════

    def _poll(self):
        """轮询 /state 和 /segments"""
        try:
            # 获取状态
            resp = urllib.request.urlopen(f'{SERVER}/state', timeout=3)
            st = json.loads(resp.read().decode())
            self._update_state(st)

            # 获取新片段（交给 engine 处理数据 + 推进；本窗口在 hooks 里建控件）
            url = f'{SERVER}/segments?since={self.engine.last_seq}'
            resp = urllib.request.urlopen(url, timeout=3)
            data = json.loads(resp.read().decode())
            for record_id, text in data.get('records', {}).items():
                if record_id != data.get('record_id'):
                    self.engine.set_display_md(text, record_id=record_id)
            # 先把原文透传给 engine（阅读器富文本渲染用），再处理片段：
            # 这样 on_segments_added 触发时 engine.display_md 已是最新。
            # 第 3 步：带上 record_id/source，让原文落到「正在产出的那条记录」上
            # （流式中途没新句子、只有原文增长时也能定位记录）。
            self.engine.set_display_md(
                data.get('display_md', ''),
                record_id=data.get('record_id'),
                source=data.get('source', 'agent'),
            )
            if data.get('segments'):
                self.engine.add_segments(data['segments'])
                if self._expanded:
                    self._relayout()
        except Exception:
            pass  # 后端未启动，静默

    def _update_state(self, st):
        """更新宠物状态（仅驱动状态文字 label，不影响播放）"""
        self._pet_state = st.get('status', 'idle')
        self._state_info = {
            'model': st.get('model', '--') or '--',
            'turn': st.get('turn', 0),
            'tokens': st.get('tokens', {'input': 0, 'output': 0}),
        }

        # 状态文字
        action = st.get('action_text', '')
        if self._pet_state == 'idle':
            self.lbl_status.setText("")
        else:
            self.lbl_status.setText(action)

    # ═══════════════════════════════════════════════════
    #  切换动画 / 气泡放置（渲染层）
    # ═══════════════════════════════════════════════════

    def _animate_switch(self, old, new):
        """切换过渡：旧气泡上移+渐隐到0；新气泡从下往上移到目标位+渐显。
        两者同时开始，新气泡速度更快（时长更短）。"""
        target = new.pos()           # 新气泡最终位置（已由 _place_current_bubble 设好）

        # 旧气泡：从当前位置上移一段 + 渐隐
        old.raise_()
        old_start = old.pos()
        a_old_y = QPropertyAnimation(old, b"pos")
        a_old_y.setDuration(320)     # 旧的慢
        a_old_y.setStartValue(old_start)
        a_old_y.setEndValue(QPoint(old_start.x(), old_start.y() - 36))
        a_old_y.setEasingCurve(QEasingCurve.InCubic)
        a_old_f = QPropertyAnimation(old, b"opacity")
        a_old_f.setDuration(320)
        a_old_f.setStartValue(1.0)
        a_old_f.setEndValue(0.0)

        def _hide_old():
            old.hide()
            old.set_opacity(1.0)     # 复位，下次还能用
        a_old_f.finished.connect(_hide_old)

        # 新气泡：从目标下方升起 + 渐显
        new.move(target.x(), target.y() + 24)
        new.set_opacity(0.0)
        new.show()
        new.raise_()
        a_new_y = QPropertyAnimation(new, b"pos")
        a_new_y.setDuration(220)     # 新的快
        a_new_y.setStartValue(new.pos())
        a_new_y.setEndValue(target)
        a_new_y.setEasingCurve(QEasingCurve.OutCubic)
        a_new_f = QPropertyAnimation(new, b"opacity")
        a_new_f.setDuration(220)
        a_new_f.setStartValue(0.0)
        a_new_f.setEndValue(1.0)

        # 持有引用防 GC
        self._switch_anims = [a_old_y, a_old_f, a_new_y, a_new_f]
        for a in self._switch_anims:
            a.start()

    def _place_current_bubble(self):
        """收起态：当前气泡贴老鼠头顶（容器底部）"""
        cur_seq = self.engine.cur_seq()
        if cur_seq is None or cur_seq not in self._bubbles:
            return
        b = self._bubbles[cur_seq]
        x = (BUBBLE_W - b.width()) // 2
        y = self._anchor_bottom - b.height()
        b.move(max(0, x), max(0, y))

    def _hide_all_bubbles(self):
        for b in self._bubbles.values():
            b.hide()

    def _cur_seq(self):
        return self.engine.cur_seq()

    def _visible_seqs(self):
        """当前【显示记录】的气泡 seq 列表（升序）。

        需求 §2：桌宠历史只显示当前打开那条记录的气泡，换记录时跟着换。
        engine.display_seqs() 返回当前显示记录的句子；无记录时退回全部（不回归）。

        普通历史记录补建旧气泡，电子书气泡在显示或朗读时创建。"""
        seqs = self.engine.display_seqs()
        record = self.engine.current_record()
        if record is None or record.source != 'ebook':
            self._ensure_bubbles(seqs)
        return seqs

    def _bubble_heights(self, seqs):
        record = self.engine.current_record()
        if record is not None and record.source == 'ebook':
            return [DialogBubble.text_height(segment['text']) for segment in self.engine.book_chapter_segments()]
        return [self._bubbles[seq].height() for seq in seqs]

    def _visible_cur_idx(self, seqs=None):
        """当前正在朗读那句在【可见列表】里的下标；不在该记录里则 -1
        （如历史里打开了另一条非朗读记录，可见列表无高亮条）。"""
        if seqs is None:
            seqs = self._visible_seqs()
        cur_seq = self.engine.cur_seq()
        if cur_seq is None:
            return -1
        try:
            return seqs.index(cur_seq)
        except ValueError:
            return -1

    def _tick_typewriter(self):
        """打字机：每次多显示一字"""
        cur_seq = self._cur_seq()
        if cur_seq is None:
            self._typewriter.stop()
            return
        if self._bubble_style == 'liquid':
            self._bubble_reveal += 1
            if self._bubble_reveal >= len(self.engine.text_of(cur_seq)):
                self._show_full_bubble()
            else:
                self._bubble_frontend.refresh()
            return
        b = self._bubbles[cur_seq]
        b.reveal_chars += 1
        b.update()
        if b.reveal_chars >= len(b.text):
            self._typewriter.stop()
            print('[PET] typewriter done -> start_speaking')
            self.engine.start_speaking()

    # ═══════════════════════════════════════════════════
    #  统一布局（常驻气泡体系核心）
    # ═══════════════════════════════════════════════════

    def _show_full_bubble(self):
        self._typewriter.stop()
        seq = self._cur_seq()
        if seq is not None:
            self._bubble_reveal = len(self.engine.text_of(seq))
            self._bubble_frontend.refresh()
            QTimer.singleShot(0, lambda: self._cur_seq() == seq and self.engine.start_speaking())

    def _relayout(self):
        """展开态：所有气泡按 seq 竖排，当前条锚定老鼠头顶上方，加滚轮偏移。
        - 高亮(当前)条：完全不透明，位置固定（滚轮时随整体一起动）
        - 其余气泡：离高亮条越远透明度越低；整体再乘展开系数 _panel_alpha
        - 向下的未读气泡会和老鼠重叠 → 被 raise 的老鼠挡在身后
        收起态：只显示当前条贴老鼠头顶。

        ★ 第 3 步起：只排「当前显示记录」的气泡（_visible_seqs），不再是全部
          累积气泡（需求 §2：桌宠历史只显示当前那条记录）。"""
        seqs = self._visible_seqs()
        if not seqs:
            return

        if not self._expanded and not self._collapsing:
            record_seqs = set(seqs)
            for seq, bubble in self._bubbles.items():
                if seq not in record_seqs:
                    bubble.hide()
            self._place_current_bubble()
            return

        cur_idx = self._visible_cur_idx(seqs)
        anchor_idx = cur_idx if cur_idx >= 0 else len(seqs) - 1
        heights = self._bubble_heights(seqs)
        area_height = self.bubble_area.height()
        anchor_top = self._anchor_bottom - heights[anchor_idx] + int(self._scroll)
        anchor_end = anchor_top + heights[anchor_idx]
        panel_alpha = self._panel_alpha
        visible = set()

        def show_bubble(index, top):
            seq = seqs[index]
            self._ensure_bubbles((seq,))
            bubble = self._bubbles[seq]
            visible.add(seq)
            bubble.move(max(0, (BUBBLE_W - bubble.width()) // 2), top)
            bubble.reveal_chars = len(bubble.text)
            if index == anchor_idx:
                opacity = panel_alpha if cur_idx < 0 else 0.85 + 0.15 * panel_alpha
                bubble.raise_()
            else:
                distance = abs(top + heights[index] / 2 - self._anchor_bottom)
                opacity = max(0.25, 1.0 - 0.002 * distance) * panel_alpha
            bubble.set_opacity(opacity)
            bubble.show()

        if anchor_end > 0 and anchor_top < area_height:
            show_bubble(anchor_idx, anchor_top)
        position = anchor_top
        for index in range(anchor_idx - 1, -1, -1):
            end = position - PANEL_GAP
            if end <= 0:
                break
            position = end - heights[index]
            if position < area_height:
                show_bubble(index, position)
        position = anchor_end
        for index in range(anchor_idx + 1, len(seqs)):
            top = position + PANEL_GAP
            if top >= area_height:
                break
            position = top + heights[index]
            if position > 0:
                show_bubble(index, top)
        for seq, bubble in self._bubbles.items():
            if seq not in visible:
                bubble.hide()
        # 老鼠永远在气泡之上（让向下的未读气泡沉到老鼠背后）
        self.mouse.raise_()
        self.btn_settings.raise_()

    # ═══════════════════════════════════════════════════
    #  悬停展开 / 收起
    # ═══════════════════════════════════════════════════

    def _fade(self, target, prop, start, end, dur, on_done=None):
        """通用透明度渐变。用 set 持有，动画结束后自动移除——
        正在运行的动画永远不会被 GC（旧的定长列表会挤掉在跑的动画导致崩溃）"""
        if not hasattr(self, '_fade_anims'):
            self._fade_anims = set()
        anim = QPropertyAnimation(target, prop.encode())
        anim.setDuration(dur)
        anim.setStartValue(start)
        anim.setEndValue(end)
        if on_done:
            anim.finished.connect(on_done)
        # 结束后从持有集合移除（用默认参数绑定当前 anim）
        anim.finished.connect(lambda a=anim: self._fade_anims.discard(a))
        self._fade_anims.add(anim)
        anim.start()
        return anim

    # 展开渐变系数属性：动画驱动 _relayout 逐帧刷新透明度
    def get_panel_alpha(self):
        return self._panel_alpha

    def set_panel_alpha(self, v):
        self._panel_alpha = v
        if self._expanded or self._collapsing:
            self._relayout()

    panel_alpha = pyqtProperty(float, get_panel_alpha, set_panel_alpha)

    # scroll 属性：QPropertyAnimation 可直接驱动，实现回弹动画
    def get_scroll(self):
        return self._scroll

    def set_scroll(self, v):
        self._scroll = v
        if self._expanded or self._collapsing:
            self._relayout()

    scroll = pyqtProperty(float, get_scroll, set_scroll)

    # ── 滚动边界与回弹 ──

    def _compute_scroll_bounds(self):
        """计算滚动边界：第一条/最后一条气泡到达锚点时的 _scroll 偏移量。
        在 _do_scroll 中每次滚轮都重新计算，因为气泡高度可能变化。

        ★ 第 3 步起：只在「当前显示记录」的气泡范围内算边界（与 _relayout 一致），
          否则会按全部累积气泡算，滚动范围对不上眼前看到的气泡。"""
        seqs = self._visible_seqs()
        cur_idx = self._visible_cur_idx(seqs)
        if not seqs:
            self._scroll_min = 0
            self._scroll_max = 0
            return

        # ★ idle（全念完，cur_idx=-1）时锚点取最后一条，与 _relayout 一致；
        #   否则边界算成 0/0 会把滚轮钳死（全念完后滚不动的根因）。
        anchor_idx = cur_idx if cur_idx >= 0 else len(seqs) - 1
        heights = self._bubble_heights(seqs)
        self._scroll_max = sum(heights[1:anchor_idx + 1]) + PANEL_GAP * anchor_idx
        self._scroll_min = -(sum(heights[anchor_idx + 1:]) + PANEL_GAP * (len(seqs) - 1 - anchor_idx))

    def _clamp_scroll_with_bounce(self):
        """限制 _scroll 在有效范围 [_scroll_min, _scroll_max]。
        允许 100px 过滚（rubber-band）；越界后启动 10ms 回弹定时器。"""
        OVERSHOOT = 100
        self._scroll = max(self._scroll_min - OVERSHOOT,
                           min(self._scroll_max + OVERSHOOT, self._scroll))
        if self._scroll > self._scroll_max or self._scroll < self._scroll_min:
            self._bounce_timer.start(100)   # 松手 100ms 后弹回
        else:
            self._bounce_timer.stop()

    def _bounce_back(self):
        """过滚后弹回最近的有效边界（iPhone 式 rubber-band 回弹）"""
        if self._scroll > self._scroll_max:
            target = float(self._scroll_max)
        elif self._scroll < self._scroll_min:
            target = float(self._scroll_min)
        else:
            return  # 没越界，不需要弹

        # 取消正在运行的回弹动画（如有）
        if hasattr(self, '_bounce_anim') and self._bounce_anim is not None:
            if self._bounce_anim.state() == QPropertyAnimation.Running:
                self._bounce_anim.stop()

        self._bounce_anim = QPropertyAnimation(self, b"scroll")
        self._bounce_anim.setDuration(300)
        self._bounce_anim.setStartValue(self._scroll)
        self._bounce_anim.setEndValue(target)
        self._bounce_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._bounce_anim.start()

    # ── 展开 / 收起 ──

    def _expand(self):
        if self._expanded:
            return
        self._collapsing = False  # 取消正在进行的收起过渡（如有）
        self._expanded = True
        self.update()   # 开启全窗 alpha=1 底色，阻止滚轮穿透
        self._user_scrolled = False
        self._scroll = 0
        self._panel_alpha = 0.0
        self._relayout()
        # 历史界面淡入（驱动所有非高亮气泡渐显）
        self._fade(self, 'panel_alpha', 0.0, 1.0, 200)
        # 齿轮淡入
        self.btn_settings.show()
        self.btn_settings.raise_()
        self._fade(self.btn_settings, 'anim_opacity',
                   self.btn_settings.get_anim_opacity(), 1.0, 180)

    def _collapse(self):
        if not self._expanded:
            return
        # ★ 立即将逻辑状态切为「收起」。
        # 这样 engine 的推进回调在动画过渡期间也会走「收起态」
        # 路径（打字机 + 切换动画），不再被展开态路径干扰。
        self._expanded = False
        self._collapsing = True
        self._scroll = 0

        def finish_collapse():
            if not self._collapsing:
                return  # 收起已被 _expand 取消（用户重新悬停进来），忽略
            self._collapsing = False
            self.update()  # 关闭全窗底色，恢复透明区域可穿透
            self.btn_settings.hide()
            if self._reader_active:
                # #5 阅读器在前台：收起后保持气泡全隐藏，不恢复显示
                self._hide_all_bubbles()
            elif self.engine.cur_idx >= 0:
                self._hide_all_bubbles()
                cur = self._bubbles[self._cur_seq()]
                cur.set_highlight(True)
                cur.set_opacity(1.0)
                self._place_current_bubble()
                cur.show()
                cur.raise_()
                # ★ 收起后打字机处理：
                # - 若已在跑（collapsing 期间推进启动的），不干扰
                # - 若没在跑，保持全显（展开态下文字已全部显示），下一段由 engine 推进
                if not self._typewriter.isActive():
                    cur.reveal_chars = len(cur.text)
                print(f'[PET] collapse: KEEP cur seq={self._cur_seq()}')
            else:
                self._hide_all_bubbles()
                print('[PET] collapse: no current, hide all')

        # 渐隐动画（_collapsing=True 期间 _relayout 仍用展开布局 + 递减 alpha）
        self._fade(self, 'panel_alpha', self._panel_alpha, 0.0, 150,
                   on_done=finish_collapse)
        self._fade(self.btn_settings, 'anim_opacity',
                   self.btn_settings.get_anim_opacity(), 0.0, 150)

    # ── 全局光标轮询判断悬停 ──

    def _hover_union_contains(self, gpos):
        """光标是否落在悬停区内。
        - 收起态：老鼠 ∪ 当前气泡 ∪ 齿轮
        - 展开态：老鼠 ∪ 整个气泡容器(连续区域，无缝隙) ∪ 齿轮
          —— 用容器矩形而非逐个气泡，避免滚轮滚到气泡间缝隙时误判移开退出
        """
        if self._bubble_style == 'liquid':
            return self._bubble_frontend.contains_global(gpos)
        widgets = [self.mouse, self.btn_settings]
        if self._expanded:
            widgets.append(self.bubble_area)
        else:
            for b in self._bubbles.values():
                if b.isVisible():
                    widgets.append(b)
        for w in widgets:
            if not w.isVisible():
                continue
            tl = w.mapToGlobal(QPoint(0, 0))
            if QRect(tl, w.size()).contains(gpos):
                return True
        return False

    def _check_hover(self):
        if self._bubble_style == 'liquid':
            hovered = self._hover_union_contains(QCursor.pos())
            self._bubble_frontend.set_hovered(hovered)
            if hovered and self._typewriter.isActive():
                self._show_full_bubble()
            return
        try:
            inside = self._hover_union_contains(QCursor.pos())
        except Exception:
            traceback.print_exc()
            return
        # 防抖：要求连续 2 次检测结果一致才切换，避免边界抖动疯狂展开/收起
        if not hasattr(self, '_hover_streak'):
            self._hover_streak = (inside, 0)
        last_val, streak = self._hover_streak
        if inside == last_val:
            streak += 1
        else:
            streak = 1
        self._hover_streak = (inside, streak)
        if streak < 2:
            return
        if inside and not self._expanded:
            self._on_hover_enter()
        elif not inside and self._expanded:
            self._on_hover_leave()

    def _on_hover_enter(self):
        info = self._state_info
        text = (f"{info['model']} | 第{info['turn']}轮 | "
                f"{info['tokens']['input'] + info['tokens']['output']} tokens")
        self.info_overlay.set_info(text)
        self.info_overlay.show()
        self.info_overlay.raise_()
        self._fade(self.info_overlay, 'opacity',
                   self.info_overlay.get_opacity(), 1.0, 200)
        self._expand()

    def _on_hover_leave(self):
        self.info_overlay.hide()
        self.info_overlay.set_opacity(0.0)
        self._collapse()

    def _do_scroll(self, angle_y):
        """展开时滚动整个气泡列表（含高亮条一起动）。
        按实际滚轮 delta 比例缩放，一次"咔哒"(120°)≈18px，高精度触控板自动获得平滑滚动。
        有滚动边界限制：到顶/到底后允许 100px 过滚，松手后弹回。"""
        if not self._expanded:
            return
        self._user_scrolled = True
        # 取消正在运行的过滚回弹（用户主动滚轮优先）
        self._bounce_timer.stop()
        if hasattr(self, '_bounce_anim') and self._bounce_anim is not None:
            if self._bounce_anim.state() == QPropertyAnimation.Running:
                self._bounce_anim.stop()
        self._scroll += (angle_y / 120.0) * 18
        self._compute_scroll_bounds()
        self._clamp_scroll_with_bounce()
        self._relayout()

    def wheelEvent(self, event):
        self._do_scroll(event.angleDelta().y())
        event.accept()   # 始终吞掉，绝不穿透到下层窗口

    def eventFilter(self, obj, event):
        """捕获两类事件：
        1. 气泡容器/气泡上的滚轮 → 统一交给 _do_scroll，防穿透卡死
        2. 阅读器窗口的 Show/Hide/Close → 更新 #5 气泡抑制标志"""
        if obj is self._reader:
            if event.type() in (QEvent.Show, QEvent.Hide, QEvent.Close,
                                 QEvent.WindowActivate, QEvent.WindowDeactivate):
                self._update_reader_active()
            return super().eventFilter(obj, event)
        if event.type() == QEvent.Wheel:
            self._do_scroll(event.angleDelta().y())
            return True   # 已处理，拦截
        return super().eventFilter(obj, event)

    def mousePressEvent(self, event):
        if self._bubble_style == 'classic' and event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPos() - self.pos()

    def _on_bubble_clicked(self, seq):
        """点某气泡：展开态→从该条重播；收起态→暂停/继续"""
        if self._expanded:
            self.engine.replay_from(seq)
        else:
            self.engine.toggle_pause()

    # ═══════════════════════════════════════════════════
    #  设置页面
    # ═══════════════════════════════════════════════════

    def _open_settings(self):
        """打开朗读、气泡和 OCR 设置。"""
        from PyQt5.QtWidgets import (
            QComboBox, QSlider, QCheckBox, QMessageBox,
            QFrame, QPushButton, QScrollArea, QVBoxLayout,
        )
        from core.app_config import DEFAULT_ENGINE, TTS_ENGINE_NAMES, get_agent_reading
        from server.http_handler import configure_agent_reading
        from .ocr_capture import show_ocr_settings
        from .tts_settings import show_tts_settings

        current_dialog = getattr(self, '_settings_dlg', None)
        if current_dialog is not None and current_dialog.isVisible():
            current_dialog.raise_()
            current_dialog.activateWindow()
            return

        tts = self.engine.tts

        settings_window = QWidget()
        settings_window.setAttribute(Qt.WA_QuitOnClose, False)
        settings_window.setWindowTitle("Blinder 设置")
        scroll = QScrollArea(settings_window)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setAlignment(Qt.AlignHCenter)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        layout = QVBoxLayout(settings_window)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(scroll)
        dlg = QWidget()
        dlg.setFixedSize(320, 395)
        dlg.setStyleSheet("background: #f5f0e6;")
        scroll.setWidget(dlg)
        screen = QApplication.screenAt(self.mapToGlobal(self.rect().center())) or QApplication.primaryScreen()
        height = min(dlg.height(), max(200, screen.availableGeometry().height() - 64))
        settings_window.setFixedSize(320 if height == dlg.height() else 340, height)

        engine_name = QLabel(TTS_ENGINE_NAMES.get(tts.engine, TTS_ENGINE_NAMES[DEFAULT_ENGINE]), dlg)
        engine_name.setFont(QFont("Microsoft YaHei", 10, QFont.Bold))
        engine_name.setStyleSheet("color: #444; background: transparent;")
        engine_name.setGeometry(20, 16, 190, 32)
        tts_settings = QPushButton("TTS 引擎设置", dlg)
        tts_settings.setGeometry(212, 16, 100, 32)

        def open_tts_settings():
            show_tts_settings(settings_window, tts)
            engine_name.setText(TTS_ENGINE_NAMES[tts.engine])

        tts_settings.clicked.connect(open_tts_settings)

        agent_reading = QCheckBox("跨项目 Agent 朗读", dlg)
        agent_reading.setFont(QFont("Microsoft YaHei", 10))
        agent_reading.setGeometry(24, 65, 280, 28)
        agent_reading.setChecked(get_agent_reading())

        agent_tip = QLabel("开启后请重开 Agent。Codex 中输入 /hooks，"
                           "信任 Blinder 的 Stop 钩子。", dlg)
        agent_tip.setFont(QFont("Microsoft YaHei", 9))
        agent_tip.setStyleSheet("color: #666; background: transparent;")
        agent_tip.setGeometry(24, 94, 272, 66)
        agent_tip.setWordWrap(True)

        def _toggle_agent_reading(enabled):
            try:
                configure_agent_reading(enabled, int(os.environ.get('PET_PORT', '9876')))
            except (OSError, ValueError) as exc:
                previous = agent_reading.blockSignals(True)
                agent_reading.setChecked(not enabled)
                agent_reading.blockSignals(previous)
                QMessageBox.warning(dlg, "无法更新 Agent 朗读", str(exc))
                return
            if not enabled:
                self.engine.stop_agent_playback()
                self._update_state({})

        agent_reading.toggled.connect(_toggle_agent_reading)

        appearance_title = QLabel("气泡外观", dlg)
        appearance_title.setFont(QFont("Microsoft YaHei", 12, QFont.Bold))
        appearance_title.setGeometry(20, 168, 280, 26)
        appearance_title.setStyleSheet("color: #444; background: transparent;")

        style = QComboBox(dlg)
        style.addItem("玻璃气泡", 'liquid')
        style.addItem("经典桌宠", 'classic')
        style.setCurrentIndex(style.findData(self._bubble_style))
        style.setGeometry(24, 200, 272, 26)

        size_label = QLabel("气泡大小", dlg)
        size_label.setGeometry(24, 236, 70, 26)
        size_slider = QSlider(Qt.Horizontal, dlg)
        size_slider.setGeometry(100, 236, 145, 26)
        size_slider.setAccessibleName("气泡大小")
        size_slider.setRange(70, 150)
        size_slider.setValue(self._bubble_scale)
        size_value = QLabel(dlg)
        size_value.setGeometry(254, 236, 46, 26)
        font_label = QLabel("文字大小", dlg)
        font_label.setGeometry(24, 270, 70, 26)
        font_slider = QSlider(Qt.Horizontal, dlg)
        font_slider.setGeometry(100, 270, 145, 26)
        font_slider.setAccessibleName("文字大小")
        font_slider.setRange(12, 32)
        font_slider.setValue(self._bubble_font_size)
        font_value = QLabel(dlg)
        font_value.setGeometry(254, 270, 46, 26)
        history_scroll = QCheckBox("悬停时用滚轮展开气泡列表", dlg)
        history_scroll.setGeometry(24, 304, 270, 26)
        history_scroll.setChecked(self._bubble_history_scroll)

        def appearance():
            return style.currentData(), size_slider.value(), font_slider.value(), history_scroll.isChecked()

        def preview_appearance(*_):
            size_value.setText(f'{size_slider.value()}%')
            font_value.setText(str(font_slider.value()))
            for control in (size_slider, font_slider, history_scroll):
                control.setEnabled(style.currentData() == 'liquid')
            self._apply_bubble_appearance(*appearance())
            if not size_slider.isSliderDown() and not font_slider.isSliderDown():
                set_bubble_appearance(*appearance())

        size_value.setText(f'{size_slider.value()}%')
        font_value.setText(str(font_slider.value()))
        for control in (size_slider, font_slider, history_scroll):
            control.setEnabled(style.currentData() == 'liquid')
        style.currentIndexChanged.connect(preview_appearance)
        history_scroll.toggled.connect(preview_appearance)
        for slider in (size_slider, font_slider):
            slider.valueChanged.connect(preview_appearance)
            slider.sliderReleased.connect(lambda: set_bubble_appearance(*appearance()))

        ocr_settings = QPushButton("OCR 与翻译设置（F3）", dlg)
        ocr_settings.setGeometry(24, 345, 272, 32)
        ocr_settings.clicked.connect(lambda: show_ocr_settings(settings_window))

        settings_window.show()
        self._settings_dlg = settings_window

    # ═══════════════════════════════════════════════════
    #  拖动窗口（mousePressEvent 在上方悬停逻辑处理拖动起点+历史点击）
    # ═══════════════════════════════════════════════════

    def mouseMoveEvent(self, event):
        if self._bubble_style == 'classic' and event.buttons() & Qt.LeftButton:
            self.move(event.globalPos() - self._drag_pos)
