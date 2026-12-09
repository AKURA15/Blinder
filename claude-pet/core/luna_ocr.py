"""适配 LunaTranslator 的原生框选窗口和内置离线 OCR。"""

import ctypes
from functools import lru_cache
import os
from pathlib import Path


_COMPONENTS = Path(__file__).resolve().parents[1] / 'vendor' / 'luna_ocr'
_SELECTED = ctypes.CFUNCTYPE(None, *([ctypes.c_int] * 6),
                            ctypes.POINTER(ctypes.c_char), ctypes.c_size_t)
_OCR_TEXT = ctypes.CFUNCTYPE(None, *([ctypes.c_float] * 8), ctypes.c_char_p)
_OCR_ERROR = ctypes.CFUNCTYPE(None, ctypes.c_char_p)


@lru_cache(maxsize=2)
def _load_library(name):
    if os.name != 'nt' or ctypes.sizeof(ctypes.c_void_p) != 8:
        raise ValueError('屏幕 OCR 需要 64 位 Windows 和 64 位 Python。')
    directory = _COMPONENTS / 'DLL64'
    try:
        with os.add_dll_directory(str(directory)):
            return ctypes.CDLL(str(directory / name))
    except OSError as exc:
        reason = exc.__cause__ or exc   # 打包后 PyInstaller 会包一层，原始错误在 __cause__
        raise ValueError(f'无法加载 OCR 组件 {name}（{reason}），请检查项目的 vendor/luna_ocr 目录。') from exc


def preload_ocr():
    """在 Qt 导入前加载原生组件，避免 Windows DLL 初始化冲突。"""
    for name in ('NativeUtils.dll', 'CVUtils.dll'):
        try:
            _load_library(name)
        except ValueError as exc:
            print(f'[OCR] {exc}')


def select_region():
    from PyQt5.QtGui import QImage

    native = _load_library('NativeUtils.dll')
    select = native.CreateSelectRangeWindow
    select.argtypes = (ctypes.c_void_p, ctypes.c_float, ctypes.c_int, ctypes.c_int,
                       ctypes.c_int, ctypes.c_float, _SELECTED)
    select.restype = None
    selection = []

    @_SELECTED
    def selected(x1, y1, x2, y2, x_offset, y_offset, buffer, size):
        left, right = sorted((x1, x2))
        top, bottom = sorted((y1, y2))
        if right > left and bottom > top:
            selection.append((left, top, right - left, bottom - top,
                              ctypes.string_at(buffer, size) if buffer and size else b''))

    select(None, 0.3, 0, 0, 0, 1.0, selected)
    if not selection:
        return None
    left, top, width, height, image_data = selection[0]
    screenshot = QImage.fromData(image_data)
    if screenshot.isNull():
        raise ValueError('无法读取屏幕截图。')
    return screenshot.copy(left, top, width, height)


def _sort_text_lines(boxes, texts, vertical, space):
    """沿用 LunaTranslator 的分组和顺序，同时保留每行的位置。"""
    row_axis = 0 if vertical else 1
    column_axis = 1 - row_axis
    centers = [((left + right) / 2, (top + bottom) / 2)
               for left, top, right, bottom in boxes]
    ranges = [((left, right), (top, bottom)) for left, top, right, bottom in boxes]
    groups = []
    used = set()
    for index, center in enumerate(centers):
        if index in used:
            continue
        row = [index]
        low, high = ranges[index][row_axis]
        for other in range(index + 1, len(centers)):
            if other in used:
                continue
            other_low, other_high = ranges[other][row_axis]
            if (other_low < center[row_axis] < other_high
                    and low < centers[other][row_axis] < high):
                row.append(other)
                used.add(other)
        row.sort(key=lambda item: centers[item][column_axis])
        groups.append(row)
    groups.sort(key=lambda row: centers[row[0]][row_axis], reverse=vertical)
    lines = []
    for row in groups:
        lefts, tops, rights, bottoms = zip(*(boxes[item] for item in row))
        bounds = (min(lefts), min(tops), max(rights), max(bottoms))
        lines.append((space.join(texts[item] for item in row), bounds))
    return lines


