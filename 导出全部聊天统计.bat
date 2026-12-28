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
set "SCRIPT=%QX_BASE%chat_history_stats_all.py"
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
set /p "QX_DIR=请把包含聊天记录 JSON 的目录（或目录内的某个 json 文件）拖到本窗口，或粘贴路径（直接回车退出）："
if not defined QX_DIR exit /b 0
for /f "tokens=1,* delims==" %%a in ('set QX_DIR 2^>nul') do set "QX_DIR=%%b"
if not defined QX_DIR exit /b 0
set "QX_DIR=%QX_DIR:"=%"
if not defined QX_DIR exit /b 0
call :run "%QX_DIR%"
goto :done

:no_script
echo [错误] 找不到 chat_history_stats_all.py，请确认它和本 bat 在同一目录
pause
exit /b 1

:no_python
echo [错误] 没找到 python，请安装 Python 3 并加入 PATH
pause
exit /b 1

:run
if exist "%~1\*" goto :run_dir
if exist "%~1" goto :run_file
echo [失败] 找不到目录或文件：%~1
set "FAILED=1"
exit /b 0

:run_dir
python "%SCRIPT%" "%~1"
if errorlevel 1 goto :run_fail
exit /b 0

:run_file
for %%d in ("%~1") do set "QX_DP=%%~dpd"
if "!QX_DP:~-1!"=="\" set "QX_DP=!QX_DP:~0,-1!"
python "%SCRIPT%" "!QX_DP!"
if errorlevel 1 goto :run_fail
exit /b 0

:run_fail
set "FAILED=1"
echo.
echo [失败] 统计出错：%~1
exit /b 0

:done
echo.
if defined FAILED echo 部分目录统计失败，请查看上方错误信息。
pause
exit /b 0
