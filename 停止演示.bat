@echo off
setlocal EnableExtensions
cd /d "%~dp0"
chcp 65001 >nul
title X-Juan AI Guide - Stop
echo Stopping the demo environment...
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop-demo.ps1" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo.
  echo [STOP FAILED] Exit code %RC%. Read the messages above.
  if not defined XJ_LAUNCHER_NO_PAUSE pause
  exit /b %RC%
)
echo.
echo Demo stopped.
if not defined XJ_LAUNCHER_NO_PAUSE timeout /t 3 /nobreak >nul
exit /b 0
