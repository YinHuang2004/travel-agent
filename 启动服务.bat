@echo off
chcp 65001 >nul
title 智游智库 · 旅游知识库 RAG 问答系统
cd /d "%~dp0"

echo ================================================
echo   智游智库 TravelAgent - 一键启动
echo   旅游知识库 RAG 智能问答系统
echo ================================================
echo.

REM 检查虚拟环境
if not exist ".venv\Scripts\python.exe" (
    echo [错误] 未找到虚拟环境，请先执行: uv sync
    pause
    exit /b 1
)

REM 检查知识库是否已建好
if not exist "data\milvus_travel.db" (
    echo [提示] 知识库尚未导入，正在自动导入（约 5~6 分钟，请耐心等待）...
    echo.
    ".venv\Scripts\python.exe" scripts\run_import.py
    if errorlevel 1 (
        echo.
        echo [错误] 导入失败，请查看上方日志
        pause
        exit /b 1
    )
    echo.
    echo [完成] 知识库导入成功！
)

echo [启动] 正在启动 Web 服务 http://127.0.0.1:8200 ...
echo [提示] 浏览器会自动打开聊天界面，关闭本窗口即停止服务
echo.
start "" http://127.0.0.1:8200
".venv\Scripts\python.exe" -m uvicorn app.web.main:app --host 127.0.0.1 --port 8200

pause
