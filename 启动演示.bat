@echo off
setlocal EnableExtensions
cd /d "%~dp0"
chcp 65001 >nul
title X-Juan AI Guide - Start
echo Starting the demo environment...
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-demo.ps1" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
  echo.
  echo [START FAILED] Exit code %RC%. Read the messages above.
  if not defined XJ_LAUNCHER_NO_PAUSE pause
  exit /b %RC%
)
echo.
echo Demo is running. To stop it, double-click the stop .bat file.
if not defined XJ_LAUNCHER_NO_PAUSE timeout /t 5 /nobreak >nul
exit /b 0
