@echo off
setlocal
cd /d "%~dp0"
set "PYTHONPATH=%~dp0_tmp_glass_deps;%PYTHONPATH%"
python -c "from winrt.windows.ui.composition.interop import create_desktop_window_target; from winrt.windows.system.interop import create_dispatcher_queue_controller; import winrt.windows.foundation.numerics" 2>nul
if errorlevel 1 (
    python -m pip install --upgrade --target "%~dp0_tmp_glass_deps" "winrt-Windows.UI.Composition.Interop>=4,<5" "winrt-Windows.System.Interop>=4,<5" winrt-Windows.Foundation.Numerics
    if errorlevel 1 (
        pause
        exit /b 1
    )
)
python claude-pet\preview_bubble_glass.py
if errorlevel 1 pause
