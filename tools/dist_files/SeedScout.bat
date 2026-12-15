@echo off
rem Civ6 Seed Scout - fallback launcher (SeedScout.exe does the same and also stops the server when closed)
setlocal
set "HERE=%~dp0"
set PYTHONHOME=
set PYTHONPATH=
set PYTHONSTARTUP=
set PYTHONEXECUTABLE=
set PYTHONOPTIMIZE=
set PYTHONWARNINGS=
set PYTHONNOUSERSITE=1
set PYTHONIOENCODING=utf-8
set PYTHONDONTWRITEBYTECODE=1
chcp 65001 >nul
title Civ6 Seed Scout
if not exist "%HERE%runtime\python.exe" (
  echo runtime\python.exe not found - extract the whole ZIP first.
  pause
  exit /b 1
)
"%HERE%runtime\python.exe" "%HERE%engine\mapgen\app\server.py" --open %*
if errorlevel 1 pause
endlocal
