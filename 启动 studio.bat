@echo off
setlocal DisableDelayedExpansion
REM Keep this launcher ASCII with Windows CRLF line endings.
REM Start current source without a console; preserve arguments unchanged.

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
    echo Python could not be found. Install Python and add it to PATH.
    pause
    exit /b 1
)

start "" "%PYW%" -X utf8 "%~dp0run.py" %* 1>>"%~dp0studio-startup.log" 2>&1
exit /b 0
