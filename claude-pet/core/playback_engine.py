# -*- coding: utf-8 -*-
"""共享播放核心 PlaybackEngine（第四阶段第 1 步：从 pet_window.py 抽出）。

桌宠和阅读器是「同一个朗读功能的两套界面」，本类是它们共用的底层：
  - 持有全部播放状态：气泡数据列表、待播队列、当前下标、暂停标志
  - 持有 TTSPlayer，负责所有 TTS 决策（排队、零间隙衔接、预缓存、暂停续播）
  - 把播放推进过程中「需要动 UI」的动作，通过回调(view hooks)交回各 UI 自己做

★ 设计纪律（第 1 步「只搬不改」）：
  本类不 import 任何 PyQt widget、不碰任何控件。播放决策（什么时候轮到哪条、
  什么时候请求 TTS、什么时候预缓存）全在这里；具体怎么画气泡、打字机、切换动画、
  展开/收起/滚动补偿，全部由订阅方(PetWindow / 将来的 ReaderWindow)在回调里实现。

  逻辑与原 pet_window.py 完全一致，只是把「数据与决策」和「渲染」切开。
  原方法名尽量保留，方便对照。

回调接口见 ViewHooks（所有钩子都有空缺省实现，UI 只覆盖自己关心的）。
"""

from bisect import bisect_right

from PyQt5.QtCore import QObject

from tts_player import TTSPlayer
from core.reader_record import ReaderRecord, RecordStore, _new_local_id
from server.message_queue import alloc_seq, alloc_seqs


# 预抓取前瞻句数：当前句播放时，后台单飞 worker 依次预缓存后续这么多句。
# 在线引擎（tt3301/edge）一句要联网 1~2 秒，多囤几句避免段间留空；本地
# GPT-SoVITS 快，用不满也无妨（单飞不会给后端排队）。
PREFETCH_LOOKAHEAD = 3


class ViewHooks:
    """UI 订阅方需要实现的回调集合。

    PlaybackEngine 在播放推进时调用这些钩子，让具体 UI（桌宠/阅读器）
    各自完成渲染。引擎只决定「什么时候该发生什么」，不关心「长什么样」。
    所有展开/收起/滚动补偿等纯 UI 概念，都封装在 on_advance 内部，引擎不感知。
    """

    def on_segments_added(self, new_seqs):
        """新气泡到达：UI 建常驻控件 / 重排版。"""
        pass

    def on_input_added(self):
        """新输入已入队，并在空闲时开始朗读。"""
        pass

    def on_display_changed(self):
        """当前篇原文（含 markdown 格式）有更新：阅读器重渲染富文本。
        桌宠不实现此钩子（它用洗净小句渲染气泡，不碰原文）。"""
        pass

    def on_record_changed(self, record):
        """当前正在显示的「阅读器记录」变了（推进到别条记录的句子 / 历史里打开某条）。
        阅读器切到该记录并只渲染它（修复「旧轮↔新轮高亮失灵」的正解）；
        桌宠暂不实现（第 3 步后续做「桌宠只显示当前记录气泡」时再用）。"""
        pass

    def on_advance(self, seq, animate_from):
        """推进到某条并设为当前高亮。
        animate_from: 收起态下旧气泡 seq（切换过渡动画用），其余情形为 None。
        展开/收起/过渡三种渲染路径、以及用户手动浏览时的滚动补偿，
        全部由 UI 在本回调内自行区分处理（与原 _advance_to_next 一致）。"""
        pass

    def on_idle(self):
        """队列空，进入 idle：UI 收尾（隐藏气泡或重排版）。"""
        pass

    def on_dehighlight(self, seq):
        """某条被设为灰淡（退居历史）。"""
        pass

    def on_reset_for_replay(self):
        """重播/跳转复位：停打字机、清所有高亮、归零滚动。"""
        pass

    def on_paused(self):
        """已暂停：UI 提示。"""
        pass

    def on_resumed(self):
        """已继续：UI 提示。"""
        pass

    def should_resume_speak(self, seq):
        """恢复播放前的判断：当前气泡是否已显示完整（打字机跑完）。
        默认 True；桌宠覆盖为检查 reveal_chars。"""
        return True


