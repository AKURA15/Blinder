"""把 F3 屏幕框选结果交给现有朗读队列。"""

from threading import Thread

from PyQt5.QtCore import QObject, Qt, pyqtSignal, pyqtSlot
from PyQt5.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QMessageBox,
)

from core.app_config import get_ocr_settings, set_ocr_settings
from core.luna_ocr import LocalOCR, select_region
from core.ocr_translation import (
    ENGINES, LANGUAGES, OCR_SOURCE_LANGUAGES, translate, validate_settings,
)


def show_ocr_settings(parent):
    settings = get_ocr_settings()
    dialog = QDialog(parent)
    dialog.setWindowTitle('OCR 与翻译设置')
    form = QFormLayout(dialog)
    tip = QLabel('按 F3 框选屏幕区域。截图在本机识别，文字发给所选翻译服务。')
    tip.setWordWrap(True)
    form.addRow(tip)

    selectors = {}
    for key, label, choices in (
        ('engine', '翻译引擎', ENGINES),
        ('source', '原文语言', OCR_SOURCE_LANGUAGES),
        ('target', '译文语言', LANGUAGES),
    ):
        combo = QComboBox(dialog)
        for code, name in choices.items():
            combo.addItem(name, code)
        index = combo.findData(settings[key])
        combo.setCurrentIndex(max(0, index))
        form.addRow(label, combo)
        selectors[key] = combo

    fields = {}
    for key, label in (
        ('deepl_key', 'DeepL API 密钥'),
        ('azure_key', 'Azure API 密钥'),
        ('azure_region', 'Azure 资源区域'),
    ):
        field = QLineEdit(settings[key], dialog)
        if key.endswith('_key'):
            field.setEchoMode(QLineEdit.Password)
        else:
            field.setPlaceholderText('例如 eastasia，全球资源可留空')
        form.addRow(label, field)
        fields[key] = field

    def show_service_fields():
        engine = selectors['engine'].currentData()
        for key, field in fields.items():
            visible = key.startswith(engine + '_')
            field.setVisible(visible)
            form.labelForField(field).setVisible(visible)

    def save():
        settings.update({key: combo.currentData() for key, combo in selectors.items()})
        settings.update({key: field.text().strip() for key, field in fields.items()})
        try:
            validate_settings(settings)
            set_ocr_settings(settings)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(dialog, '无法保存 OCR 设置', str(exc))
            return
        dialog.accept()

    selectors['engine'].currentIndexChanged.connect(show_service_fields)
    show_service_fields()
    buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel, parent=dialog)
    buttons.button(QDialogButtonBox.Save).setText('保存')
    buttons.button(QDialogButtonBox.Cancel).setText('取消')
    buttons.accepted.connect(save)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)
    dialog.setMinimumWidth(340)
    dialog.exec_()


class OcrCapture(QObject):
    _finished = pyqtSignal(str, str)

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self._engine = engine
        self._busy = False
        self._finished.connect(self._finish, Qt.QueuedConnection)

    @pyqtSlot()
    def start(self):
        if self._busy:
            return
        self._busy = True
        try:
            settings = get_ocr_settings()
            image = select_region()
        except (OSError, AttributeError, ValueError) as exc:
            print(f'[OCR] 无法开始框选：{exc}')
            self._busy = False
            return
        if image is None:
            self._busy = False
            return
        Thread(target=self._process, args=(image, settings), name='screen-ocr', daemon=True).start()

    def _process(self, image, settings):
        try:
            ocr = LocalOCR()
            try:
                text = ocr.read(image, settings['source'])
            finally:
                ocr.close()
        except Exception as exc:
            print(f'[OCR] 识别失败：{exc}')
            self._finished.emit('', '')
            return

        try:
            translated = translate(text, settings)
        except Exception:
            print('[OCR] 翻译失败，朗读原文。')
            translated = ''
        self._finished.emit(translated, text)

    @pyqtSlot(str, str)
    def _finish(self, translated, original):
        try:
            if translated and self._engine.add_record('ocr', translated) is not None:
                return
            if original and translated != original:
                self._engine.add_record('ocr', original)
        finally:
            self._busy = False
