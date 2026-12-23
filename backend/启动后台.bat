@echo off
chcp 936 >nul
setlocal EnableExtensions
title 景区智搜后台启动器
cd /d "%~dp0"

set "HOST=127.0.0.1"
set "PORT=8765"
set "RELOAD="
set "RESEED="
set "SHOWHELP="

if not "%~1"=="" for %%a in (%*) do (
    if /i "%%a"=="--reload" set "RELOAD=--reload"
    if /i "%%a"=="--reseed" set "RESEED=1"
    if /i "%%a"=="--help" set "SHOWHELP=1"
    if /i "%%a"=="-h" set "SHOWHELP=1"
)

if defined SHOWHELP (
    echo 用法: 启动后台.bat [--reload] [--reseed]
    echo.
    echo   （无参数）   检查 Python / 依赖 / 大模型密钥 / 数据库，启动后台并打开页面
    echo   --reload   热重载模式（修改 .py 自动重启）
    echo   --reseed   删除旧库并重新导入示范景区资料包
    echo.
    echo 环境变量 XJ_NO_BROWSER=1 可阻止自动打开页面。
    echo.
    pause
    exit /b 0
)

echo ============================================================
echo   景区智搜 · 数据库大作业后台
echo   目录: %CD%
echo ============================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] 未找到 python，请安装 Python 3.10+ 并加入 PATH。
    pause
    exit /b 1
)
for /f "delims=" %%v in ('python -c "import sys;print(sys.version.split()[0])" 2^>nul') do set "PYVER=%%v"
echo [1/5] Python %PYVER%

python -c "import fastapi, uvicorn, yaml, docx, openpyxl, numpy, multipart" >nul 2>nul
if errorlevel 1 (
    echo [2/5] 依赖缺失，正在安装 requirements.txt ...
    python -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] 依赖安装失败，请手动执行: python -m pip install -r requirements.txt
        pause
        exit /b 1
    )
) else (
    echo [2/5] 依赖已就绪
)

rem 大模型密钥：setx 写入的用户环境变量不会同步到已经开着的终端，这里从注册表补读一次
if not defined XJ_LLM_API_KEY (
    for /f "tokens=2,*" %%A in ('reg query HKCU\Environment /v XJ_LLM_API_KEY 2^>nul ^| findstr /I "XJ_LLM_API_KEY"') do set "XJ_LLM_API_KEY=%%B"
)
echo [3/5] 大模型配置
python scripts\check_llm.py --status
if errorlevel 1 (
    echo        问答将是抽取式回答（检索到的资料原文），不会调用大模型。
)
echo.

if defined RESEED (
    echo [4/5] 重新导入示范景区资料包（删除旧库）...
    python scripts\seed.py --force
    if errorlevel 1 (
        echo [ERROR] 资料导入失败，请检查 config.yaml 中 seed.package_dir 是否指向示范景区公开资料包。
        pause
        exit /b 1
    )
) else if exist "data\xiaojuan.db" (
    echo [4/5] 数据库已存在 data\xiaojuan.db（重导用: 启动后台.bat --reseed）
) else (
    echo [4/5] 首次运行，正在导入示范景区资料包 ...
    python scripts\seed.py
    if errorlevel 1 (
        echo [ERROR] 资料导入失败，请检查 config.yaml 中 seed.package_dir 是否指向示范景区公开资料包。
        pause
        exit /b 1
    )
)

netstat -ano | findstr ":%PORT%" | findstr "LISTENING" >nul
if not errorlevel 1 (
    echo [WARN] 端口 %PORT% 已被占用，后台可能已在运行，直接打开页面。
    if not defined XJ_NO_BROWSER (
        start "" http://%HOST%:%PORT%/visitor
        start "" http://%HOST%:%PORT%/admin
    )
    timeout /t 2 >nul
    exit /b 0
)

echo [5/5] 启动后台服务: http://%HOST%:%PORT%
echo        游客端 /visitor       管理端 /admin  （admin / admin）
echo        接口文档 /docs        健康检查 /health
echo        按 Ctrl+C 停止服务
echo.

if not defined XJ_NO_BROWSER start "" /b cmd /c "timeout /t 4 /nobreak >nul & start http://%HOST%:%PORT%/visitor & start http://%HOST%:%PORT%/admin"

python -m uvicorn app.main:app --host %HOST% --port %PORT% %RELOAD%
set "RC=%ERRORLEVEL%"
echo.
echo 后台服务已停止（退出码 %RC%）。
pause
exit /b %RC%
