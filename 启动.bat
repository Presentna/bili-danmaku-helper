@echo off
cd /d "%~dp0"
title B站直播弹幕助手

set "PY="

rem 1) 优先用本机 WorkBuddy 自带的 Python（如果存在）
if exist "%USERPROFILE%\.workbuddy-ai\binaries\python\versions\3.13.12\python.exe" (
    set "PY=%USERPROFILE%\.workbuddy-ai\binaries\python\versions\3.13.12\python.exe"
)

rem 2) 否则用系统 PATH 里的 Python（跳过微软商店的占位程序）
if not defined PY (
    for /f "delims=" %%p in ('where python 2^>nul') do (
        if not defined PY (
            echo %%p | findstr /i "WindowsApps" >nul || set "PY=%%p"
        )
    )
)

if not defined PY (
    echo.
    echo   [错误] 没有找到 Python，无法启动。
    echo.
    echo   请先安装 Python 3.9 或更高版本：
    echo     https://www.python.org/downloads/
    echo   安装时务必勾选 "Add python.exe to PATH"。
    echo.
    pause
    exit /b 1
)

echo   正在检查运行环境...

"%PY%" -c "import requests, uiautomation, brotli" >nul 2>&1
if errorlevel 1 (
    echo   首次运行，正在安装依赖（需要联网），请稍候...
    "%PY%" -m pip install --quiet --upgrade pip >nul 2>&1
    "%PY%" -m pip install --quiet requests uiautomation brotli
    "%PY%" -c "import requests, uiautomation, brotli" >nul 2>&1
    if errorlevel 1 (
        echo.
        echo   [错误] 依赖安装失败，请手动执行下面这行命令：
        echo     "%PY%" -m pip install requests uiautomation brotli
        echo.
        pause
        exit /b 1
    )
)

echo   环境就绪，正在启动...
echo   这个黑色窗口不要关闭，关掉软件就退出了。
echo.

"%PY%" "danmaku_assistant.py"

echo.
echo   助手已退出，按任意键关闭窗口。
pause
