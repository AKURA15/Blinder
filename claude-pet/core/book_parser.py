# -*- coding: utf-8 -*-
"""将本地 TXT、Markdown、EPUB 转成阅读器使用的章节。"""

import base64
from dataclasses import dataclass, field
from pathlib import Path
import posixpath
import re
from urllib.parse import unquote, urlsplit


SUPPORTED_EXTENSIONS = {'.txt', '.md', '.markdown', '.epub'}
_CHAPTER = re.compile(r'^(?:第[〇零一二三四五六七八九十百千两\d]+[章节回卷篇部]|Chapter\s+\d+\b)', re.I)
_IMAGE_TYPES = {'image/jpeg', 'image/png', 'image/gif', 'image/webp'}


@dataclass
class BookChapter:
    chapter_id: str
    text: str


@dataclass
class BookDocument:
    title: str
    author: str = ''
    cover_bytes: bytes = b''
    chapters: list = field(default_factory=list)
    toc: list = field(default_factory=list)
    images: dict = field(default_factory=dict)


def _read_text(path):
    raw = path.read_bytes()
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        return raw.decode('utf-16')
    try:
        return raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        return raw.decode('gb18030')


def _text_document(path):
    text = _read_text(path)
    lines = text.splitlines(keepends=True)
    if path.suffix.lower() == '.txt':
        headings = [(index, line.strip(), 1) for index, line in enumerate(lines)
                    if len(line.strip()) <= 80 and _CHAPTER.match(line.strip())]
        title_lines = {heading[0] for heading in headings}
        for index, line in enumerate(lines):
            visible = re.sub(r'([\\\x60*{}\[\]()#+.!_<>|~-])', r'\\\1', line.strip())
            lines[index] = ('# ' if index in title_lines else '') + visible + '\n\n'
    else:
        from markdown_it import MarkdownIt

        tokens = MarkdownIt().parse(text)
        headings = [(token.map[0], tokens[index + 1].content, int(token.tag[1:]))
                    for index, token in enumerate(tokens)
                    if token.type == 'heading_open' and token.level == 0 and token.tag in ('h1', 'h2', 'h3')]
    starts = sorted({0, *(index for index, _, _ in headings)})
    chapters = [BookChapter(str(start), ''.join(lines[start:end]))
                for start, end in zip(starts, starts[1:] + [len(lines)])]
    toc = [(str(index), title, level) for index, title, level in headings]
    return BookDocument(path.stem, chapters=chapters, toc=toc)


def _epub_metadata(book, fallback):
    from ebooklib import ITEM_COVER, ITEM_IMAGE

    titles = book.get_metadata('DC', 'title')
    creators = book.get_metadata('DC', 'creator')
    cover = next(iter(book.get_items_of_type(ITEM_COVER)), None)
    if cover is None:
        for value, attrs in book.get_metadata('OPF', 'meta'):
            if attrs.get('name') == 'cover':
                cover = book.get_item_with_id(attrs.get('content') or value)
                break
    if cover is None:
        cover = next((item for item in book.get_items_of_type(ITEM_IMAGE)
                      if item.get_id().lower() == 'cover'), None)
    return BookDocument(
        (titles[0][0] or '').strip() if titles and titles[0][0] else fallback,
        '、'.join(value.strip() for value, _ in creators if value),
        cover.get_content() if cover and cover.media_type in _IMAGE_TYPES else b'',
    )


def _epub_toc(entries, level=1):
    for entry in entries:
        node, children = entry if isinstance(entry, (tuple, list)) else (entry, ())
        href = getattr(node, 'href', None)
        if href:
            link = urlsplit(href)
            yield (unquote(link.path), unquote(link.fragment), node.title, level)
        yield from _epub_toc(children, level + bool(href))


def _epub_document(path, metadata_only):
    from ebooklib import epub

    book = epub.read_epub(str(path), options={'ignore_ncx': False})
    document = _epub_metadata(book, path.stem)
    if metadata_only:
        return document

    from bs4 import BeautifulSoup
    from markdownify import MarkdownConverter

    converter = MarkdownConverter(heading_style='ATX')
    entries = list(_epub_toc(book.toc))
    fragments = {}
    for name, fragment, _, _ in entries:
        if fragment:
            fragments.setdefault(name, set()).add(fragment)
    images = {unquote(item.file_name): (item, f'meguritts-book-image:{index}')
              for index, item in enumerate(book.get_items()) if item.media_type in _IMAGE_TYPES}
    destinations = {}
    for item_id, _ in book.spine:
        item = book.get_item_with_id(item_id)
        if not isinstance(item, epub.EpubHtml) or isinstance(item, epub.EpubNav):
            continue
        name = unquote(item.file_name)
        soup = BeautifulSoup(item.get_body_content(), 'html.parser')
        for excluded in soup.select('script, style, iframe, object, form'):
            excluded.decompose()
        for image in soup.select('svg image'):
            source = image.get('href') or image.get('xlink:href')
            if not source:
                continue
            svg = image.find_parent('svg')
            replacement = soup.new_tag('img', src=source)
            image.replace_with(replacement)
            if svg.parent.name in {'[document]', 'article', 'div', 'figure', 'section'}:
                replacement.wrap(soup.new_tag('p'))
        for image in soup.select('img[src]'):
            source = urlsplit(image['src'])
            match = None if source.scheme or source.netloc else images.get(
                posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(source.path)))
            )
            if match:
                asset, reference = match
                if reference not in document.images:
                    encoded = base64.b64encode(asset.get_content()).decode('ascii')
                    document.images[reference] = f'data:{asset.media_type};base64,{encoded}'
                image['src'] = reference
            else:
                image.decompose()
        for link in soup.select('a[href]'):
            destination = urlsplit(link['href'])
            if destination.scheme not in {'http', 'https'}:
                del link['href']

        marker_ids = {}
        for number, fragment in enumerate(sorted(fragments.get(name, ()))):
            target = soup.find(id=fragment) or soup.find('a', attrs={'name': fragment})
            if target is None:
                continue
            while target.parent and target.name not in {
                'p', 'div', 'section', 'article', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
            } and target.parent.name != '[document]':
                target = target.parent
            marker = soup.new_tag('p')
            key = f'MeguriTTSChapterBoundary{number}Z'
            marker.string = key
            marker_ids[key] = fragment
            target.insert_before(marker)
        markdown = converter.convert_soup(soup)
        chapter_id = name
        destinations[name, ''] = chapter_id
        for part in re.split(r'(?m)^(MeguriTTSChapterBoundary\d+Z)\s*$', markdown):
            if part in marker_ids:
                fragment = marker_ids[part]
                chapter_id = f'{name}#{fragment}'
                destinations[name, fragment] = chapter_id
            else:
                document.chapters.append(BookChapter(chapter_id, part))
    document.toc = [(destinations.get((name, fragment), destinations.get((name, ''))), title, level)
                    for name, fragment, title, level in entries if (name, '') in destinations]
    if not document.chapters:
        raise ValueError('EPUB 没有可阅读的章节')
    return document


def load_book(path):
    path = Path(path)
    if path.suffix.lower() == '.epub':
        return _epub_document(path, metadata_only=False)
    return _text_document(path)


def inspect_book(path):
    """扫描书架时只读元数据，正文在打开书籍时解析。"""
    path = Path(path)
    if path.suffix.lower() == '.epub':
        return _epub_document(path, metadata_only=True)
    return BookDocument(path.stem)
