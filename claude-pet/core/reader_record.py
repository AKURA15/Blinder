# -*- coding: utf-8 -*-
"""阅读器记录数据模型 + 本地持久化（第四阶段第 3 步）。

一条「阅读器记录」(ReaderRecord) = 一轮 CC 输出 / 一次剪贴板导入 / 一次 OCR / 一条 AI 回复。
它是历史记录、多源冲突、断点续播的基本单位（详见 PHASE4_PLAN §2）。

  ReaderRecord
    ├── record_id   每条唯一 id（CC 轮次用 message.id；本地来源用 uuid）
    ├── source      来源：agent / clipboard / ocr（决定标题前 emoji、桌宠 gif）
    ├── display_md  原文（含 markdown 格式），阅读器富文本渲染用
    ├── segments    属于本记录的洗净小句 [{seq, text}]，朗读/高亮单位
    └── created_at  加入时间（排序 + 24h 过期用）

★ 设计纪律：本模块不 import 任何 PyQt / UI；纯数据 + 文件 IO。
  播放决策在 playback_engine，渲染在 reader_window，互不越界。

持久化（RecordStore）：
  - 存到 %LOCALAPPDATA%\\MeguriTTS\\records.json（本地应用数据目录，不在云同步盘，
    避免项目目录频繁改写触发 OneDrive 冲突副本——见项目记忆 onedrive-conflict-copies）。
  - 节流写盘：不是每句都写，而是标脏后由调用方择机 flush（攒一批写一次）+ 退出兜底。
  - 每条记录保留 24 小时，load/任意写前顺手清理过期。
"""

import os
import json
import time
import uuid

# 来源 → 标题前缀 emoji（需求 §3【4】）
SOURCE_EMOJI = {
    'agent': '🤖',
    'clipboard': '📋',
    'ocr': '☑️',
    'ebook': '📖',
}

# 标题取正文前多少字（需求：暂定 15，之后可调）
TITLE_CHARS = 15

# 记录保留时长（秒）：24 小时
RECORD_TTL = 24 * 3600


def _new_local_id():
    """本地来源（剪贴板/OCR/AI）的记录 id：与 CC 的 message.id 同为 8 位短码。"""
    return str(uuid.uuid4())[:8]


