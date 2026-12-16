@echo off
setlocal
chcp 65001 >nul 2>&1
cd /d "%~dp0"
title B站小工具箱
set "PY="
if exist "%USERPROFILE%\.workbuddy-ai\binaries\python\versions\3.13.12\python.exe" (
    set "PY=%USERPROFILE%\.workbuddy-ai\binaries\python\versions\3.13.12\python.exe"
)
if not defined PY (
    for /f "delims=" %%p in ('where python 2^>nul ^| findstr /i /v "WindowsApps"') do (
        if not defined PY set "PY=%%p"
    )
)
if not defined PY (
    echo   找不到 Python，请先安装 Python 3.9 或更高版本并添加到 PATH。
    pause
    exit /b 1
)
"%PY%" -c "import requests, uiautomation, brotli" >nul 2>&1
if errorlevel 1 (
    echo   首次运行，正在安装依赖…
    "%PY%" -m pip install --quiet requests uiautomation brotli
    "%PY%" -c "import requests, uiautomation, brotli" >nul 2>&1
    if errorlevel 1 (
        echo   依赖安装失败，请检查网络连接。
        pause
        exit /b 1
    )
)
if /i "%~1"=="--no-browser" (
    "%PY%" "danmaku_assistant.py" --no-browser
    if errorlevel 1 exit /b 1
    exit /b 0
)
rem A dedicated console can follow the Edge window without resizing shared tabs.
if defined WT_SESSION if exist "%SystemRoot%\System32\conhost.exe" (
    start "" "%SystemRoot%\System32\conhost.exe" "%PY%" "%~dp0danmaku_assistant.py" --managed-console
    if not errorlevel 1 exit /b 0
)
"%PY%" "danmaku_assistant.py" --managed-console
exit /b %errorlevel%
