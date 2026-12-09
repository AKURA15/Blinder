"""将剪贴板的粗体标记补到保留原始换行的文本上。"""

from difflib import SequenceMatcher
from html.parser import HTMLParser
import re
from unicodedata import category


_WEIGHT = re.compile(r'(?:^|;)\s*font-weight\s*:\s*(bold|bolder|normal|lighter|\d+)'
                     r'\s*(?:!important\s*)?(?=;|$)', re.IGNORECASE)
_SKIP = {'head', 'script', 'style', 'template', 'title'}
_VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
         'link', 'meta', 'param', 'source', 'track', 'wbr'}


class _ClipboardBold(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack = []
        self.text = []
        self.bold = []

    def handle_starttag(self, tag, attrs):
        if tag in _VOID:
            return
        _, bold, hidden = self.stack[-1] if self.stack else ('', False, False)
        attributes = dict(attrs)
        bold = bold or tag in ('b', 'strong')
        weight = _WEIGHT.search(attributes.get('style') or '')
        if weight:
            value = weight[1].lower()
            bold = value in ('bold', 'bolder') or (value.isdigit() and int(value) >= 600)
        self.stack.append((tag, bold, hidden or tag in _SKIP or 'hidden' in attributes))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        _, bold, hidden = self.stack[-1] if self.stack else ('', False, False)
        if hidden:
            return
        text = [char for char in data if not char.isspace()]
        self.text.extend(text)
        self.bold.extend([bold] * len(text))


def preserve_clipboard_bold(text, rich_html):
    if not rich_html:
        return text

    rich = _ClipboardBold()
    try:
        rich.feed(rich_html)
        rich.close()
    except (AssertionError, ValueError):
        return text
    if not any(rich.bold):
        return text
    positions = [index for index, char in enumerate(text) if not char.isspace()]
    plain = [text[index] for index in positions]
    bold_flags = rich.bold
    if plain != rich.text:
        matches = SequenceMatcher(None, plain, rich.text, autojunk=False).get_matching_blocks()
        matches = [match for match in matches if match.size > 1]
        if sum(match.size for match in matches) < len(rich.text) * 0.75:
            return text
        bold_flags = [False] * len(positions)
        for match in matches:
            bold_flags[match.a:match.a + match.size] = rich.bold[match.b:match.b + match.size]

    result = []
    cursor = 0
    first = None
    last = 0
    for index, bold in zip(positions, bold_flags):
        if first is not None and (not bold or '\n' in text[last:index] or '\r' in text[last:index]):
            result.append(text[cursor:first] + _bold_span(text, first, last))
            cursor = last
            first = None
        if bold:
            if first is None:
                first = index
            last = index + 1
    if first is not None:
        result.append(text[cursor:first] + _bold_span(text, first, last))
        cursor = last
    return ''.join(result) + text[cursor:]


def _bold_span(text, first, last):
    if text[first - 2:first] == '**' and text[last:last + 2] == '**':
        return text[first:last]
    end = last
    if end < len(text) and not text[end].isspace() and category(text[end])[0] not in ('P', 'S'):
        while end > first and category(text[end - 1])[0] in ('P', 'S'):
            end -= 1
    if end == first:
        return text[first:last]
    return f'**{text[first:end]}**{text[end:last]}'
