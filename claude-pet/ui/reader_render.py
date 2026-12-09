# -*- coding: utf-8 -*-
"""渲染整篇 Markdown，并为朗读小段生成正文块内的坐标。"""

from bisect import bisect_right
from collections import Counter
from functools import lru_cache
import html
from html.parser import HTMLParser
import logging
import re

from markdown_it import MarkdownIt

from server.text_utils import _EMOJI_PAT, clean_for_tts, is_bulk_foreign, split_into_segments


_md = MarkdownIt('gfm-like', {'html': False}).disable('linkify')
_INDENTED_BREAK = '<br /><span class="reader-line-indent"></span>'
_md.add_render_rule(
    'softbreak',
    lambda self, tokens, idx, options, env: _INDENTED_BREAK if env.get('preserve_line_breaks') else ' ',
)
_md.add_render_rule(
    'hardbreak',
    lambda self, tokens, idx, options, env: _INDENTED_BREAK if env.get('preserve_line_breaks') else '<br /> ',
)
_IGNORED_CHAR = re.compile(fr'[\s\u200d\ufe0e\ufe0f]|{_EMOJI_PAT.pattern}')
_log = logging.getLogger(__name__)


def _render_image(self, tokens, index, options, env):
    token = tokens[index]
    source = env['book_images'].get(token.attrGet('src'))
    if source is not None:
        token.attrSet('src', source)
    return self.image(tokens, index, options, env)


_md.add_render_rule('image', _render_image)


