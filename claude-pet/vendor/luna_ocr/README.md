# LunaTranslator 屏幕框选与离线 OCR

本目录的 Windows x64 组件与 PP-OCRv5_mobile 模型来自 LunaTranslator 12.1.4.4 的 Windows x64 安装包。三个 DLL 和模型文件按原样保存。MeguriTTS 在 `core/luna_ocr.py` 中适配了 LunaTranslator 的 `gui/rangeselect.py`、`CVUtils.py` 和 `ocrengines/baseocrclass.py`。

随包提供的许可文本见 `LICENSES/`。LunaTranslator 的框选和 OCR 组件采用 GNU GPL v3。原生实现及其构建脚本可在上游源码中查看。[LunaTranslator 源码](https://github.com/HIllya51/LunaTranslator)
