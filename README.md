# Blinder

**Blinder** is the product name.

**Blinder** is a Windows reading assistant built for people who find screens hard to read — dry eyes, reading fatigue, dyslexia, or simply needing to hear rather than read. Its defining feature is **effortless sentence-level replay**: every sentence you have ever heard is one click away, in both the desktop bubble and the full reader. No scrubbing a progress bar. No losing your place.

Most TTS readers treat audio as a one-way stream. Blinder treats it as a navigable text — sentence by sentence, source by source, with per-sentence highlighting that always tells you exactly where you are.

---

## ✨ Features

**Sentence-level replay — the thing other TTS readers don't do**

When you miss a sentence, you don't scrub a progress bar hoping to land in the right place. The bubble and the reader both show every sentence as a separate, clickable line. Click one to replay from exactly that point. Hover over the bubble to scroll through recent history and pick up anything you missed. Switch between clipboard, OCR capture, and Agent replies — each source keeps its own position and you can jump back into any of them from the history panel.

The reader highlights the current sentence in real time. When a sentence finishes, the highlight moves. You always know where you are.

---

- **Glass bubble** — a translucent floating bubble on your desktop. Shows the current sentence while reading; hover to expand history and click any past sentence to replay. Moves out of the way when you don't need it.
- **Synchronized reader** — full-text view with real-time per-sentence highlight, page flip, searchable history, and dual-page layout. Designed for extended reading with minimal eye strain.
- **Clipboard import** — copy anything and it starts reading within seconds.
- **Screen OCR (F3)** — drag a region on screen, Blinder recognizes the text and reads it aloud. Translates to Chinese by default; supports Google, Volcano (no key needed), DeepL, and Azure.
- **Agent read-aloud** — stream Claude Code or Codex replies word-by-word as they arrive. Enable once in Settings and forget it.
- **E-book library** — TXT, Markdown, and EPUB. Bookmarks, table of contents, resume from last position, cover art, folder scan.
- **Four TTS engines** — Edge (free, default), GPT-SoVITS (local), online Edge-TTS server (self-host), or any custom URL template.
- **System tray** — no terminal window, starts at login (optional), single-instance protection.

---

## 📥 Download

Go to [Releases](../../releases) and download the latest `Blinder-v1.0.0.zip`. Unzip anywhere and double-click `Blinder.exe`.

> **Windows may show a blue "Windows protected your PC" warning.** This happens because the exe is not code-signed. Click **More info → Run anyway**. The source code is fully open for inspection.

---

## 🚀 Quick Start