class _VisibleText(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.parts = []
        self.feed(body)
        self.close()

    def handle_data(self, data):
        self.parts.append(data)


def _normalize_tables(md_text):
    lines = md_text.split('\n')
    out = []
    for index, line in enumerate(lines):
        if not line.strip() and out and out[-1].lstrip().startswith('|'):
            following = next((line for line in lines[index + 1:] if line.strip()), '')
            if following.lstrip().startswith('|'):
                continue
        out.append(line)
    return '\n'.join(out)


def _segment_anchors(blocks, segments, omitted):
    """顺序匹配正文，段落降级不占用精确匹配的位置。"""
    if not blocks or not segments:
        return []
    keys = []
    offsets = []
    boundaries = []
    position = 0
    for _, visible in blocks:
        key = []
        ranges = []
        offset = 0
        for char in visible:
            end = offset + (2 if ord(char) > 0xffff else 1)
            if not _IGNORED_CHAR.fullmatch(char):
                key.append(char)
                ranges.append((offset, end))
            offset = end
        keys.append(''.join(key))
        offsets.append(ranges)
        boundaries.append(position)
        position += len(key) + 1

    # 分隔符保证精确坐标只属于一个正文块。
    document = '\n'.join(keys)
    segment_keys = [_IGNORED_CHAR.sub('', html.unescape(seg['text'])) for seg in segments]
    remaining = Counter(segment_keys)
    omitted_keys = [(block_id, _IGNORED_CHAR.sub('', html.unescape(raw)))
                    for block_id, raw in omitted]
    anchors = [None] * len(segments)
    cursor = 0
    previous_block = -1
    missing = []
    for index, (seg, key) in enumerate(zip(segments, segment_keys)):
        remaining[key] -= 1
        if not key:
            continue
        start = document.find(key, cursor)
        if start < 0:
            missing.append((index, key))
            continue
        block_id = bisect_right(boundaries, start) - 1
        if remaining[key] and any(previous_block < position <= block_id and key in raw
                                  for position, raw in omitted_keys):
            if document.count(key, start) <= remaining[key]:
                continue
        local_start = start - boundaries[block_id]
        ranges = offsets[block_id]
        anchors[index] = {
            'seq': seg['seq'], 'block_id': block_id, 'mode': 'exact',
            'start': ranges[local_start][0],
            'end': ranges[local_start + len(key) - 1][1],
        }
        cursor = start + len(key)
        previous_block = block_id

    if missing:
        raw_keys = [_IGNORED_CHAR.sub('', html.unescape(clean_for_tts(raw)))
                    for raw, _ in blocks]
        exact = [index for index, anchor in enumerate(anchors) if anchor is not None]
        for index, key in missing:
            if any(key in raw for _, raw in omitted_keys):
                continue
            adjacent = bisect_right(exact, index)
            previous = exact[adjacent - 1] if adjacent else None
            following = exact[adjacent] if adjacent < len(exact) else None
            first = anchors[previous]['block_id'] if previous is not None else 0
            last = anchors[following]['block_id'] if following is not None else len(blocks) - 1
            candidates = [block_id for block_id in range(first, last + 1)
                          if key in raw_keys[block_id] and keys[block_id]]
            if len(candidates) == 1:
                block_id = candidates[0]
            elif previous is not None or following is not None:
                nearest = min(
                    (neighbor for neighbor in (previous, following) if neighbor is not None),
                    key=lambda neighbor: abs(index - neighbor),
                )
                block_id = anchors[nearest]['block_id']
            elif first == last and keys[first]:
                block_id = first
            else:
                continue
            anchors[index] = {
                'seq': segments[index]['seq'], 'block_id': block_id, 'mode': 'fallback',
            }
            _log.debug('第 %s 句使用段落高亮，正文块 %s', segments[index]['seq'], block_id)

    return [anchor for anchor in anchors if anchor is not None]


def render_ocr(text, engine_segs):
    """把译文按纯文本显示，并复用普通阅读器的逐句坐标。"""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    body = ''.join(f'<p data-reader-block="{index}">{html.escape(line)}</p>'
                   for index, line in enumerate(lines))
    return {'html': body, 'segs': _segment_anchors([(line, line) for line in lines], engine_segs, ())}


@lru_cache(maxsize=128)
def reader_character_count(text, *, markdown=False):
    if markdown:
        body = render_reader(text, ())['html']
        text = ''.join(_VisibleText(body).parts)
    return len(''.join(text.split()))


def render_reader(display_md, engine_segs, *, preserve_line_breaks=False, book_segments=None,
                  block_offset=0, book_images=None):
    """返回正文 HTML 和按 seq 索引的段落内 UTF-16 坐标。"""
    env = {'preserve_line_breaks': preserve_line_breaks, 'book_images': book_images or {}}
    tokens = _md.parse(_normalize_tables(display_md or ''), env)
    output = []
    blocks = []
    omitted = []
    list_types = []
    list_prefixes = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token.type in ('fence', 'code_block'):
            omitted.append((len(blocks), token.content))
        elif token.type == 'table_open':
            end = index
            while tokens[end].type != 'table_close':
                if tokens[end].type == 'inline':
                    omitted.append((len(blocks), tokens[end].content))
                end += 1
            output.append(_md.renderer.render(tokens[index - 1:end + 1], _md.options, env))
            index = end + 1
        elif token.type in ('paragraph_open', 'heading_open'):
            inline = tokens[index]
            index += 2
            prefix = list_prefixes[-1] if list_prefixes else ''
            if list_prefixes:
                list_prefixes[-1] = ''
            raw = prefix + inline.content
            if book_segments is None and token.type == 'paragraph_open' and is_bulk_foreign(raw):
                omitted.append((len(blocks), raw))
                continue
            body = html.escape(prefix) + _md.renderer.renderInline(inline.children, _md.options, env)
            visible = ''.join(_VisibleText(body).parts)
            output.append(f'<{token.tag} data-reader-block="{block_offset + len(blocks)}">{body}</{token.tag}>')
            blocks.append((raw, visible))
        elif token.type in ('bullet_list_open', 'ordered_list_open'):
            list_types.append(token.type)
            output.append(f'<{token.tag}>')
        elif token.type in ('bullet_list_close', 'ordered_list_close'):
            list_types.pop()
            output.append(f'</{token.tag}>')
        elif token.type == 'list_item_open':
            ordered = list_types[-1] == 'ordered_list_open'
            list_prefixes.append(f'{token.info}{token.markup} ' if ordered and token.info else '')
            output.append('<li>')
        elif token.type == 'list_item_close':
            list_prefixes.pop()
            output.append('</li>')
        elif token.type in ('blockquote_open', 'blockquote_close'):
            output.append('<blockquote>' if token.nesting == 1 else '</blockquote>')

    if book_segments is not None:
        anchors = []
        for index, block in enumerate(blocks):
            visible = block[1]
            segments = []
            for text in split_into_segments(_EMOJI_PAT.sub('', visible)):
                segments.append({'seq': len(book_segments), 'text': text})
                book_segments.append(text)
            for anchor in _segment_anchors([block], segments, ()):
                anchor['block_id'] = block_offset + index
                anchors.append(anchor)
        return {'html': ''.join(output), 'segs': anchors, 'blocks': len(blocks)}
    return {'html': ''.join(output), 'segs': _segment_anchors(blocks, engine_segs, omitted)}
