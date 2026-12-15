@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
title vmharvest-studio
cd /d "%~dp0"

rem Console entry for current source. Keep ASCII and Windows CRLF line endings.
rem Prefer the Python on PATH, matching the windowless launcher.

where python >nul 2>nul
if not errorlevel 1 goto use_python
where py >nul 2>nul
if not errorlevel 1 goto use_py
goto no_python

:use_py
py -3 -X utf8 "%~dp0run.py" %*
goto done

:use_python
python -X utf8 "%~dp0run.py" %*
goto done

:no_python
echo.
echo   [X] No Python found (need 3.10+).
echo       Install Python 3.10+, or run the packaged build:
echo       dist\vmharvest-studio\vmharvest-studio.exe
echo.
pause
goto :eof

:done
if not errorlevel 1 goto :eof
echo.
echo   [!] Run failed. See studio-error.log for details.
pause
