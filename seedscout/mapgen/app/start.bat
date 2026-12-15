@echo off
rem AutoCiv 刷图器：在本机 127.0.0.1 的空闲端口启动网页服务并打开默认浏览器。关闭此窗口即退出。
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set PYTHONOPTIMIZE=
set PYTHONWARNINGS=
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo 没有找到 Python 3。请安装 Python 3.12（勾选 Add to PATH）后重试。
  pause
  exit /b 1
)
%PY% "%~dp0server.py" --open %*
if errorlevel 1 pause