def _join_wrapped_lines(lines, space):
    """用相邻两行的行距、缩进和右侧留白判断是否为同一段。"""
    parts = [lines[0][0]]
    for (previous, previous_bounds), (current, bounds) in zip(lines, lines[1:]):
        previous_left, previous_top, previous_right, previous_bottom = previous_bounds
        left, top, right, bottom = bounds
        line_height = (previous_bottom - previous_top + bottom - top) / 2
        gap = top - previous_bottom
        right_margin = line_height * (4 if space else 2)
        if (gap > line_height * 0.85
                or left > previous_left + line_height * 0.75
                or left >= previous_right or right <= previous_left
                or right > previous_right + right_margin):
            parts.append('\n')
        elif space or (previous[-1].isascii() and previous[-1].isalnum()
                       and current[0].isascii() and current[0].isalnum()):
            parts.append(' ')
        parts.append(current)
    return ''.join(parts)


class LocalOCR:
    def __init__(self):
        self._handle = None
        library = self._library = _load_library('CVUtils.dll')
        library.OcrLoadRuntime.argtypes = ()
        library.OcrLoadRuntime.restype = ctypes.c_bool
        library.OcrInit.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                    ctypes.c_int32, ctypes.c_bool, ctypes.c_uint64,
                                    ctypes.c_char_p, _OCR_ERROR)
        library.OcrInit.restype = ctypes.c_void_p
        library.OcrDestroy.argtypes = (ctypes.c_void_p,)
        library.OcrDestroy.restype = None
        library.cvMatFromRGB888.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int)
        library.cvMatFromRGB888.restype = ctypes.c_void_p
        library.cvMatDestroy.argtypes = (ctypes.c_void_p,)
        library.cvMatDestroy.restype = None
        library.OcrDetect.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int32,
                                      _OCR_TEXT, _OCR_ERROR)
        library.OcrDetect.restype = None

        model = _COMPONENTS / 'model'
        paths = [model / name for name in ('det.onnx', 'rec.onnx', 'dict.txt')]
        if not all(path.is_file() for path in paths):
            raise ValueError('离线 OCR 模型文件不完整。')
        errors = []
        with os.add_dll_directory(str(_COMPONENTS / 'DLL64')):
            if not library.OcrLoadRuntime():
                raise ValueError('无法启动离线 OCR 组件。')
            self._handle = library.OcrInit(*(str(path) for path in paths), 2, False, 0, b'',
                                           _OCR_ERROR(errors.append))
        if errors or not self._handle:
            self.close()
            raise ValueError('无法加载离线 OCR 模型。')

    def close(self):
        if self._handle:
            self._library.OcrDestroy(self._handle)
            self._handle = None

    def read(self, image, source_language):
        from PyQt5.QtGui import QImage

        library = self._library
        image = image.convertToFormat(QImage.Format_RGB888)
        mat = library.cvMatFromRGB888(int(image.bits()), image.width(), image.height(),
                                      image.bytesPerLine())
        if not mat:
            raise ValueError('无法读取框选区域的图像。')
        boxes, texts, errors = [], [], []

        @_OCR_TEXT
        def recognized(x1, y1, x2, y2, x3, y3, x4, y4, text):
            decoded = text.decode('utf-8', errors='replace').strip() if text else ''
            if decoded:
                boxes.append((min(x1, x2, x3, x4), min(y1, y2, y3, y4),
                              max(x1, x2, x3, x4), max(y1, y2, y3, y4)))
                texts.append(decoded)

        try:
            library.OcrDetect(self._handle, mat, 2, recognized, _OCR_ERROR(errors.append))
        finally:
            library.cvMatDestroy(mat)
        if errors:
            raise ValueError('离线 OCR 识别失败，请缩小框选区域后重试。')
        if not texts:
            raise ValueError('框选区域中没有识别出文字。')

        horizontal = sum(right - left >= bottom - top for left, top, right, bottom in boxes)
        contains_cjk = any('\u3040' <= character <= '\u9fff' for text in texts for character in text)
        space = '' if source_language in ('zh-CN', 'zh-TW', 'ja') or (
            source_language == 'auto' and contains_cjk) else ' '
        vertical = horizontal * 2 < len(boxes)
        lines = _sort_text_lines(boxes, texts, vertical, space)
        if vertical:
            return '\n'.join(text for text, _ in lines)
        return _join_wrapped_lines(lines, space)
