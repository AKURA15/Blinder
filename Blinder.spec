# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
import os

from PyInstaller.utils.hooks import collect_data_files


project_root = Path(SPECPATH)
claude_pet = project_root / 'claude-pet'

datas = [
    (str(claude_pet / 'ui' / 'web_assets'), 'ui/web_assets'),
    (str(claude_pet / 'vendor' / 'luna_ocr'), 'vendor/luna_ocr'),
    (str(claude_pet / 'assets' / 'icon.png'), 'assets'),
    (str(claude_pet / 'assets' / 'icon.ico'), 'assets'),
    (str(claude_pet / 'core' / 'pi_agent_hook.js'), 'core'),
]
datas += collect_data_files('edge_tts')

a = Analysis(
    [str(claude_pet / 'main.py')],
    pathex=[str(claude_pet)],
    binaries=[],
    datas=datas,
    hiddenimports=[
        'PyQt5.QtWebEngineWidgets',
        'PyQt5.QtWebChannel',
        'PyQt5.QtMultimedia',
        'PyQt5.QtSvg',
        'PyQt5.QtNetwork',
        'winrt.runtime',
        'winrt.windows.system',
        'winrt.windows.system.interop',
        'winrt.windows.ui.composition',
        'winrt.windows.ui.composition.interop',
        'edge_tts',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
# 打包版启动时 PyInstaller 会先加载 Qt，Qt 自带的 MSVCP140 是 14.26 旧版，
# OCR 组件需要新版，否则初始化失败（WinError 1114）。新版运行库向下兼容，
# 所以把 Qt 目录里的这几个文件换成构建机系统里的新版。
_system32 = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32'
_vc_runtime = {'msvcp140.dll', 'msvcp140_1.dll', 'msvcp140_2.dll', 'concrt140.dll',
               'vcruntime140.dll', 'vcruntime140_1.dll'}
a.binaries = [
    (dest, str(_system32 / Path(dest).name.lower()), kind)
    if Path(dest).name.lower() in _vc_runtime and (_system32 / Path(dest).name.lower()).is_file()
    else (dest, src, kind)
    for dest, src, kind in a.binaries
]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Blinder',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    icon=str(claude_pet / 'assets' / 'icon.ico'),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='Blinder',
)
