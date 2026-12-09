# -*- coding: utf-8 -*-
"""消息队列：存储、去重、文本处理。

拆分自原 bridge_server.py 的 Message / MessageQueue 类，逻辑未改动。
文本清洗与切分已移至 text_utils.py，这里通过导入调用。
"""

import os
import re
import json
import time
import uuid
import threading
import threading

from .text_utils import clean_for_tts, text_overlap, split_into_segments, strip_foreign


def _seq_counter_path():
    """全局片段序号(seq)持久化文件：%LOCALAPPDATA%\\MeguriTTS\\seq_counter.json。

    与阅读器记录(records.json)同目录、不在云同步盘。seq 必须跨重启单调递增，
    否则磁盘里的旧记录(带旧 seq)会和新一轮的 seq 撞号——气泡按 seq 当钥匙存，
    撞号会让旧气泡串味（详见 PHASE4_PLAN 第 3 步『seq 跨重启撞号』修复）。
    取不到 LOCALAPPDATA（极端情况）退回用户主目录。"""
    base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    return os.path.join(base, 'MeguriTTS', 'seq_counter.json')


def _load_seq_start():
    """读上次存的 seq 下一个可用值；文件不存在/损坏则从 0 开始。"""
    try:
        with open(_seq_counter_path(), 'r', encoding='utf-8') as f:
            return int(json.load(f).get('next_seq', 0))
    except (FileNotFoundError, json.JSONDecodeError, ValueError, TypeError, KeyError):
        return 0


def _save_seq(next_seq):
    """把『下一个可用 seq』存盘（原子替换，防写一半损坏）。"""
    try:
        path = _seq_counter_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump({'next_seq': int(next_seq)}, f)
        os.replace(tmp, path)
    except OSError as e:
        print(f'[QUEUE] save seq failed: {e}')


