"""
Blinder 启动入口
==================
后台线程启动桥接服务器，主线程启动桌面气泡与阅读器。

用法：
    python main.py              # 默认端口 9876
    python main.py --port 9999  # 自定义端口
"""

import ctypes
import errno
from http.server import HTTPServer
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import socket
import sys
import threading
import time

# 将当前目录加入路径，方便导入同目录模块
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from version import APP_NAME, VERSION

if os.name == 'nt':
    import msvcrt


class _WindowsLogHandler(RotatingFileHandler):
    """让使用不同端口的进程也能共享同一份日志并轮转。"""

    def emit(self, record):
        try:
            with open(self.baseFilename + '.lock', 'ab') as lock:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    super().emit(record)
                finally:
                    self.close()
        except OSError:
            self.handleError(record)


class _LogStream:
    """按行接收 print 输出，各线程的未完成行分别保留。"""

    encoding = 'utf-8'

    def __init__(self, level):
        self._level = level
        self._local = threading.local()

    def write(self, text):
        lines = (getattr(self._local, 'pending', '') + text).split('\n')
        self._local.pending = lines.pop()
        for line in lines:
            if line:
                logging.log(self._level, line)
        return len(text)

    def flush(self):
        pending = getattr(self._local, 'pending', '')
        if pending:
            self._local.pending = ''
            logging.log(self._level, pending)


def setup_logging():
    directory = Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'MeguriTTS' / 'logs'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'meguritts.log'
    handler_type = _WindowsLogHandler if os.name == 'nt' else RotatingFileHandler
    handlers = [handler_type(path, maxBytes=1024 * 1024, backupCount=3,
                             encoding='utf-8', errors='backslashreplace', delay=True)]
    console = sys.stderr if sys.stderr is not None else sys.stdout
    if console is not None:
        handlers.append(logging.StreamHandler(console))
    logging.basicConfig(level=logging.INFO, handlers=handlers, force=True,
                        format='%(asctime)s [%(levelname)s] %(message)s')
    # logging 的内部报错也会写 stderr，重定向后应避免递归写入失败的日志。
    logging.raiseExceptions = False
    sys.stdout = _LogStream(logging.INFO)
    sys.stderr = _LogStream(logging.ERROR)
    return path


def _show_error(message):
    if os.name == 'nt':
        ctypes.windll.user32.MessageBoxW(None, message, APP_NAME, 0x10)
    else:
        from PyQt5.QtWidgets import QApplication, QMessageBox
        app = QApplication.instance() or QApplication([])
        QMessageBox.critical(None, app.applicationName(), message)


def _install_exception_hooks(log_path):
    def main_exception(exc_type, exc_value, exc_traceback):
        logging.critical('主线程发生未捕获异常', exc_info=(exc_type, exc_value, exc_traceback))
        _show_error(f'{APP_NAME} 运行出错，即将退出。\n\n日志文件：\n{log_path}')
        qt_core = sys.modules.get('PyQt5.QtCore')
        if qt_core is not None and qt_core.QCoreApplication.instance() is not None:
            qt_core.QCoreApplication.exit(1)

    def thread_exception(args):
        if args.exc_type is not SystemExit:
            logging.error('后台线程 %s 发生未捕获异常', args.thread.name,
                          exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = main_exception
    threading.excepthook = thread_exception


def _notify_instance(name):
    from PyQt5.QtNetwork import QLocalSocket

    client = QLocalSocket()
    client.connectToServer(name)
    if not client.waitForConnected(100):
        return False
    if client.write(b'open-reader\n') < 0:
        raise RuntimeError(f'无法通知已运行的 {APP_NAME}（{name}）：{client.errorString()}')
    client.flush()
    if client.bytesToWrite() and not client.waitForBytesWritten(1000):
        raise RuntimeError(f'无法通知已运行的 {APP_NAME}（{name}）：{client.errorString()}')
    client.disconnectFromServer()
    return True


def claim_instance(name, parent=None):
    """返回本实例的监听器和锁，或在通知已有实例后返回 None。

    Windows 允许多个 QLocalServer 监听同名管道，用进程锁防止同时启动。
    """
    from PyQt5.QtCore import QDir, QLockFile
    from PyQt5.QtNetwork import QLocalServer

    lock = QLockFile(QDir.temp().filePath(f'{name}.lock'))
    lock.setStaleLockTime(0)
    deadline = time.monotonic() + 3
    while not lock.tryLock():
        if _notify_instance(name):
            return None
        if time.monotonic() >= deadline:
            raise RuntimeError(f'无法连接到正在启动的 {APP_NAME}（{name}）。')
        time.sleep(0.05)

    server = QLocalServer(parent)
    server.setSocketOptions(QLocalServer.UserAccessOption)
    QLocalServer.removeServer(name)
    if not server.listen(name):
        lock.unlock()
        raise RuntimeError(f'无法监听 {APP_NAME} 本地连接：{server.errorString()}')
    return server, lock


def connect_instance_reader(server, open_reader):
    def read_request(client):
        while client.canReadLine():
            if client.readLine() == b'open-reader\n':
                logging.info('收到重复启动请求，打开阅读器。')
                open_reader()

    def receive():
        while server.hasPendingConnections():
            client = server.nextPendingConnection()
            client.readyRead.connect(lambda client=client: read_request(client))
            client.disconnected.connect(client.deleteLater)
            read_request(client)

    server.newConnection.connect(receive)
    receive()


class _BridgeServer(HTTPServer):
    def server_bind(self):
        if os.name == 'nt':
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def _create_app():
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QApplication
    from PyQt5 import QtWebEngineWidgets  # noqa: F401

    if os.name == 'nt':
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_NAME)

    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
    QApplication.setApplicationName(APP_NAME)
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    return app


