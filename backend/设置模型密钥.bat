@echo off
chcp 936 >nul
title 设置大模型密钥
setlocal EnableExtensions
cd /d "%~dp0"

echo ============================================================
echo   景区智搜 · 设置大模型密钥
echo ============================================================
echo.
echo 问答的最后一环由大模型生成答案。这个脚本把密钥保存到当前 Windows 用户的环境变量
echo XJ_LLM_API_KEY，后台启动时自动读取；密钥不写进 config.yaml，也不会随代码提交。
echo.
echo 默认使用 DeepSeek，密钥在这里申请：https://platform.deepseek.com/api_keys
echo 换成其他 OpenAI 兼容服务时，改 config.yaml 里的 llm.api_base 与 llm.model。
echo.
set /p KEY=请输入密钥（sk-...）:
if not defined KEY goto :empty
setx XJ_LLM_API_KEY "%KEY%" >nul
if errorlevel 1 goto :failed
set "XJ_LLM_API_KEY=%KEY%"
echo.
echo 已保存，正在验证（会发送一句最小请求）...
echo.
python scripts\check_llm.py
if errorlevel 1 goto :verify_failed
echo.
echo [OK] 验证通过。关掉这个窗口，重新运行 启动后台.bat，问答就由大模型生成。
pause
exit /b 0

:empty
echo.
echo [ERROR] 没有输入密钥。
pause
exit /b 1

:failed
echo.
echo [ERROR] 保存失败：请用当前的 Windows 用户运行本脚本。
pause
exit /b 1

:verify_failed
echo.
echo [WARN] 密钥已保存，但验证没有通过。请检查：
echo        1. 密钥是否输入正确、网络是否可用；
echo        2. config.yaml 里 llm.api_base 与 llm.model 是否与服务商一致。
pause
exit /b 1
