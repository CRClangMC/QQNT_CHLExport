@echo off
if defined QX_UTF8 goto :main
if "%~1"==":utf8" goto :main
chcp 65001 >nul
set "QX_UTF8=1"
if "%~1"=="" goto :relaunch_noarg
cmd /c ""%~f0" :utf8 %*"
goto :relaunch_done
:relaunch_noarg
cmd /c ""%~f0" :utf8"
:relaunch_done
exit /b %ERRORLEVEL%

:main
set "QX_BASE=%~dp0"
if "%~1"==":utf8" shift
setlocal enabledelayedexpansion
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "SCRIPT=%QX_BASE%chat_history_stats.py"
set "FAILED="

if not exist "%SCRIPT%" goto :no_script
where python >nul 2>nul
if errorlevel 1 goto :no_python

if "%~1"=="" goto :askfile
:loop
call :run "%~1"
shift
if not "%~1"=="" goto :loop
goto :done

:askfile
set /p "QX_PATH=请把聊天记录 JSON 拖到本窗口，或粘贴单个文件路径（直接回车退出）："
if not defined QX_PATH exit /b 0
for /f "tokens=1,* delims==" %%a in ('set QX_PATH 2^>nul') do set "QX_PATH=%%b"
if not defined QX_PATH exit /b 0
set "QX_PATH=%QX_PATH:"=%"
if not defined QX_PATH exit /b 0
call :run "%QX_PATH%"
goto :done

:no_script
echo [错误] 找不到 chat_history_stats.py，请确认它和本 bat 在同一目录
pause
exit /b 1

:no_python
echo [错误] 没找到 python，请安装 Python 3 并加入 PATH
pause
exit /b 1

:run
if not exist "%~1" goto :run_missing
python "%SCRIPT%" "%~1"
if errorlevel 1 goto :run_fail
exit /b 0

:run_missing
echo [失败] 找不到文件：%~1
set "FAILED=1"
exit /b 0

:run_fail
set "FAILED=1"
echo.
echo [失败] 统计出错：%~1
exit /b 0

:done
echo.
if defined FAILED echo 部分文件统计失败，请查看上方错误信息。
pause
exit /b 0
