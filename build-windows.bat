@echo off
rem Run on Windows, in the same folder as round_timer.py
cd /d "%~dp0"
py -m venv .build || goto fail
.build\Scripts\python -m pip install PySide6 pyinstaller pillow || goto fail
.build\Scripts\pyinstaller --noconfirm --windowed --name "Round Timer" --icon icon.png --add-data "icon.png:." --add-data "LICENSE.txt:." --add-data "LGPL-3.0.txt:." --add-data "GPL-3.0.txt:." round_timer.py || goto fail
copy /y LICENSE.txt "dist\Round Timer" >nul || goto fail
copy /y LGPL-3.0.txt "dist\Round Timer" >nul || goto fail
copy /y GPL-3.0.txt "dist\Round Timer" >nul || goto fail
powershell -NoProfile -Command "Compress-Archive -Force -Path 'dist\Round Timer' -DestinationPath 'RoundTimer-windows.zip'" || goto fail
echo Done: RoundTimer-windows.zip
pause
exit /b 0
:fail
echo Build failed - see the messages above.
pause
exit /b 1