def main():
    # 解析命令行参数
    port = 9876
    if '--port' in sys.argv:
        try:
            idx = sys.argv.index('--port')
            port = int(sys.argv[idx + 1])
            if not 1 <= port <= 65535:
                raise ValueError(port)
        except (ValueError, IndexError):
            print("Usage: python main.py [--port <port>]")
            return 1

    os.environ['PET_PORT'] = str(port)
    from core.luna_ocr import preload_ocr
    preload_ocr()
    app = _create_app()
    instance = claim_instance(f'{APP_NAME}-{port}', app)
    if instance is None:
        logging.info('已通知端口 %s 的 %s 打开阅读器。', port, APP_NAME)
        return 0

    local_server, lock = instance
    try:
        return _run_app(app, local_server, port)
    finally:
        local_server.close()
        lock.unlock()


def _run_app(app, local_server, port):
    from server import HookHandler
    from ui.tray import load_icon

    app.setWindowIcon(load_icon())
    try:
        bridge = _BridgeServer(('127.0.0.1', port), HookHandler)
    except OSError as exc:
        address_error = getattr(exc, 'winerror', None) in (10048, 10013)
        if not address_error and exc.errno not in (errno.EADDRINUSE, errno.EACCES):
            raise
        logging.exception('无法绑定桥接端口 %s', port)
        _show_error(f'无法使用桥接端口 {port}，该端口可能已被其他程序占用。\n\n'
                    '请关闭占用端口的程序，或用 --port 指定其他空闲端口（例如 --port 9898）。')
        return 1

    return _run_ui(app, local_server, bridge, port)


