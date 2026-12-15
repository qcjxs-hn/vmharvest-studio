@echo off
title VMHarvest Studio - Statistics 19012
cd /d "%~dp0" || exit /b 1
echo VMHarvest Studio statistics - http://100.90.214.99:19012/health
echo Leave this window open. Press Ctrl+C to stop the receiver.
python -I -B studio\stats_receiver.py --host 100.90.214.99
if errorlevel 1 (
    echo Check if the receiver is already running, or see "%LOCALAPPDATA%\vmharvest\stats-receiver.log".
    pause
)
