@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul
REM 救急工具：studio 界面卡住/点不动/关不掉时，双击这个文件。
REM
REM 原理：卡住的常见原因是主窗口被留在 disabled 状态（模态对话框的
REM 副作用），或者被不可见的置顶窗口挡住。这个脚本会：
REM   1. 找到 studio 的窗口
REM   2. 重新启用它（EnableWindow）
REM   3. 解除置顶、把它提到最前
REM 不需要重启 studio，正在编辑的内容不会丢。

cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo 找不到 python，请确认已安装并加入 PATH。
    pause
    exit /b 1
)

python -X utf8 "%~dp0tools\rescue.py"
if errorlevel 1 pause