def _run_ui(app, local_server, bridge, port):
    from server.http_handler import configure_agent_reading
    from core.app_config import get_agent_reading
    from ui.tray import AppTray

    if get_agent_reading():
        try:
            configure_agent_reading(True, port)
        except (OSError, ValueError) as exc:
            print(f'[Agent 朗读] 更新全局钩子失败：{exc}')

    print("=" * 50)
    print(f"  {APP_NAME} v{VERSION} · 桌面气泡与阅读器")
    print("=" * 50)
    print()
    print(f"  Bridge server: http://localhost:{port}")
    print(f"  State API:     GET  http://localhost:{port}/state")
    print(f"  Segments API:  GET  http://localhost:{port}/segments")
    print(f"  Hook endpoint: POST http://localhost:{port}/hook")
    print()
    print("  拖动气泡可移动，双击打开阅读器，悬停后可打开设置。")
    print("  右键托盘图标可退出。")
    print()

    def serve_bridge():
        with bridge:
            bridge.serve_forever(poll_interval=0.1)

    server_thread = threading.Thread(
        target=serve_bridge,
        daemon=True,
        name='pet-server'
    )
    server_thread.start()

    # 在主线程启动 PyQt5 界面（阻塞直到关闭）
    try:
        from PyQt5.QtCore import Qt
        from core.playback_engine import PlaybackEngine
        from ui import PetWindow, ReaderWindow
        from ui.clipboard_watcher import ClipboardWatcher
        from ui.ocr_capture import OcrCapture

        # 桌面气泡与阅读器共用同一个播放核心（同步高亮、零 IPC）
        engine = PlaybackEngine()
        pet = PetWindow(engine=engine)
        reader = ReaderWindow(engine)
        pet.set_reader(reader)   # 双击桌面前端打开或唤起阅读器

        # 剪贴板导入（3b）+ 统一键盘中枢（4a）：
        # 全局监听剪贴板变动 + 3 秒内空格 → 本地导入朗读；
        # 悬停桌宠/阅读器前台时，空格三义（单按/双击/长按）+ ↑↓ 切歌。
        clip_watcher = ClipboardWatcher(app)
        ocr_capture = OcrCapture(engine, app)
        clip_watcher.capture_ocr.connect(ocr_capture.start, Qt.QueuedConnection)

        # ── 4a 注入悬停/焦点判定回调（主线程定时器会调用、缓存结果供后台读） ──
        from PyQt5.QtGui import QCursor
        clip_watcher.set_pet_hover_check(
            lambda: pet.isVisible() and pet._hover_union_contains(QCursor.pos())
        )
        clip_watcher.set_reader_active_check(
            reader.accepts_reader_shortcuts
        )
        clip_watcher.set_reader_text_input_check(reader.has_text_input_focus)

        # ── 3b 剪贴板导入信号接线 ──
        from ui.clipboard_format import preserve_clipboard_bold

        clip_watcher.import_text.connect(
            lambda text, rich_html: engine.add_record(
                'clipboard', preserve_clipboard_bold(text, rich_html),
            )
        )
        clip_watcher.import_image.connect(
            lambda: print('[OCR] 请按 F3 框选屏幕上要识别的文字。')
        )

        # ── 4a 快捷键信号接线 ──
        # 空格单按：空闲 + 阅读器可见 → 从阅读器【当前页】第一句开始念（不从头，用户需求）；
        # 其余情形（正在朗读→暂停、已暂停→续播、阅读器没开）→ 走引擎默认 toggle_pause。
        def _on_single_click():
            if reader.handle_play_shortcut():
                return
            if engine.cur_idx < 0 and reader.isVisible():
                reader.play_current_page()
            else:
                engine.toggle_pause()
        clip_watcher.single_click.connect(_on_single_click)
        clip_watcher.double_click.connect(engine.stop_all)
        clip_watcher.long_press.connect(
            lambda: reader.toggle_ebook_mode() if reader.accepts_reader_shortcuts() else None
        )
        clip_watcher.prev_bubble.connect(engine.prev_bubble)
        clip_watcher.next_bubble.connect(engine.next_bubble)

        # ── 4b 快捷键信号接线 ──
        # ←/→ 翻页：只在阅读器前台才动（page_turn 内部走网页 pageTurn，桌宠无页概念）。
        # 键盘中枢已限定 ←/→ 仅阅读器前台才发这两个信号，这里直接接。
        clip_watcher.prev_page.connect(reader.prev_page)
        clip_watcher.next_page.connect(reader.next_page)
        # Ctrl+↑/↓ 切记录：只切显示不自动念（与点历史界面一致，engine.switch_record 内实现）。
        clip_watcher.switch_record_prev.connect(lambda: reader.switch_normal_record(-1))
        clip_watcher.switch_record_next.connect(lambda: reader.switch_normal_record(1))

        # 退出收尾：停剪贴板监听(pynput 后台线程) + 引擎写盘 + 停 TTS。
        def _cleanup():
            tray.hide()
            try:
                clip_watcher.stop()
                reader.shutdown()
            finally:
                engine.shutdown()
        pet.show()
        tray = AppTray(app, pet, pet._on_pet_double_clicked)
        app.aboutToQuit.connect(_cleanup)
        tray.show()
        clip_watcher.start()
        engine._clip_watcher = clip_watcher  # 保活，防止被垃圾回收
        connect_instance_reader(local_server, pet._on_pet_double_clicked)
        # 阅读器默认隐藏，双击桌面前端打开
        return app.exec_()
    except KeyboardInterrupt:
        return 0
    finally:
        threading.Thread(target=bridge.shutdown, daemon=True, name='pet-server-stop').start()
        server_thread.join(timeout=0.25)
        print(f"\n{APP_NAME} exited.")


if __name__ == '__main__':
    log_path = setup_logging()
    _install_exception_hooks(log_path)
    sys.exit(main())
