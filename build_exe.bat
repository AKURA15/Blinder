@echo off
cd /d "%~dp0"
python -c "from PIL import Image; im=Image.open('claude-pet/assets/icon.png'); im.save('claude-pet/assets/icon.ico', sizes=[(16,16),(32,32),(48,48),(64,64),(128,128),(256,256)])"
pyinstaller Blinder.spec --noconfirm
echo.
echo Build finished. Output: dist\Blinder\
pause