class PlaybackEngine(QObject):
    """共享播放状态机。

    数据权威在此（_items / _pending_queue / _cur_idx / 暂停标志）。
    UI 通过 view hooks 订阅推进事件，并可只读访问这些数据来渲染。
    """

    def __init__(self, parent=None):
        super().__init__(parent)

        # ── 多视图订阅（桌宠 + 阅读器共用同一引擎）──
        # 每个订阅者实现 ViewHooks 的回调子集；引擎推进时广播给所有订阅者。
        self._views = []

        # ── TTS 播放器 ──
        self.tts = TTSPlayer()
        self.tts.finished.connect(self._on_tts_done)

        # ── 对话片段统一列表（常驻气泡体系的数据部分）──
        self._items = []           # 顺序排列的所有片段 [{seq, text}]
        self._cur_idx = -1         # 当前正在朗读/显示的 item 下标，-1=无
        self._pending_queue = []   # 还没轮到朗读的 seq 队列（FIFO）
        self._last_seq = -1        # 已取到的最大 seq
        self._tts_paused = False
        self._tts_already_started = False  # _on_tts_done 已提前触发 TTS
        self._transitioning = False
        self._pet_state = "idle"   # idle | outputting | transitioning
        self._display_md = ""      # 当前篇原文（含 markdown），供阅读器富文本渲染（兼容/兜底）

        # ── 记录层（第 3 步新增，桌宠不感知）──
        # 句子在扁平 _items 里照旧累积（桌宠播放逻辑零改动）；这里在其之上
        # 叠一层「按 record_id 归档」：阅读器只渲染「当前显示的那条记录」，
        # 修掉旧轮↔新轮衔接处高亮失灵的 bug（详见 PHASE4_PLAN 第 3 步）。
        self._store = RecordStore()
        self._book_record = None
        self._book_chapter_starts = []
        self._book_section_indices = {}
        self._book_chapter_index = 0
        self._seq_record = {}              # seq -> record_id 映射（句子归属哪条记录）
        self._producing_record_id = None   # CC 当前正在流式产出的记录 id（轮询透传）
        self._display_record_id = None     # 阅读器当前显示的记录 id（推进/历史打开时切换）

    # ═══════════════════════════════════════════════════
    #  视图订阅 / 广播
    # ═══════════════════════════════════════════════════

    def add_view(self, view):
        """注册一个视图订阅者（实现 ViewHooks 回调子集）。
        桌宠和阅读器各注册一次，引擎推进时广播给所有订阅者。"""
        if view not in self._views:
            self._views.append(view)

    def remove_view(self, view):
        if view in self._views:
            self._views.remove(view)

    def _broadcast(self, method, *args):
        """把某个推进事件广播给所有订阅视图（缺省回调=空操作，安全跳过）。"""
        for v in list(self._views):
            fn = getattr(v, method, None)
            if callable(fn):
                fn(*args)

    def _should_resume_speak(self):
        """恢复播放前的判断：当前气泡是否已显示完整（打字机跑完）。
        多视图聚合：只要有视图实现了该查询，要求其全部返回 True；
        无任何视图实现则默认 True（与单视图时语义一致）。"""
        cur_seq = self._cur_seq()
        if cur_seq is None:
            return True
        for v in list(self._views):
            fn = getattr(v, 'should_resume_speak', None)
            if callable(fn) and not fn(cur_seq):
                return False
        return True

    # ═══════════════════════════════════════════════════
    #  只读访问（UI 渲染用）
    # ═══════════════════════════════════════════════════

    @property
    def items(self):
        return self._items

    @property
    def cur_idx(self):
        return self._cur_idx

    @property
    def pending_queue(self):
        return self._pending_queue

    @property
    def state(self):
        return self._pet_state

    def is_paused(self):
        return self._tts_paused

    def _idx_of_seq(self, seq):
        for i, r in enumerate(self._items):
            if r['seq'] == seq:
                return i
        return -1

    def idx_of_seq(self, seq):
        return self._idx_of_seq(seq)

    def _cur_seq(self):
        if 0 <= self._cur_idx < len(self._items):
            return self._items[self._cur_idx]['seq']
        return None

    def cur_seq(self):
        return self._cur_seq()

    def text_of(self, seq):
        i = self._idx_of_seq(seq)
        if i >= 0:
            return self._items[i]['text']
        # 兜底：本次运行的 _items 里没有（如从磁盘加载的旧记录句子，
        # 它们从没经过 add_segments），到记录仓库里按 seq 找。
        rid = self._seq_record.get(seq)
        rec = self._store.get(rid) if rid else None
        if rec is None:
            # 旧记录的 seq→record 映射本次运行也没有：全仓库扫一遍
            for r in self._store._records.values():
                for s in r.segments:
                    if s['seq'] == seq:
                        return s['text']
            return ""
        for s in rec.segments:
            if s['seq'] == seq:
                return s['text']
        return ""

    @property
    def last_seq(self):
        return self._last_seq

    # ── 记录层只读访问（阅读器渲染 / 历史界面用）──

    @property
    def store(self):
        """记录仓库 RecordStore（历史界面列举、按 id 取记录）。"""
        return self._store

    @property
    def display_record_id(self):
        """阅读器当前显示的记录 id。"""
        return self._display_record_id

    def current_record(self):
        """阅读器当前显示的记录对象（ReaderRecord），无则 None。"""
        if self._display_record_id is None:
            return None
        if self._book_record and self._book_record.record_id == self._display_record_id:
            return self._book_record
        return self._store.get(self._display_record_id)

    def record_id_of_seq(self, seq):
        """某句属于哪条记录。"""
        return self._seq_record.get(seq)

    @property
    def display_md(self):
        """当前【显示中】那条记录的原文（含 markdown）。阅读器富文本渲染用。

        第 3 步起按记录隔离：返回 _display_record_id 那条记录的原文（没有则退回
        最近一次透传的 _display_md 兜底），保证阅读器渲染的句子都属于同一条记录，
        每个在显示的 seq 都带 data-seq，修掉旧轮↔新轮高亮失灵的 bug。"""
        rec = self.current_record()
        if rec is not None:
            return rec.display_md
        return self._display_md

    def display_seqs(self):
        """当前显示记录的句子 seq 列表（升序）。

        桌宠「只显示当前记录的气泡」用（需求 §2）：换记录时桌宠气泡跟着换。
        没有显示记录时（极早期/无 record_id 兜底）退回全部 items 的 seq，
        保证旧行为不回归。"""
        rec = self.current_record()
        if rec is not None:
            if rec is self._book_record:
                return [segment['seq'] for segment in self.book_chapter_segments()]
            return rec.seqs
        return [it['seq'] for it in self._items]

    def set_display_md(self, text, record_id=None, source='agent'):
        """轮询透传当前正在产出那条记录的原文（pet_window 调）。

        把原文落到「正在产出的记录」(record_id) 上；若该记录正是阅读器当前显示的
        记录，则广播 on_display_changed 让阅读器重渲染增长中的原文。
        record_id 为空时退回旧的整篇透传语义（兼容/兜底）。"""
        text = text or ""
        if record_id:
            self._producing_record_id = record_id
            self.store.get_or_create(record_id, source)
            changed = (text != (self.store.get(record_id).display_md if self.store.get(record_id) else ''))
            self.store.update_display_md(record_id, text)
            # 仅当产出记录 == 显示记录时，原文增长才需要刷新阅读器
            if changed and record_id == self._display_record_id:
                self._broadcast('on_display_changed')
        else:
            if text != self._display_md:
                self._display_md = text
                self._broadcast('on_display_changed')

    def _switch_display_record(self, rid):
        """把阅读器当前显示记录切到 rid；变化才广播 on_record_changed。
        推进到某句、或历史里打开某条时调用。"""
        if rid == self._display_record_id:
            return
        self._display_record_id = rid
        print(f'[ENGINE] display record -> {rid}')
        self._broadcast('on_record_changed', rid)

    # ═══════════════════════════════════════════════════
    #  片段接收（原 _on_new_segments 的数据部分）
    # ═══════════════════════════════════════════════════

    def add_segments(self, segments):
        """接收 Agent 片段，返回新增的 seq 列表。
        UI 侧负责建常驻气泡控件（在 on_segments_added 回调里），引擎只管数据。

        新回复优先于 OCR、剪贴板和电子书朗读。已被打断的回复继续收进历史，
        用户从历史续播时会读到后续片段。"""
        new_seqs = []
        playable_seqs = []
        playable_record_ids = set()
        for seg in segments:
            seq = seg['seq']
            if seq > self._last_seq:
                self._last_seq = seq
            if any(r['seq'] == seq for r in self._items):
                continue   # 已有，跳过
            rid = seg.get('record_id')
            src = seg.get('source', 'agent')
            self._items.append({'seq': seq, 'text': seg['text'], 'record_id': rid})
            new_seqs.append(seq)
            # 记录层：句子归到所属记录（记录不存在则建）
            if rid:
                self._seq_record[seq] = rid
                record = self.store.get_or_create(rid, src)
                self.store.add_segment(rid, seq, seg['text'])
                if record.interrupted_at_seq is not None:
                    continue
            playable_seqs.append(seq)
            playable_record_ids.add(rid)
        current_record = self.current_record()
        if (playable_seqs and current_record is not None and
                any(record_id != current_record.record_id for record_id in playable_record_ids)):
            self._interrupt_for_new_input()
        self._pending_queue.extend(playable_seqs)
        # 保持 items 有序
        self._items.sort(key=lambda r: r['seq'])
        print(f'[ENGINE] add_segments: +{len(new_seqs)} seqs={new_seqs}, queue={len(self._pending_queue)}')
        self.store.flush()   # 节流写盘（内部限频，不会每句都写）

        # UI 先建控件
        if new_seqs:
            self._broadcast('on_segments_added', new_seqs)

        # 若当前空闲，启动播放
        if self._cur_idx < 0 and not self._transitioning and self._pending_queue:
            self._advance_to_next()
            self.start_speaking()
        if playable_seqs:
            self._broadcast('on_input_added')
        return new_seqs

    # ═══════════════════════════════════════════════════
    #  播放推进（原 _advance_to_next，UI 动作走回调）
    # ═══════════════════════════════════════════════════

    def _advance_to_next(self, animate_from=None):
        """从待播队列取下一条，设为当前；UI 渲染交回调。
        animate_from: 收起态下旧气泡 seq，用于切换过渡动画。"""
        if not self._pending_queue:
            # 没有更多：当前播完
            self._cur_idx = -1
            self._pet_state = "idle"
            self._broadcast('on_idle')
            print('[ENGINE] advance: queue empty -> idle')
            return

        seq = self._pending_queue.pop(0)
        self._cur_idx = self._idx_of_seq(seq)
        self._pet_state = "outputting"
        text = self._items[self._cur_idx]['text']
        print(f'[ENGINE] advance: -> seq={seq}, text={text[:20]}...')

        # 记录层：推进到的这句属于哪条记录，就把阅读器显示切到那条
        # （旧轮↔新轮衔接处高亮失灵的正解：显示记录始终跟着正在朗读的句子走）。
        rid = self._seq_record.get(seq)
        if self._book_record is not None and rid == self._book_record.record_id:
            offset = seq - self._book_record.segments[0]['seq']
            chapter_index = bisect_right(self._book_chapter_starts, offset) - 1
            if chapter_index != self._book_chapter_index:
                self._set_book_chapter(chapter_index)
                animate_from = None
        if rid is not None or (self._book_record is not None and self.current_record() is self._book_record):
            self._switch_display_record(rid)

        # 把「推进到 seq」交给 UI 渲染（展开/收起/过渡路径 + 滚动补偿由 UI 区分）
        self._broadcast('on_advance', seq, animate_from)

    # ═══════════════════════════════════════════════════
    #  TTS 朗读（原 _start_speaking / _prefetch_next / _on_tts_done）
    # ═══════════════════════════════════════════════════

    def start_speaking(self):
        """请求 TTS 朗读当前条（如尚未由 _on_tts_done 提前触发）。
        接收新内容时立即调用，打字机结束或界面展开后也可以补触发。"""
        cur_seq = self._cur_seq()
        if cur_seq is None:
            return
        if self._tts_already_started:
            print('[ENGINE] start_speaking: already started early, skip')
            self._tts_already_started = False
            return
        if self.tts._playing_text is not None:
            print('[ENGINE] start_speaking: TTS busy, skip')
            return
        text = self._items[self._cur_idx]['text']
        if not self._tts_paused:
            print(f'[ENGINE] start_speaking: play("{text[:20]}...")')
            self.tts.play(text, debounce=False)
            self._prefetch_next()
        else:
            print('[ENGINE] start_speaking: PAUSED')

    def _prefetch_next(self):
        """预缓存待播队列后续 PREFETCH_LOOKAHEAD 段。

        把后续几句一次性排进 TTSPlayer 的预抓取链——worker 单飞依次抓（任意时刻
        只有一个在途请求、抓完一句才抓下句，后端永不排队；抓好的进 5 分钟持久缓存）。
        在线引擎一句要联网 1~2 秒，多囤几句避免「当前句很短、下一句还没下完」的段间空隙。
        已缓存的句子 prefetch 内部会跳过，不重复抓。"""
        for nxt_seq in self._pending_queue[:PREFETCH_LOOKAHEAD]:
            nxt_text = self.text_of(nxt_seq)
            if nxt_text and nxt_text.strip():
                self.tts.prefetch(nxt_text)

    def _on_tts_done(self, ok):
        """TTS 朗读完成回调"""
        print(f'[ENGINE] tts_done: ok={ok}, cur_idx={self._cur_idx}, queue={len(self._pending_queue)}')

        if not ok:
            # TTS 失败：清除播放状态，避免 start_speaking 永久跳过
            self.tts._playing_text = None

        if self._pending_queue:
            # ★ 立刻播下一段（已预缓存，零延迟），UI 同步切换
            nxt_seq = self._pending_queue[0]
            nxt_text = self.text_of(nxt_seq)
            print(f'[ENGINE] tts_done: fire next immediately: {nxt_text[:20]}...')
            self.tts.play(nxt_text, debounce=False)
            self._tts_already_started = True
            # 预缓存后续若干段（囤满前瞻窗口，在线引擎不留段间空隙）。
            # 从队列第 2 句起（第 1 句已在上面 play，正在下/在播）。
            for s in self._pending_queue[1:PREFETCH_LOOKAHEAD + 1]:
                t = self.text_of(s)
                if t and t.strip():
                    self.tts.prefetch(t)
            # 当前条变灰淡（退居历史），推进到下一条（带切换动画）
            old_seq = self._cur_seq()
            if old_seq is not None:
                self._broadcast('on_dehighlight', old_seq)
            self._advance_to_next(animate_from=old_seq)
        else:
            # 没有更多：当前条变灰淡，进入空闲
            old_seq = self._cur_seq()
            if old_seq is not None:
                self._broadcast('on_dehighlight', old_seq)
            self._cur_idx = -1
            self._pet_state = "idle"
            self.tts._playing_text = None  # 清除状态，允许未来新段落启动 TTS
            self._tts_already_started = False
            self._broadcast('on_idle')
            print('[ENGINE] tts_done: no more -> idle')

    # ═══════════════════════════════════════════════════
    #  重播 / 暂停（原 _replay_from / _toggle_pause）
    # ═══════════════════════════════════════════════════

    def _interrupt_for_new_input(self):
        """保存被打断的记录位置，让新输入从未暂停状态开始。"""
        record = self.current_record()
        seq = self._cur_seq()
        if record is not None and record.source != 'ebook' and seq is not None:
            record.interrupted_at_seq = seq
            self.store.mark_dirty()
            print(f'[ENGINE] interrupt {record.record_id} at seq={seq}')
        self.stop_playback()
        self._tts_paused = False

    def stop_playback(self):
        """取消当前朗读：停 TTS + 清空待播队列 + 复位到 idle。

        用于「朗读中手动切换到别的记录」——不停朗读的话，_advance_to_next 每念
        下一句会把显示记录切回正在朗读那条，把用户手动切的记录抢回去。
        清空 _pending_queue 后，即使有在途的 tts_done 回调进来，也会因队列空走
        idle 分支，不再推进、不再切显示记录。返回是否原本在朗读。"""
        was_playing = (self._cur_idx >= 0) or bool(self._pending_queue)
        self.tts.stop()
        self._pending_queue = []
        self._cur_idx = -1
        self._tts_already_started = False
        self._transitioning = False
        self._pet_state = "idle"
        if was_playing:
            print('[ENGINE] stop_playback: cancelled current speech')
        return was_playing

    def replay_from(self, seq):
        """从指定 seq 重新排队朗读（限定在该 seq 所属记录内，不跨记录）。"""
        idx = self._idx_of_seq(seq)
        if idx < 0:
            return
        print(f'[ENGINE] replay from seq={seq}')
        self.tts.stop()
        self._tts_already_started = False
        self._transitioning = False
        self._tts_paused = False
        # UI 复位（停打字机、清高亮、归零滚动）
        self._broadcast('on_reset_for_replay')
        # 该条及之后重新入队——★ 限定在同一条记录内。
        # open_record 会把旧记录的句子并入 _items，若仍用 _items[idx:] 会一路
        # 念到后面别的记录去。按 record_id 过滤，只排同记录、seq≥当前的句子。
        rid = self._seq_record.get(seq)
        if rid is not None:
            self._pending_queue = [r['seq'] for r in self._items[idx:]
                                   if self._seq_record.get(r['seq']) == rid]
        else:
            # 无记录归属（极早期/兜底）：保持原行为，排到末尾
            self._pending_queue = [r['seq'] for r in self._items[idx:]]
        self._cur_idx = -1
        # _advance_to_next 内部会调 on_advance；UI 在那里重排版
        self._advance_to_next()

        cur_seq = self._cur_seq()
        if cur_seq is not None:
            text = self._items[self._cur_idx]['text']
            self.tts.play(text)
            self._prefetch_next()

    def toggle_pause(self):
        """暂停/继续（收起态点当前气泡 / 4a 空格单按）。

        第 4 步 4a：从 tts.stop() 换成 tts.pause()/resume()（REVERT_LOG 正解——
        stop() 会作废在途请求、下次从头下载重播，pause() 保留 QMediaPlayer 播放
        位置，续播从原位接着念）。底座 tts_player.pause()/resume() 第 4 阶段已就绪。

        三种情形：
          ① 正在朗读 → pause()，从原位暂停。
          ② 已暂停 → resume()，从原位续播（当前句打字机未跑完则等打字机，
             由 should_resume_speak 判定；跑完直接 resume）。
          ③ 全部念完进 idle（_cur_idx<0）时按空格 → 从第一句重头念（replay 语义，
             4a 需求「全部读完后按空格 = 从第一句重读」）。
        """
        # 情形③：已空闲（队列播完），从头重读
        if self._cur_idx < 0:
            seqs = self.display_seqs()
            if seqs:
                self._tts_paused = False
                self.replay_from(seqs[0])
            elif self._items and (self._book_record is None or self.current_record() is not self._book_record):
                self._tts_paused = False
                self.replay_from(self._items[0]['seq'])
            return

        cur_seq = self._cur_seq()
        self._tts_paused = not self._tts_paused
        if self._tts_paused:
            self.tts.pause()
            self._broadcast('on_paused')
        else:
            self._broadcast('on_resumed')
            if cur_seq is not None and self._should_resume_speak():
                # 打字机已跑完（或无此约束）：若 TTS 仍暂停在原位，直接 resume 续播；
                # 否则（暂停期间句子已切换等边界）走 start_speaking 常规路径。
                if self.tts.is_paused():
                    self.tts.resume()
                else:
                    self.start_speaking()

    def stop_all(self):
        """取消整个朗读队列（4a 空格双击）。

        停 TTS + 清队列 + 进 idle。气泡/文本本身保留，
        用户仍可用 ↑↓ 切歌或点历史重播——不删内容，只停声音。
        """
        self.stop_playback()
        self._tts_paused = False   # 清暂停标志，避免 idle 后 toggle_pause 走 resume 分支
        self._broadcast('on_idle')
        print('[ENGINE] stop_all: queue cleared')

    def stop_agent_playback(self):
        """取消当前和待播的 Agent 朗读，保留历史记录及其他来源的朗读。"""
        def is_agent(seq):
            record = self.store.get(self._seq_record.get(seq))
            return record is not None and record.source == 'agent'

        self._pending_queue = [seq for seq in self._pending_queue if not is_agent(seq)]
        if is_agent(self._cur_seq()):
            remaining = self._pending_queue
            self.stop_all()
            self._pending_queue = remaining
            if remaining:
                self._on_tts_done(True)

    def next_bubble(self):
        """切到当前记录的下一句并立即朗读（4a 方向键↓）。

        限定在当前「显示记录」内，最后一句再按 → 原地不动（到头就停）。
        复用 replay_from：它会触发 on_reset_for_replay + on_advance，
        让桌宠/阅读器 UI 正确跟随（高亮/滚动/气泡切换）。
        """
        seqs = self.display_seqs()
        if not seqs:
            return
        cur = self._cur_seq()
        if cur is None:
            # 当前空闲：从第一句开始
            self._tts_paused = False
            self.replay_from(seqs[0])
            return
        try:
            ci = seqs.index(cur)
        except ValueError:
            return
        if ci + 1 >= len(seqs):
            print('[ENGINE] next_bubble: already at last, stop')
            return   # 到头了，停着不动
        self._tts_paused = False
        self.replay_from(seqs[ci + 1])

    def prev_bubble(self):
        """切到当前记录的上一句并立即朗读（4a 方向键↑）。

        限定在当前「显示记录」内，第一句再按 → 原地不动（到头就停）。
        """
        seqs = self.display_seqs()
        if not seqs:
            return
        cur = self._cur_seq()
        if cur is None:
            # 当前空闲：从最后一句开始
            self._tts_paused = False
            self.replay_from(seqs[-1])
            return
        try:
            ci = seqs.index(cur)
        except ValueError:
            return
        if ci <= 0:
            print('[ENGINE] prev_bubble: already at first, stop')
            return   # 到头了，停着不动
        self._tts_paused = False
        self.replay_from(seqs[ci - 1])

    # ═══════════════════════════════════════════════════
    #  历史记录打开（不自动朗读，需求 §4：按空格才开始）
    # ═══════════════════════════════════════════════════

    def open_record(self, record_id, touch=True):
        """在历史里打开某条记录：把句子并入播放数据 + 切「显示」，不自动朗读。

        - ★ 把该记录的句子并入 _items + 重建 seq→record 映射：跨重启打开旧记录时,
          它的句子从磁盘加载、没经过 add_segments，若不并入 _items，则点它的气泡
          replay_from 找不到 seq（问题1：旧记录无法朗读）、桌宠 _relayout 取不到
          控件（KeyError 崩溃）。seq 现已跨重启单调递增，并入不会与新内容撞号。
        - ★ 若正在朗读，先 stop_playback() 取消当前朗读（用户需求：朗读中手动切换
          记录 = 取消当前朗读）。不取消的话 _advance_to_next 会每念下一句就把显示
          记录切回正在朗读那条，把用户手动切的记录抢回去。
        - 句子文本即原 TTS 文本（= 缓存 key），重播自动命中音频缓存，无需重下。
        - touch=True：刷新该记录时间戳（重新打开的旧记录排到最前，需求 §3【1】）。
          ★ touch=False：不刷时间戳、保持列表顺序稳定——供 Ctrl+↑/↓ 顺序切记录用
            （switch_record）。若刷了，切到的记录会跳到列表最前，下一次 ±1 就从最前
            位算，导致「切到上一条后再按又切回来、反方向用不了」（实机 bug 根因）。
        - 广播 on_record_changed，阅读器重渲染该记录正文 + 刷新标题、桌宠重建气泡集。
        - ★ 3c 断点续播：打开后检查 interrupted_at_seq，如果有断点则自动 replay_from
          到断点（只有"被新记录打断"的才有断点；用户手动暂停/手动切记录不会留断点）。
        """
        rec = self.store.get(record_id)
        if rec is None:
            return False
        # 朗读中手动切记录 = 取消当前朗读（停 TTS + 清队列 + idle），
        # 否则推进下一句会把显示记录抢回正在朗读那条。
        # ★ 3c：用户手动切记录不记录断点（与"被新记录打断"区分）。
        was_playing = self.stop_playback()
        for s in rec.segments:
            seq, text = s['seq'], s['text']
            if not any(r['seq'] == seq for r in self._items):
                self._items.append({'seq': seq, 'text': text, 'record_id': record_id})
            self._seq_record[seq] = record_id
        self._items.sort(key=lambda r: r['seq'])
        # stop_playback 已置 _cur_idx=-1（取消朗读），无需再重定位。
        if touch:
            self.store.touch(record_id)
        self.store.flush(force=True)
        if was_playing and record_id == self._display_record_id:
            self._broadcast('on_idle')
        self._switch_display_record(record_id)

        # ★ 3c 断点续播：如果该记录有断点（被新记录打断过），自动从断点续播。
        # 清掉断点（续播一次后断点失效，不要下次打开又跳到老位置）。
        if rec.interrupted_at_seq is not None:
            resume_seq = rec.interrupted_at_seq
            rec.interrupted_at_seq = None
            self.store.mark_dirty()
            print(f'[ENGINE] open_record: resume from interrupt seq={resume_seq}')
            self.replay_from(resume_seq)
        return True

    def open_book_segments(self, texts, sections=(), *, chapter_id=None):
        """切到电子书的临时朗读记录，等用户开始播放。"""
        self.stop_all()
        self.close_book_segments()
        record = ReaderRecord(_new_local_id(), 'ebook')
        seqs = alloc_seqs(len(texts)) if texts else ()
        record.segments = [{'seq': seq, 'text': text} for seq, text in zip(seqs, texts)]
        record._seqs = set(seqs)
        self._book_record = record
        self._book_chapter_starts = [0]
        self._book_section_indices = {}
        for section_id, start, starts_chapter in sections:
            if self._book_section_indices and starts_chapter:
                self._book_chapter_starts.append(start)
            self._book_section_indices[section_id] = len(self._book_chapter_starts) - 1
        self._book_chapter_starts.append(len(texts))
        self._book_chapter_index = self._book_section_indices.get(chapter_id, 0)
        self._items.extend(dict(segment, record_id=record.record_id) for segment in record.segments)
        self._seq_record.update(dict.fromkeys(seqs, record.record_id))
        self._tts_paused = False
        self._switch_display_record(record.record_id)
        return record

    def book_chapter_segments(self):
        if self._book_record is None:
            return []
        index = self._book_chapter_index
        start, end = self._book_chapter_starts[index:index + 2]
        return self._book_record.segments[start:end]

    def select_book_chapter(self, section_id):
        index = self._book_section_indices.get(section_id)
        if index is not None:
            self._set_book_chapter(index)

    def _set_book_chapter(self, index):
        if index == self._book_chapter_index:
            return
        previous_seqs = [segment['seq'] for segment in self.book_chapter_segments()]
        self._book_chapter_index = index
        self._broadcast('on_book_segments_removed', previous_seqs)
        if self.current_record() is self._book_record:
            self._broadcast('on_book_chapter_changed')

    def close_book_segments(self, return_to=None):
        record = self._book_record
        if record is None:
            return
        displayed = self._display_record_id == record.record_id
        if displayed:
            self.stop_all()
        current_seq = self._cur_seq()
        seqs = set(record.seqs)
        self._book_record = None
        self._book_chapter_starts = []
        self._book_section_indices = {}
        self._items = [item for item in self._items if item['seq'] not in seqs]
        self._cur_idx = self._idx_of_seq(current_seq) if current_seq is not None else -1
        for seq in seqs:
            self._seq_record.pop(seq, None)
        self._pending_queue = [seq for seq in self._pending_queue if seq not in seqs]
        self._broadcast('on_book_segments_removed', seqs)
        if displayed and not (return_to and self.open_record(return_to, touch=False)):
            self._switch_display_record(None)

    def select_book_segments(self):
        if self._book_record and self._display_record_id != self._book_record.record_id:
            self.stop_all()
            self._switch_display_record(self._book_record.record_id)

    def add_record(self, source, text):
        """本地来源（剪贴板/OCR/AI）加一条记录并自动朗读（第 3 步 3b 新增）。

        与 CC 输出的区别：CC 走后端 /segments 轮询，这条是【前端本地产生】——
        直接复用后端的 split_into_segments 本地切句、alloc_seq 领全局唯一 seq
        （与 CC 输出共用同一计数器，杜绝撞号），不经后端 HTTP。

        行为（3b 决策：立即打断，念新的）：
          1. 若正在朗读，先 stop_playback() 打断当前（被打断那条不删、仍在历史）。
             ★ 3c 新增：打断前记录断点到当前显示记录（interrupted_at_seq = 当前朗读句）。
          2. 本地切句 → 新建记录 → 句子并入 _items + 入待播队列。
          3. 切显示到新记录 + 广播，然后自动朗读第一句。

        返回新记录 id；文本为空 / 切不出句子则返回 None。
        """
        from server.text_utils import _EMOJI_PAT, split_into_segments, strip_foreign, clean_for_tts

        text = (text or '').strip()
        if not text:
            return None
        # 与后端接收处【完全一致】：strip_foreign(删外文) → clean_for_tts(去 markdown)
        #   → split_into_segments(切句)。
        # ★ disp 保留 markdown 原文，落到记录 display_md 供阅读器富文本渲染；
        #   切句必须用 clean_for_tts(disp) 洗净文——否则句子里带着 `**`/`- `/`1.` 等
        #   markdown 符号，而阅读器 render_reader 是拿 clean_for_tts(display_md) 洗净全文
        #   去对齐每句的，带符号的句对不上 → 大量句子不生成 .seg 高亮块 →「按空格从当前
        #   页开始念」找不到页顶那几句、跳到后面（实机 bug 根因）。且带符号还会让 TTS
        #   把 markdown 符号也念出来。后端 CC 输出本就这么洗，这里对齐即可。
        disp = text if source == 'ocr' else strip_foreign(text)
        tts_text = _EMOJI_PAT.sub('', disp) if source == 'ocr' else clean_for_tts(disp)
        segs = split_into_segments(tts_text)
        if source == 'ocr':
            segs = [segment for segment in segs if any(char.isalnum() for char in segment)]
        else:
            segs = [segment for segment in segs if len(segment.strip()) >= 2]
        if not segs:
            print('[ENGINE] add_record: no segments after split, skip')
            return None

        self._interrupt_for_new_input()

        rid = _new_local_id()
        self.store.get_or_create(rid, source, disp)
        self.store.update_display_md(rid, disp)

        new_seqs = []
        for seg_text in segs:
            seq = alloc_seq()
            self._items.append({'seq': seq, 'text': seg_text, 'record_id': rid})
            self._seq_record[seq] = rid
            self.store.add_segment(rid, seq, seg_text)
            self._pending_queue.append(seq)
            new_seqs.append(seq)
        self._items.sort(key=lambda r: r['seq'])
        self.store.flush(force=True)
        print(f'[ENGINE] add_record: source={source} +{len(new_seqs)} seqs={new_seqs}')

        # UI 建控件（桌宠气泡）+ 切显示到新记录（阅读器渲染 + 桌宠换气泡集）
        self._broadcast('on_segments_added', new_seqs)
        self._switch_display_record(rid)

        # 自动朗读第一句（stop_playback 已把 _cur_idx 复位到 -1）
        if self._cur_idx < 0 and self._pending_queue:
            self._advance_to_next()
            self.start_speaking()
        self._broadcast('on_input_added')
        return rid

    def list_records(self, source=None):
        """历史界面用：按时间倒序返回记录（可按来源过滤）。"""
        return self.store.list_records(source)

    def switch_record(self, delta):
        """切换到相邻的一条阅读记录（4b：Ctrl+↑ 上一条 / Ctrl+↓ 下一条）。

        在 list_records() 的顺序（时间倒序，最新在前）里找当前显示记录，按 delta
        取相邻的一条：delta=-1 往「更新」方向（列表上方，Ctrl+↑）、+1 往「更早」
        方向（列表下方，Ctrl+↓）。切换用 open_record(touch=False)——只切显示、不自动念、
        且【不刷时间戳】保持列表顺序稳定（有断点的记录仍会自动续播，那是 open_record 的
        既有行为）。到头就停（第一条再按 Ctrl+↑ / 最后一条再按 Ctrl+↓ 原地不动）。

        ★ touch=False 是这里的关键：若像点历史那样刷时间戳（touch=True），切到的记录会
          跳到列表最前，下一次 ±1 从最前位算 → 「切到上一条后再按又切回来、反方向用不了」
          （实机 bug）。顺序切换必须保持列表顺序不变，导航才连续。
        """
        records = self.list_records()
        if not records:
            return
        cur_id = self._display_record_id
        # 找当前显示记录在列表中的位置；找不到（还没显示任何记录）→ 从头/尾进
        idx = next((i for i, r in enumerate(records) if r.record_id == cur_id), None)
        if idx is None:
            target = records[0] if delta < 0 else records[-1]
            self.open_record(target.record_id, touch=False)
            return
        ni = idx + delta
        if ni < 0 or ni >= len(records):
            print('[ENGINE] switch_record: already at end, stop')
            return   # 到头了，停着不动
        self.open_record(records[ni].record_id, touch=False)

    # ── 供 UI 读写的状态（打字机链路用）──

    @property
    def tts_paused(self):
        return self._tts_paused

    @tts_paused.setter
    def tts_paused(self, v):
        self._tts_paused = v

    @property
    def tts_already_started(self):
        return self._tts_already_started

    @tts_already_started.setter
    def tts_already_started(self, v):
        self._tts_already_started = v

    # ═══════════════════════════════════════════════════
    #  生命周期
    # ═══════════════════════════════════════════════════

    def shutdown(self):
        # 退出兜底：把攒着的记录写盘（节流期间可能还有未落盘的脏数据）
        try:
            self.store.flush(force=True)
        except Exception as e:
            print(f'[ENGINE] shutdown flush failed: {e}')
        self.tts.shutdown()
