# -*- coding: utf-8 -*-
"""电子书书库索引、文件夹扫描和阅读状态持久化。"""

from dataclasses import asdict, dataclass, field, replace
import hashlib
import json
import os
import time
from uuid import uuid4

from .book_parser import SUPPORTED_EXTENSIONS, inspect_book


def _default_path():
    base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    return os.path.join(base, 'MeguriTTS', 'book_library.json')


def _canonical(path):
    return os.path.normcase(os.path.abspath(path))


def _book_id(path):
    return hashlib.sha1(_canonical(path).encode('utf-8')).hexdigest()[:20]


@dataclass
class BookEntry:
    book_id: str
    path: str
    root: str
    relative_path: str
    title: str
    author: str = ''
    format: str = ''
    cover_path: str = ''
    size: int = 0
    mtime: float = 0.0
    missing: bool = False
    progress: dict = field(default_factory=dict)
    bookmarks: list = field(default_factory=list)

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        return cls(**{key: data[key] for key in cls.__dataclass_fields__ if key in data})


class BookLibraryStore:
    """书库索引。

    只记录原文件位置和阅读状态，扫描不会复制或改写用户的电子书文件。
    """

    def __init__(self, path=None):
        self.path = os.path.abspath(path or _default_path())
        self.cover_dir = os.path.join(os.path.dirname(self.path), 'book_covers')
        self.roots = []
        self.last_book_id = ''
        self.books = {}
        self.folders = {}
        self.scan_errors = []
        self._dirty = False
        self.load()

    def load(self):
        try:
            with open(self.path, 'r', encoding='utf-8') as handle:
                data = json.load(handle)
            if not isinstance(data, dict):
                raise ValueError('书库格式错误')
            self.roots = [p for p in data.get('roots', []) if isinstance(p, str)]
            self.last_book_id = data.get('last_book_id', '')
            self.books = {
                item['book_id']: BookEntry.from_dict(item)
                for item in data.get('books', [])
                if isinstance(item, dict) and item.get('book_id')
            }
        except (OSError, TypeError, ValueError, KeyError):
            self.roots = []
            self.books = {}
            self.last_book_id = ''

    def save(self, force=False):
        if not self._dirty and not force:
            return
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            payload = {
                'roots': self.roots,
                'last_book_id': self.last_book_id,
                'books': [book.to_dict() for book in self.books.values()],
            }
            temporary = self.path + '.tmp'
            with open(temporary, 'w', encoding='utf-8') as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            os.replace(temporary, self.path)
            self._dirty = False
        except OSError as exc:
            print(f'[BOOKS] save failed: {exc}')

    def add_root(self, path):
        path = os.path.abspath(path)
        if not os.path.isdir(path):
            return False
        if _canonical(path) in {_canonical(item) for item in self.roots}:
            return False
        self.roots.append(path)
        self._dirty = True
        return True

    def scan(self):
        """扫描所有根目录，返回当前可见书籍。"""
        discovered = {}
        self.folders = {}
        self.scan_errors = []
        for root in self.roots:
            self.folders[root] = []
            for directory, _, filenames in os.walk(root, onerror=self.scan_errors.append):
                if directory != root:
                    self.folders[root].append(os.path.relpath(directory, root))
                for filename in filenames:
                    path = os.path.join(directory, filename)
                    if os.path.splitext(filename)[1].lower() not in SUPPORTED_EXTENSIONS:
                        continue
                    try:
                        stat = os.stat(path)
                        book_id = _book_id(path)
                        old = self.books.get(book_id)
                        if old and old.size == stat.st_size and old.mtime == stat.st_mtime:
                            entry = replace(old, missing=False)
                        else:
                            document = inspect_book(path)
                            entry = BookEntry(
                                book_id=book_id,
                                path=os.path.abspath(path),
                                root=os.path.abspath(root),
                                relative_path=os.path.relpath(path, root),
                                title=document.title,
                                author=document.author,
                                format=os.path.splitext(filename)[1].lower().lstrip('.'),
                                size=stat.st_size,
                                mtime=stat.st_mtime,
                                progress=old.progress if old else {},
                                bookmarks=old.bookmarks if old else [],
                            )
                            if document.cover_bytes:
                                entry.cover_path = self._save_cover(book_id, document.cover_bytes)
                        if book_id not in discovered:
                            entry.root = os.path.abspath(root)
                            entry.relative_path = os.path.relpath(path, root)
                            discovered[book_id] = entry
                    except Exception as exc:
                        self.scan_errors.append(f'{path}：{exc}')
        for book_id, entry in self.books.items():
            if book_id not in discovered:
                discovered[book_id] = replace(entry, missing=True)
        if discovered != self.books:
            self._dirty = True
        self.books = discovered
        self.save()
        return self.visible_books()

    def _save_cover(self, book_id, data):
        try:
            os.makedirs(self.cover_dir, exist_ok=True)
            path = os.path.join(self.cover_dir, book_id + '.cover')
            with open(path, 'wb') as handle:
                handle.write(data)
            return path
        except OSError:
            return ''

    def visible_books(self):
        return sorted(
            (book for book in self.books.values() if not book.missing and os.path.isfile(book.path)),
            key=lambda book: (book.title.casefold(), book.path.casefold()),
        )

    def get(self, book_id):
        return self.books.get(book_id)

    def mark_opened(self, book_id):
        self.last_book_id = book_id
        self._dirty = True

    def set_progress(self, book_id, position):
        book = self.books.get(book_id)
        if book is None:
            return
        if any(book.progress.get(key) != value for key, value in position.items()):
            book.progress = dict(position, updated_at=time.time())
            self._dirty = True

    def add_bookmark(self, book_id, position, label):
        book = self.books.get(book_id)
        if book is None:
            return None
        bookmark = dict(position, id=uuid4().hex, label=label, created_at=time.time())
        book.bookmarks.append(bookmark)
        self._dirty = True
        return bookmark

    def remove_bookmark(self, book_id, bookmark_id):
        book = self.books.get(book_id)
        if book is None:
            return False
        old = len(book.bookmarks)
        book.bookmarks = [item for item in book.bookmarks if item.get('id') != bookmark_id]
        if len(book.bookmarks) == old:
            return False
        self._dirty = True
        return True

    def search(self, query='', *, books=None):
        query = (query or '').strip().casefold()
        books = self.visible_books() if books is None else list(books)
        if not query:
            return books
        return [book for book in books if query in book.title.casefold()
                or query in book.author.casefold()]