class ReaderRecord:
    """一条阅读器记录。"""

    def __init__(self, record_id, source, display_md='', created_at=None, interrupted_at_seq=None):
        self.record_id = record_id
        self.source = source if source in SOURCE_EMOJI else 'agent'
        self.display_md = display_md or ''
        self.segments = []          # [{seq, text}]，按 seq 升序
        self.created_at = created_at if created_at is not None else time.time()
        self.interrupted_at_seq = interrupted_at_seq  # 被新记录打断时记录的 seq（断点续播用）
        self._seqs = set()          # 去重用

    # ── 句子维护 ──

    def add_segment(self, seq, text):
        """加入一个洗净小句（已存在的 seq 跳过）。返回是否新增。"""
        if seq in self._seqs:
            return False
        self._seqs.add(seq)
        self.segments.append({'seq': seq, 'text': text})
        self.segments.sort(key=lambda s: s['seq'])
        return True

    def has_seq(self, seq):
        return seq in self._seqs

    @property
    def seqs(self):
        """本记录所有句子的 seq 列表（升序）。"""
        return [s['seq'] for s in self.segments]

    # ── 标题（emoji + 正文前 N 字）──

    @property
    def title(self):
        emoji = SOURCE_EMOJI.get(self.source, '🤖')
        body = self._title_body()
        return f'{emoji} {body}' if body else emoji

    def _title_body(self):
        """取标题正文：优先用原文，没有就用句子拼接；去掉换行/多余空白，截前 N 字。"""
        return self.preview(TITLE_CHARS)

    def preview(self, limit, keyword=''):
        """压平成一行的正文预览。给了关键词且命中时，截取关键词附近的片段。"""
        text = self.display_md.strip()
        if not text:
            text = ''.join(s['text'] for s in self.segments)
        # 压平空白：预览是一行短文本，换行/连续空格都收成单空格
        text = ' '.join(text.split())
        start = text.lower().find(keyword.lower()) if keyword else -1
        if start > limit // 2:
            return '…' + text[start - limit // 4:][:limit]
        return text[:limit]

    # ── 过期 ──

    def is_expired(self, now=None):
        now = now if now is not None else time.time()
        return (now - self.created_at) > RECORD_TTL

    # ── 序列化 ──

    def to_dict(self):
        return {
            'record_id': self.record_id,
            'source': self.source,
            'display_md': self.display_md,
            'segments': self.segments,
            'created_at': self.created_at,
            'interrupted_at_seq': self.interrupted_at_seq,
        }

    @classmethod
    def from_dict(cls, d):
        rec = cls(
            record_id=d.get('record_id') or _new_local_id(),
            source=d.get('source', 'agent'),
            display_md=d.get('display_md', ''),
            created_at=d.get('created_at'),
            interrupted_at_seq=d.get('interrupted_at_seq'),
        )
        for s in d.get('segments', []):
            rec.add_segment(s['seq'], s['text'])
        return rec


def _default_store_path():
    """records.json 路径：%LOCALAPPDATA%\\MeguriTTS\\（不在云同步盘）。
    取不到 LOCALAPPDATA（极端情况）时退回用户主目录下的隐藏目录。"""
    base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    d = os.path.join(base, 'MeguriTTS')
    return os.path.join(d, 'records.json')


class RecordStore:
    """阅读器记录的本地仓库：内存列表 + 节流写盘 + 24h 过期清理。

    记录按 created_at 升序保存（旧在前，新在后）；重新打开旧记录会刷新它的
    created_at（需求 §3【1】：被重新打开的旧记录排到最前）。
    """

    def __init__(self, path=None):
        self.path = path or _default_store_path()
        self._records = {}      # record_id -> ReaderRecord
        self._dirty = False
        self._last_flush = 0.0
        self.load()

    # ── 读盘 / 写盘 ──

    def load(self):
        """从磁盘加载（顺手清过期）。文件不存在/损坏时静默从空开始。"""
        try:
            with open(self.path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            for d in data.get('records', []):
                rec = ReaderRecord.from_dict(d)
                self._records[rec.record_id] = rec
            self._purge_expired()
        except (FileNotFoundError, json.JSONDecodeError, KeyError, TypeError):
            self._records = {}

    def flush(self, force=False):
        """写盘（节流：默认距上次至少 3 秒才真写；force 立即写）。
        无脏数据时不写。写前清过期。"""
        if not self._dirty and not force:
            return
        now = time.time()
        if not force and (now - self._last_flush) < 3.0:
            return
        self._purge_expired()
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            data = {'records': [r.to_dict() for r in self._sorted()]}
            tmp = self.path + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self.path)   # 原子替换，防写一半损坏
            self._dirty = False
            self._last_flush = now
        except OSError as e:
            print(f'[RECORD] flush failed: {e}')

    # ── 记录增改查 ──

    def get_or_create(self, record_id, source, display_md=''):
        """按 id 取记录，没有就新建。返回 ReaderRecord。"""
        rec = self._records.get(record_id)
        if rec is None:
            rec = ReaderRecord(record_id, source, display_md)
            self._records[record_id] = rec
            self._dirty = True
        return rec

    def update_display_md(self, record_id, display_md):
        rec = self._records.get(record_id)
        if rec is not None and display_md and display_md != rec.display_md:
            rec.display_md = display_md
            self._dirty = True

    def add_segment(self, record_id, seq, text):
        rec = self._records.get(record_id)
        if rec is not None and rec.add_segment(seq, text):
            self._dirty = True

    def touch(self, record_id):
        """把记录的时间刷到现在（重新打开旧记录时排到最前）。"""
        rec = self._records.get(record_id)
        if rec is not None:
            rec.created_at = time.time()
            self._dirty = True

    def get(self, record_id):
        return self._records.get(record_id)

    def mark_dirty(self):
        self._dirty = True

    # ── 列表（历史界面用）──

    def _sorted(self):
        """按 created_at 升序（旧→新）。"""
        return sorted(self._records.values(), key=lambda r: r.created_at)

    def list_records(self, source=None):
        """历史界面用：按时间倒序（新→旧）返回，可按来源过滤。"""
        recs = sorted(self._records.values(),
                      key=lambda r: r.created_at, reverse=True)
        if source:
            recs = [r for r in recs if r.source == source]
        return recs

    # ── 过期清理 ──

    def _purge_expired(self):
        now = time.time()
        expired = [rid for rid, r in self._records.items() if r.is_expired(now)]
        for rid in expired:
            del self._records[rid]
        if expired:
            self._dirty = True
