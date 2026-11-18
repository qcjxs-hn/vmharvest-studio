@echo off
chcp 65001 >nul
title vmharvest-studio
cd /d "%~dp0"

rem Shuang ji zhe ge wen jian ji ke yun xing: bu xu yao da bao, ye bu hui you %TEMP% jie ya wen ti.
rem You xian yong py -3, qi ci python.

where py >nul 2>nul
if not errorlevel 1 goto use_py
where python >nul 2>nul
if not errorlevel 1 goto use_python
goto no_python

:use_py
py -3 -X utf8 run.py %*
goto done

:use_python
python -X utf8 run.py %*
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
