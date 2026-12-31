@echo off
setlocal
cd /d "%~dp0"
echo ==============================================
echo   PicLock - build PicLock.exe
echo   (one time only, needs internet, ~2-4 min)
echo ==============================================
echo.

where uv >nul 2>nul
if not errorlevel 1 goto build

echo Downloading the "uv" build helper - no system-wide Python install...
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
where uv >nul 2>nul
if errorlevel 1 goto nouv

:build
echo.
echo Building... a temporary Python is downloaded into uv's cache.
:: the splash picture has the version number drawn into it, so redraw it every time
uv run --no-project --python 3.12 --with pillow --with numpy python make_splash.py
if errorlevel 1 goto failed
:: "av" is our own small build in vendor\ (LGPL ffmpeg). Never plain "av": that brings x264 back.
uv run --no-project --python 3.12 --with pyinstaller --with pillow --with python-vlc --with python-rtmidi --with tkinterdnd2 --with comtypes ^
  --with winrt-runtime==4.2.1 --with winrt-Windows.Foundation==4!10.0.28000.3231 --with winrt-Windows.Foundation.Collections==4!10.0.28000.3231 --with winrt-Windows.Globalization==4!10.0.28000.3231 --with winrt-Windows.Graphics.Imaging==4!10.0.28000.3231 --with winrt-Windows.Media.Ocr==4!10.0.28000.3231 --with winrt-Windows.Storage.Streams==4!10.0.28000.3231 ^
  --with "vendor\av-19.1.0+piclock1-cp312-abi3-win_amd64.whl" ^
  pyinstaller --noconfirm --clean PicLock.spec
if errorlevel 1 goto failed

copy /y "dist\PicLock.exe" "PicLock.exe" >nul
rmdir /s /q build >nul 2>nul
echo.
echo ==============================================
echo   DONE:  %~dp0PicLock.exe
echo   You can copy that .exe anywhere and run it.
echo ==============================================
pause
exit /b 0

:nouv
echo.
echo Could not install uv. Check your internet connection and try again.
pause
exit /b 1

:failed
echo.
echo BUILD FAILED - scroll up for the error and send it to Claude.
pause
exit /b 1
