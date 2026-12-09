from math import isfinite

from PyQt5.QtCore import Qt, QUrl, pyqtSlot
from PyQt5.QtMultimedia import QMediaContent, QMediaPlayer
from PyQt5.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit,
    QPushButton, QVBoxLayout, QWidget,
)

from core.app_config import EDGE_VOICES, TT3301_EXTRA_VOICES, TTS_ENGINE_NAMES, edge_voice

_SAMPLE_TEXT = '你好，这是 Blinder 的试听。'
_EDGE_ENGINES = ('edge', 'tt3301')


class TtsSettingsDialog(QDialog):
    def __init__(self, parent, player):
        super().__init__(parent)
        self.setWindowTitle('TTS 引擎设置')
        self.setMinimumWidth(415)
        self._player = player
        self._request_id = ''
        self._form = QFormLayout(self)
        self._fields = {}

        settings = player.tts_settings()
        self._engine = QComboBox(self)
        for key, name in TTS_ENGINE_NAMES.items():
            self._engine.addItem(name, key)
        self._engine.setCurrentIndex(self._engine.findData(settings['tts_engine']))
        self._add_field('tts_engine', '引擎', self._engine, '选择朗读时使用的语音服务。', TTS_ENGINE_NAMES)

        self._voice = QComboBox(self)
        self._voice.addItem(settings['tt3301_voice'], settings['tt3301_voice'])
        self._add_field('tt3301_voice', '音色', self._voice, '可选音色取决于当前引擎。', _EDGE_ENGINES)

        for key, label, hint, engines in (
            ('tt3301_url', '服务器地址', '可自行部署 github.com/TT3301/Edge-TTS', ('tt3301',)),
            ('tt3301_speed', '语速', '输入 0.5 到 2.0，1 为原速。Edge 和在线 Edge-TTS 共用。', _EDGE_ENGINES),
            ('gpt_sovits_url', '地址', '例如 http://127.0.0.1:5000/tts', ('gpt_sovits',)),
            ('gpt_sovits_character', '角色', '填写服务里配置的角色名。', ('gpt_sovits',)),
            ('gpt_sovits_speed', '语速', '输入大于 0 的倍率，例如 1.1。', ('gpt_sovits',)),
            ('custom_url_template', '网址模板', '例如 http://127.0.0.1:9880/tts?text={text}', ('custom_url',)),
        ):
            self._add_field(key, label, QLineEdit(str(settings[key]), self), hint, engines)

        self._status = QLabel(self)
        self._status.setWordWrap(True)
        self._status.hide()
        self._form.addRow(self._status)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel, parent=self)
        buttons.button(QDialogButtonBox.Save).setText('保存')
        buttons.button(QDialogButtonBox.Cancel).setText('取消')
        self._preview = QPushButton('试听', self)
        buttons.addButton(self._preview, QDialogButtonBox.ActionRole)
        self._form.addRow(buttons)

        self._audio = QMediaPlayer(self)
        self._audio.mediaStatusChanged.connect(self._media_status_changed)
        self._audio.error.connect(self._playback_error)
        self._player.preview_ready.connect(self._play_preview, Qt.QueuedConnection)
        self._preview.clicked.connect(self._request_preview)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        self._engine.currentIndexChanged.connect(self._show_engine_fields)
        self._show_engine_fields()

    def _add_field(self, key, label_text, field, hint, engines):
        row = QWidget(self)
        layout = QVBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        description = QLabel(hint, row)
        description.setStyleSheet('color: #666;')
        description.setWordWrap(True)
        layout.addWidget(field)
        layout.addWidget(description)
        label = QLabel(label_text, self)
        label.setBuddy(field)
        self._form.addRow(label, row)
        self._fields[key] = (label, row, field, engines)

    def _show_engine_fields(self):
        engine = self._engine.currentData()
        if engine in _EDGE_ENGINES:
            voice = self._voice.currentData()
            self._voice.clear()
            for name, value in EDGE_VOICES:
                self._voice.addItem(name, value)
            if engine == 'edge':
                voice = edge_voice(voice)
            else:
                for value, name in TT3301_EXTRA_VOICES.items():
                    self._voice.addItem(name, value)
            if self._voice.findData(voice) < 0:
                self._voice.addItem(voice, voice)
            self._voice.setCurrentIndex(self._voice.findData(voice))
        for label, row, _, engines in self._fields.values():
            visible = engine in engines
            label.setVisible(visible)
            row.setVisible(visible)
        self._status.hide()
        self.adjustSize()

    def _values(self, *, preview=False):
        values = self._player.tts_settings()
        engine = self._engine.currentData()
        for key, (_, _, field, engines) in self._fields.items():
            if preview and engine not in engines:
                continue
            if isinstance(field, QComboBox):
                values[key] = field.currentData()
                continue
            value = field.text().strip()
            if key.endswith('_speed'):
                try:
                    value = float(value)
                except ValueError:
                    value = 0
                valid = isfinite(value) and value > 0
                if key == 'tt3301_speed':
                    valid = 0.5 <= value <= 2.0
                if not valid:
                    if engine not in engines:
                        self._engine.setCurrentIndex(self._engine.findData(engines[0]))
                    field.setFocus()
                    name = TTS_ENGINE_NAMES[self._engine.currentData()]
                    limit = '0.5 到 2.0' if key == 'tt3301_speed' else '大于 0 的数字'
                    raise ValueError(f'{name}的语速请输入{limit}。')
            values[key] = value
        return values

    def _show_status(self, text, *, error=False):
        self._status.setStyleSheet('color: #a12424;' if error else 'color: #555;')
        self._status.setText(text)
        self._status.show()
        self.adjustSize()

    def _request_preview(self):
        try:
            settings = self._values(preview=True)
        except ValueError as exc:
            self._show_status(str(exc), error=True)
            return
        self._audio.stop()
        self._preview.setEnabled(False)
        self._show_status('正在合成试听…')
        self._request_id = self._player.request_preview(_SAMPLE_TEXT, settings)

    @pyqtSlot(str, str, str)
    def _play_preview(self, request_id, path, error):
        if request_id != self._request_id:
            return
        self._request_id = ''
        self._preview.setEnabled(True)
        if error:
            self._show_status(error, error=True)
            return
        self._show_status('正在播放试听…')
        self._audio.setMedia(QMediaContent(QUrl.fromLocalFile(path)))
        self._audio.play()

    def _media_status_changed(self, status):
        if status == QMediaPlayer.EndOfMedia:
            self._show_status('试听结束。')

    def _playback_error(self, _error):
        self._show_status('无法播放试听音频。', error=True)

    def _save(self):
        try:
            self._player.apply_tts_settings(self._values())
        except ValueError as exc:
            self._show_status(str(exc), error=True)
        except OSError:
            self._show_status('无法写入 TTS 设置。', error=True)
        else:
            self.accept()

    def done(self, result):
        self._player.cancel_preview(self._request_id)
        self._request_id = ''
        self._audio.stop()
        self._audio.setMedia(QMediaContent())
        super().done(result)


def show_tts_settings(parent, player):
    dialog = TtsSettingsDialog(parent, player)
    dialog.exec_()
    dialog.deleteLater()