1. Unzip to any folder (e.g. `C:\Tools\Blinder\`).
2. Double-click `Blinder.exe`. A glass bubble appears on your desktop and a tray icon appears in the taskbar corner.
3. Copy any text — the bubble reads it aloud using the built-in Edge voice.
4. Double-click the bubble to open the full reader.
5. Right-click the tray icon to toggle autostart, show/hide the bubble, or quit.

---

## ⚙️ TTS Settings

Click the gear icon on the bubble, then **TTS Engine Settings**.

| Engine | What you need |
|---|---|
| **Edge (default)** | Nothing. Uses Microsoft's free online voices. |
| **GPT-SoVITS** | A running GPT-SoVITS service. Fill in the address (e.g. `http://127.0.0.1:5000/tts`) and character name. |
| **Online Edge-TTS server** | A self-hosted [TT3301/Edge-TTS](https://github.com/TT3301/Edge-TTS) instance. Fill in your server address. |
| **Custom URL template** | Any TTS HTTP endpoint. Put `{text}` where the sentence goes, e.g. `http://127.0.0.1:9880/tts?text={text}`. Blinder detects WAV or MP3 from the response header automatically. |

A **Preview** button lets you hear the result before saving.

---

## 🤖 Agent Read-Aloud (Claude Code / Codex / Pi)

1. Open Settings (gear icon) and enable **Cross-project Agent Read-Aloud**.
2. Restart Claude Code. Replies stream into the bubble word-by-word as they arrive.
3. For Codex: type `/hooks` in the chat input and trust the Blinder Stop hook (the command starts with `powershell.exe -NoProfile -NonInteractive -EncodedCommand`).
4. To stop: uncheck the toggle in Settings **before** deleting the app folder. This removes the hooks from your Claude Code and Codex settings.

---

## 🔭 Screen OCR

Press **F3**, drag a rectangle over any text on screen, and release. Blinder recognizes the text using a built-in offline model (Chinese, English, Japanese) and reads it aloud translated into Chinese by default.

Change the source language, target language, and translation engine in **Settings → OCR & Translation Settings**.

> If F3 is already bound to LunaTranslator, disable that shortcut in LunaTranslator first.

---

## 📚 E-book Library

Hold **Space for two seconds** while the reader is focused to enter e-book mode. Add folders in the **Folder** tab; Blinder scans for TXT, Markdown, and EPUB files automatically. Progress and bookmarks are saved locally.

---

## 🛠 Build from Source

**Requirements:** Python 3.11+, Windows 10/11 64-bit.

```bat
git clone https://github.com/YOUR_USERNAME/blinder
cd blinder
python -m pip install -r claude-pet/requirements.txt
python claude-pet/main.py
```

To build a standalone exe:

```bat
python -m pip install pyinstaller pillow
build_exe.bat
```

Output is in `dist\Blinder\`.

---

## 📄 License

**GPL-3.0** — see [LICENSE](LICENSE).

This project bundles [LunaTranslator](https://github.com/HIllya51/LunaTranslator)'s offline OCR component (RapidOCR / PaddleOCR / ONNX Runtime), which is licensed under GPL-3.0. The GPL-3.0 license therefore applies to the whole project.

The bundled offline OCR model supports Chinese, English, and Japanese recognition.

---

## 🙏 Credits

- [rany2/edge-tts](https://github.com/rany2/edge-tts) — Python library for Microsoft Edge's online TTS
- [TT3301/Edge-TTS](https://github.com/TT3301/Edge-TTS) — self-hostable Edge TTS API server
- [HIllya51/LunaTranslator](https://github.com/HIllya51/LunaTranslator) — OCR and translation framework
- [RapidAI/RapidOCR](https://github.com/RapidAI/RapidOCR) — ONNX-based OCR engine
- [PyQt5](https://riverbankcomputing.com/software/pyqt/) — Qt bindings for Python

---

*Built with severe dry eyes, for severe dry eyes.*

---

# Blinder 中文说明

**Blinder** 是正式名称。

**Blinder** 是一款为**不方便阅读的人**设计的 Windows 朗读辅助工具——干眼症、阅读疲劳、阅读障碍，或者单纯更习惯听而不是看。它的核心功能是**逐句回播，零阻力**：气泡和阅读器里的每一句话都可以单独点击重播，不用拖进度条猜位置，不会丢失当前进度。

市面上大多数 TTS 阅读器把音频当成单向播放流，Blinder 把它当成可以随时跳转的文本——按句导航，按来源切换，实时高亮永远告诉你现在读到哪里。

---

## ✨ 功能

**逐句回播——其他 TTS 阅读器没有的东西**

听漏了一句，不用拖进度条。气泡和阅读器都把每一句话显示成独立的可点击行，点哪句就从哪句重播。悬停在气泡上可以滚动查看近期历史，随时补听漏掉的内容。剪贴板、OCR 截图、Agent 回复各自保留自己的播放位置，可以在历史面板里随时跳回任意一条。

阅读器实时高亮当前句，读完一句高亮移到下一句，永远知道自己在哪里。

---

- **玻璃气泡** — 透明悬浮气泡，显示当前朗读句，悬停展开历史，单击任意一句可从那句重播，不用时自动收起，不遮挡视线。
- **同步阅读器** — 全文视图，实时逐句高亮、翻页、可搜索的历史记录、双页布局，为长时间阅读减轻眼部负担而设计。
- **剪贴板导入** — 复制任何文字，几秒内自动开始朗读。
- **屏幕 OCR（F3）** — 在屏幕上框选区域，识别文字并朗读。默认翻译成中文，支持谷歌、火山（无需密钥）、DeepL 和 Azure。
- **Agent 朗读** — Claude Code 或 Codex 的回复边生成边朗读，逐字流入气泡。在设置里开启一次即可。
- **电子书书库** — 支持 TXT、Markdown、EPUB。自动扫描文件夹，书签、目录、续读位置本地保存。
- **四种 TTS 引擎** — Edge 免费语音（默认）、GPT-SoVITS 本地服务、在线 Edge-TTS 自建服务、或任意自定义网址模板。
- **系统托盘** — 没有终端窗口，可设置开机自启，防止重复打开。

---

## 📥 下载

前往 [Releases](../../releases) 下载最新的 `Blinder-v1.0.0.zip`，解压后双击 `Blinder.exe` 即可。

> **Windows 可能弹出蓝色「已保护你的电脑」提示。** 这是因为 exe 没有购买代码签名证书，小软件都会遇到。点击**更多信息 → 仍要运行**即可。源代码完全公开，可自行检查。

---

## 🚀 快速上手

1. 把 zip 解压到任意文件夹（比如 `C:\Tools\Blinder\`）。
2. 双击 `Blinder.exe`，桌面出现玻璃气泡，任务栏右下角出现托盘图标。
3. 复制任意文字，气泡会用内置 Edge 语音朗读。
4. 双击气泡打开完整阅读器。
5. 右键托盘图标可以切换开机自启、显示或隐藏气泡、退出程序。

---

## ⚙️ TTS 设置

点击气泡上的齿轮图标，选择 **TTS 引擎设置**。

| 引擎 | 需要什么 |
|---|---|
| **Edge 免费语音（默认）** | 什么都不用，联网即可，使用微软在线语音。 |
| **GPT-SoVITS** | 本地跑一个 GPT-SoVITS 服务，填入地址（如 `http://127.0.0.1:5000/tts`）和角色名。 |
| **在线 Edge-TTS 服务** | 自建一个 [TT3301/Edge-TTS](https://github.com/TT3301/Edge-TTS) 实例，填入服务器地址。 |
| **自定义网址模板** | 任意 TTS HTTP 接口，用 `{text}` 作为句子占位符，如 `http://127.0.0.1:9880/tts?text={text}`，自动识别 WAV 或 MP3。 |

每种引擎都有**试听**按钮，填完可以先听再保存。

---

## 🤖 Agent 朗读（Claude Code / Codex / Pi）

1. 打开设置，启用**跨项目 Agent 朗读**。
2. 重新打开 Claude Code，回复会逐字流入气泡。
3. Codex 用户：在聊天框里输入 `/hooks`，信任 Blinder 的 Stop 钩子（命令以 `powershell.exe -NoProfile -NonInteractive -EncodedCommand` 开头）。
4. 停用前：先在设置里**关闭**该开关，再删除程序文件夹，这样会自动清除写入 Claude Code 和 Codex 配置文件里的钩子。

---

## 🔭 屏幕 OCR

按 **F3**，在屏幕上拖出一个矩形框，松开鼠标，程序用内置离线模型（支持中英日）识别文字后朗读，默认翻译成中文。

在**设置 → OCR 与翻译设置**里可以更改源语言、目标语言和翻译引擎。

> 如果 F3 已被 LunaTranslator 占用，先在 LunaTranslator 里关掉这个快捷键。

---

## 📚 电子书模式

在阅读器前台时，**长按空格两秒**进入电子书模式，显示书库页。在「文件夹」标签添加书籍目录，程序自动扫描 TXT、Markdown 和 EPUB。阅读进度和书签保存在本地。

---

## 🛠 从源码运行

**环境要求：** Python 3.11+，Windows 10/11 64 位。

```bat
git clone https://github.com/YOUR_USERNAME/blinder
cd blinder
python -m pip install -r claude-pet/requirements.txt
python claude-pet/main.py
```

打包成 exe：

```bat
python -m pip install pyinstaller pillow
build_exe.bat
```

输出在 `dist\Blinder\`。

---

## 📄 许可证

**GPL-3.0**，详见 [LICENSE](LICENSE)。

本项目内置了 [LunaTranslator](https://github.com/HIllya51/LunaTranslator) 的离线 OCR 组件（RapidOCR / PaddleOCR / ONNX Runtime），该组件使用 GPL-3.0 协议，因此本项目整体也采用 GPL-3.0 协议。

---

## 🙏 致谢

- [rany2/edge-tts](https://github.com/rany2/edge-tts) — 微软 Edge 在线 TTS 的 Python 库
- [TT3301/Edge-TTS](https://github.com/TT3301/Edge-TTS) — 可自建的 Edge TTS API 服务
- [HIllya51/LunaTranslator](https://github.com/HIllya51/LunaTranslator) — OCR 与翻译框架
- [RapidAI/RapidOCR](https://github.com/RapidAI/RapidOCR) — 基于 ONNX 的 OCR 引擎
- [PyQt5](https://riverbankcomputing.com/software/pyqt/) — Python 的 Qt 绑定

---

*用严重干眼症做的，给严重干眼症的人。*