class _SeqAllocator:
    """全局片段序号(seq)的唯一分配器（第 3 步 3b 新增）。

    ★ 为什么要它：seq 原本只有后端 MessageQueue 在发（边流边切句时递增）。
      3b 起前端也要自己发 seq（剪贴板/OCR 本地切句，不经后端 HTTP），若两边
      各数各的必然撞号——气泡以 seq 当钥匙存(_bubbles[seq])，撞号=旧气泡串味
      （3a 踩过的老坑）。故把 seq 计数器收成【进程内唯一】的带锁分配器，
      后端流式切句 与 前端本地导入 共用同一个，从根上杜绝撞号。

    - 跨重启单调递增：启动时从磁盘 seq_counter.json 续数、不归零。
    - 线程安全：后端在 HTTP handler 线程调、前端在 Qt 主线程调，用锁串行化。
    - 每分配一个即存盘（分配频率低——每秒至多几个，原子写开销可忽略）。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._next = _load_seq_start()

    def alloc(self):
        """分配一个新 seq（原子：取值→自增→存盘）。返回分配到的 seq。"""
        return self.alloc_many(1).start

    def alloc_many(self, count):
        with self._lock:
            start = self._next
            self._next += count
            _save_seq(self._next)
            return range(start, self._next)

    @property
    def peek(self):
        """下一个将分配的 seq（只读，不推进）。"""
        with self._lock:
            return self._next


# 进程内唯一实例：后端 MessageQueue 与前端 engine.add_record 共用
_seq_allocator = _SeqAllocator()


def alloc_seq():
    """对外：分配一个全局唯一 seq。前端本地导入（剪贴板/OCR）调这个，
    与后端流式切句共用同一计数器，杜绝撞号。"""
    return _seq_allocator.alloc()


def alloc_seqs(count):
    """为书籍批量分配序号，整批只写一次计数器。"""
    return _seq_allocator.alloc_many(count)


class Message:
    """单条回复消息"""

    def __init__(self, msg_id, display_text, tts_text, is_complete=False):
        self.id = msg_id
        self.display_text = display_text    # 完整版：含 markdown 格式
        self.tts_text = tts_text            # 纯净版：剥离代码块，供 TTS 朗读
        self.is_complete = is_complete      # 流式传输是否结束
        self.created_at = time.time()
        self.displayed = False              # 前端是否已显示过
        self.spoken = False                 # TTS 是否已朗读过
        self._tts_cursor = 0               # TTS 朗读光标：已发送到前端的字符位置
        self.segment_cursor = 0
        self.last_text = ""

    def to_dict(self):
        return {
            "id": self.id,
            "display_text": self.display_text,
            "tts_text": self.tts_text,
            "is_complete": self.is_complete,
            "created_at": self.created_at,
        }

    def get_new_tts_chunk(self):
        """
        返回 tts_text 中「新增的完整句子」部分。
        只在遇到句号、感叹号、问号、换行等自然断句点时才切割，
        避免在流式输出中读到半截句子。
        返回 None 表示没有新的完整句子可读。
        如果 is_complete=True，则返回所有剩余文本（结尾不完整也读出来）。
        """
        if self._tts_cursor >= len(self.tts_text):
            return None

        remaining = self.tts_text[self._tts_cursor:]

        if self.is_complete:
            # 回合结束，剩余的全部输出
            if remaining.strip():
                self._tts_cursor = len(self.tts_text)
                return remaining.strip()
            return None

        # 找最后一个「完整句子」的边界
        # 完整句子 = 以 。！？\n 结尾
        boundaries = []
        for terminator in ('。', '！', '？', '\n'):
            idx = remaining.rfind(terminator)
            if idx >= 0:
                boundaries.append(idx + len(terminator))

        if not boundaries:
            return None  # 还没有完整句子，等更多内容到达

        cutoff = max(boundaries)
        chunk = remaining[:cutoff].strip()
        if not chunk:
            return None

        self._tts_cursor += cutoff
        return chunk


class MessageQueue:
    """消息队列：存储、去重、文本处理

    核心策略：每个 CC 回复回合只产生一条消息。
    MessageDisplay 在流式输出中多次触发，每次发送一小段文本，
    我们把它累积到同一条 pending 消息中，直到 Stop 事件触发才确认。
    """

    MAX_MESSAGES = 50

    def __init__(self):
        self.clear()

    def clear(self):
        self.messages = []      # 已确认的消息列表
        self._pending = {}      # 会话标识 -> 该会话正在输出的回复
        self._ready = []        # 已结束、等待 /segments 取走最后片段的回复
        self._latest = None
        # 全局片段序号(seq)已收归进程内唯一的 _seq_allocator（见文件头）——
        # 后端流式切句与前端本地导入(剪贴板/OCR)共用同一计数器，杜绝撞号。
        # 分配即调 alloc_seq()（内部跨重启续数 + 存盘），本类不再自持计数器。

    def feed_display_text(self, text, stream=None):
        """
        接收 MessageDisplay hook 发来的文本片段。
        流式输出中可能频繁触发，同一会话的内容累积到同一条消息。
        返回是否有新内容。
        """
        if not text or not text.strip():
            return False

        text = text.strip()

        pending = self._pending.get(stream)
        if pending:
            if text == pending.last_text:
                return False
            prev = pending.display_text

            # 情况 A：新文本是旧文本的扩展（流式追加，最典型）
            if text.startswith(pending.last_text):
                disp = strip_foreign(text)

            # 情况 B：新文本包含旧文本的绝大部分（稍有变化）
            elif len(text) > len(prev) and text_overlap(prev, text) > 0.7:
                disp = strip_foreign(text)

            # 情况 C：新文本是不同的段落（同一条回复的后续内容）
            # 追加到现有 pending 后面，而非创建新消息
            else:
                disp = strip_foreign(prev + '\n\n' + text)
            pending.display_text = disp
            pending.tts_text = clean_for_tts(disp)
        else:
            disp = strip_foreign(text)
            pending = Message(str(uuid.uuid4())[:8], disp, clean_for_tts(disp))
            self._pending[stream] = pending
        pending.last_text = text
        self._latest = pending
        return True

    def mark_turn_complete(self, stream=None, fallback=None):
        """结束指定会话的一轮回复，保留尚未发送的尾部。"""
        if stream not in self._pending and isinstance(fallback, str):
            self.feed_display_text(fallback, stream)
        pending = self._pending.pop(stream, None)
        if pending:
            pending.is_complete = True
            pending.display_text = pending.display_text.strip()
            pending.tts_text = pending.tts_text.strip()
            self._ready.append(pending)
            self.messages.append(pending)
            while len(self.messages) > self.MAX_MESSAGES:
                self.messages.pop(0)

    def get_new_messages(self, since_id=None):
        """
        返回新消息列表。since_id: 只返回该 ID 之后的消息。
        重要：pending 消息总是返回（即使在 since_id 之后），
        因为它的文本在不断更新，前端需要实时刷新显示。
        """
        result = []
        found_since = (since_id is None)

        for msg in self.messages:
            if not found_since:
                if msg.id == since_id:
                    found_since = True
                continue
            result.append(msg)
            msg.displayed = True

        # pending 总是返回（文本在不断增长，前端需要实时更新）
        result.extend(msg for msg in self._pending.values() if msg.display_text.strip())

        return result

    def get_new_tts_chunks(self):
        """
        返回立即可朗读的 TTS 文本块（实时的，不等回合结束）。
        先从 pending（当前正在流式输出的消息）取新句子，
        再从已确认的消息中取未朗读的完整消息。
        返回: [{"msg_id": "...", "chunk": "新句子..."}, ...]
        """
        results = []

        # 1. 先检查 pending（流式输出中，实时取完整句子）
        for msg in self._pending.values():
            chunk = msg.get_new_tts_chunk()
            if chunk:
                results.append({
                    "msg_id": msg.id,
                    "chunk": chunk,
                    "streaming": True,
                })

        # 2. 再检查已确认但未朗读的消息
        for msg in self.messages:
            if msg.spoken:
                continue
            # 对于已确认的消息，一次性取全部 TTS 文本
            chunk = msg.get_new_tts_chunk()
            if chunk:
                results.append({
                    "msg_id": msg.id,
                    "chunk": chunk,
                    "streaming": False,
                })
            # 如果消息已完整且没有更多 TTS 文本，标记为已朗读
            if msg.is_complete and msg._tts_cursor >= len(msg.tts_text):
                msg.spoken = True

        return results

    def get_new_segments(self, since_seq=None, records=None):
        """下发所有会话的可读片段，每条记录各自保留切句进度。"""
        results = []
        for msg in sorted([*self._ready, *self._pending.values()], key=lambda msg: msg.created_at):
            segments = self._take_segments(msg)
            if since_seq is not None:
                segments = [seg for seg in segments if seg['seq'] > since_seq]
            if records is not None:
                records[msg.id] = msg.display_text
            results.extend(segments)
        self._ready.clear()
        return results

    def _take_segments(self, msg):
        full = msg.tts_text
        is_done = msg.is_complete
        # 本轮 pending 的 id = 这条「阅读器记录」的 record_id（天然轮次 id，不另造）；
        # CC 输出来源固定 agent。前端据此把同一轮的句子聚成一条 ReaderRecord。
        record_id = msg.id
        source = "agent"

        # 取新增文本部分
        if msg.segment_cursor >= len(full):
            return []

        new_text = full[msg.segment_cursor:]
        all_segments = split_into_segments(new_text)

        # ★ 防半截句尾：如果消息还没结束，且最后一段不以"句末标点"结尾，
        #    把它扣下不发，等下一轮和新到达的文本一起重新切分。
        #    句末标点只有 。！？\\n —— 逗号、分号不算句末，扣下等后续文本。
        held_back = ''
        if not is_done and all_segments:
            last = all_segments[-1]
            if not re.search(r'[。！？\n]$', last):
                # 最后一段没有句末标点 → 扣下等后续文本
                # 但如果这段已经超过 max_len 不少（60+字），说明后续即使有文本
                # 也应该先让 TTS 开始朗读了，避免等太久
                if len(last) < 60:
                    held_back = all_segments.pop()
                # else: len >= 60, 超长句已累积够多，允许发出

        # ★ 关键：用 new_text.find() 精确定位每个片段在原始文本中的位置，
        #    而不是用片段长度累加。因为 split_into_segments() 内部会对
        #    每个片段做 strip() 去掉换行和空格，片段长度之和 < 实际文本长度，
        #    直接累加会导致 _segment_cursor 落后，造成句尾文本被重复读取。
        pos_in_new = 0
        results = []
        for seg_text in all_segments:
            # 跳过太短的片段（流式中间可能切出半截字）
            if len(seg_text) < 2:
                continue
            # 在 new_text 中从 pos_in_new 位置开始查找此片段
            # 这样可以跳过片段前面被 strip 掉的换行符和空格
            idx = new_text.find(seg_text, pos_in_new)
            if idx >= 0:
                pos_in_new = idx + len(seg_text)
            results.append({
                "seq": alloc_seq(),
                "text": seg_text,
                "done": False,
                "record_id": record_id,
                "source": source,
            })

        # 光标推进到最后一个已发出片段的实际结束位置
        # （held_back 的片段已在 all_segments 中被 pop 掉，不会被计入）
        msg.segment_cursor += pos_in_new

        # 如果回合完成，检查是否有剩余尾巴
        if is_done:
            tail = full[msg.segment_cursor:].strip()
            if tail and len(tail) >= 2:
                results.append({
                    "seq": alloc_seq(),
                    "text": tail,
                    "done": True,
                    "record_id": record_id,
                    "source": source,
                })
            elif results:
                # 标记最后一段为 done
                results[-1]["done"] = True
            elif len(full.strip()) < 2:
                # 整个回合文本太短，也返回一个空标记
                pass
            msg.segment_cursor = len(full)

        # seq 存盘由 alloc_seq() 内部完成（每分配一个即原子写盘、跨重启续数），
        # 这里不再单独存。

        return results

    def get_latest_message(self):
        """获取最新一条消息（含 pending）"""
        return self._latest

    def get_current_display(self):
        """返回「当前这一篇」的原文（含 markdown 格式），供阅读器富文本渲染。

        阅读器只显示最新加入的一条记录：优先取正在流式的 pending，没有就取
        最后确认的一条。后端「边流边切句」逻辑不碰——这里只读已有的 display_text。
        """
        msg = self.get_latest_message()
        return msg.display_text if msg else ""

    def get_current_record(self):
        """返回「当前这一篇」的记录元信息：{record_id, source}。

        供 /segments 顶层透传——流式中途即使本轮没有新句子（只有原文在增长），
        前端也能据此知道「当前正在产出的是哪条记录」。CC 输出来源固定 agent。
        record_id = 当前消息的 id（与 get_new_segments 里给每个片段打的 id 同源）。
        """
        msg = self.get_latest_message()
        return {
            "record_id": msg.id if msg else None,
            "source": "agent",
        }
