"""Blinder 的 Windows 托盘菜单和登录时启动设置。"""

import logging
from pathlib import Path
import sys
import winreg

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt5.QtWidgets import QMenu, QMessageBox, QSystemTrayIcon

from version import APP_NAME, VERSION


_RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
_RUN_VALUE = APP_NAME
_LEGACY_RUN_VALUE = 'MeguriTTS'
_APP_DIR = Path(__file__).resolve().parents[1]


def autostart_command():
    executable = Path(sys.executable).absolute()
    if getattr(sys, 'frozen', False):
        return f'"{executable}"'
    pythonw = executable.with_name('pythonw.exe')
    return f'"{pythonw}" "{_APP_DIR / "main.py"}"'


def autostart_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            winreg.QueryValueEx(key, _RUN_VALUE)
    except FileNotFoundError:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
                winreg.QueryValueEx(key, _LEGACY_RUN_VALUE)
        except FileNotFoundError:
            return False
    return True


def set_autostart(enabled):
    if enabled:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, _RUN_VALUE, 0, winreg.REG_SZ, autostart_command())
            try:
                winreg.DeleteValue(key, _LEGACY_RUN_VALUE)
            except FileNotFoundError:
                pass
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                for value_name in (_RUN_VALUE, _LEGACY_RUN_VALUE):
                    try:
                        winreg.DeleteValue(key, value_name)
                    except FileNotFoundError:
                        pass
        except FileNotFoundError:
            pass


def load_icon(path=_APP_DIR / 'assets' / 'icon.png'):
    if path.is_file():
        pixmap = QPixmap(str(path))
        if not pixmap.isNull():
            return QIcon(pixmap)

    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor('#5267a6'))
    painter.drawEllipse(3, 3, 58, 58)
    painter.setBrush(QColor('#ffffff'))
    painter.drawRoundedRect(19, 25, 5, 14, 2, 2)
    painter.drawRoundedRect(29, 17, 6, 30, 3, 3)
    painter.drawRoundedRect(40, 22, 5, 20, 2, 2)
    painter.end()
    return QIcon(pixmap)


class AppTray(QSystemTrayIcon):
    def __init__(self, app, pet, open_reader):
        super().__init__(app.windowIcon(), app)
        self.setToolTip(f'{APP_NAME} v{VERSION}')
        self._menu = QMenu()
        self._menu.addAction('打开阅读器', open_reader)
        self._bubble = self._menu.addAction('显示气泡')
        self._bubble.setCheckable(True)
        self._bubble.setChecked(pet.isVisible())
        self._bubble.toggled.connect(pet.setVisible)
        self._autostart = self._menu.addAction('开机自启')
        self._autostart.setCheckable(True)
        self._menu.aboutToShow.connect(self._refresh_autostart)
        self._refresh_autostart()
        self._autostart.triggered.connect(self._toggle_autostart)
        self._menu.addSeparator()
        self._menu.addAction('退出', app.quit)
        self.setContextMenu(self._menu)
        self.activated.connect(self._activate)
        self._open_reader = open_reader

    def _activate(self, reason):
        if reason == QSystemTrayIcon.Trigger:
            self._open_reader()

    def _refresh_autostart(self):
        try:
            self._autostart.setChecked(autostart_enabled())
        except OSError:
            logging.exception('读取开机自启设置失败')
            self._autostart.setEnabled(False)
        else:
            self._autostart.setEnabled(True)

    def _toggle_autostart(self, enabled):
        try:
            set_autostart(enabled)
        except OSError:
            logging.exception('保存开机自启设置失败')
            self._refresh_autostart()
            QMessageBox.warning(None, APP_NAME, '无法保存开机自启设置，详细原因已写入日志。')
