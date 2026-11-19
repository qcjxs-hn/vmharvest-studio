@echo off
setlocal enabledelayedexpansion
REM 双击这个文件启动 vmharvest-studio：不弹黑色控制台窗口。
REM
REM 为什么需要它：直接 `python run.py` 会带一个控制台窗口，那个黑框会
REM 抢焦点盖住 studio，很容易被误认为"软件卡死了"。这里用 pythonw.exe
REM 启动（无控制台），本窗口立刻关闭。
REM
REM 想看日志/报错时改用 run.py 从终端启动，那边照常有输出。

cd /d "%~dp0"

set "PYW="
for /f "delims=" %%P in ('where python 2^>nul') do (
    if not defined PYW (
        if exist "%%~dpPpythonw.exe" set "PYW=%%~dpPpythonw.exe"
    )
)
if not defined PYW (
    for /f "delims=" %%P in ('where pythonw 2^>nul') do (
        if not defined PYW set "PYW=%%P"
    )
)
if not defined PYW (
    if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" (
        set "PYW=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
    )
)

if not defined PYW (
    echo 找不到 pythonw.exe，请确认已安装 Python 并加入 PATH。
    pause
    exit /b 1
)

start "" "%PYW%" "%~dp0run.py" %*
exit /b 0
