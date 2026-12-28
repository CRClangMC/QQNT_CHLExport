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
setlocal
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "SCRIPT=%QX_BASE%keyword_stats.py"

if not exist "%SCRIPT%" goto :no_script
where python >nul 2>nul
if errorlevel 1 goto :no_python

set "QX_FILE=%~1"
if defined QX_FILE goto :check
set "QX_FILE="
set /p "QX_FILE=请把私聊 JSON 文件拖到本窗口，或粘贴完整路径（直接回车退出）: "
if not defined QX_FILE exit /b 0
set "QX_FILE=%QX_FILE:"=%"
for %%a in ("%QX_FILE%") do set "QX_FILE=%%~a"
if not defined QX_FILE exit /b 0

:check
if not exist "%QX_FILE%" goto :no_file

set "QX_KW="
set /p "QX_KW=请输入要统计的字符/关键词（直接回车退出）: "
if not defined QX_KW exit /b 0

python "%SCRIPT%" --file "%QX_FILE%" "%QX_KW%"
echo.
pause
exit /b 0

:no_file
echo [错误] 文件不存在：%QX_FILE%
pause
exit /b 1

:no_script
echo [错误] 找不到 keyword_stats.py，请确认它和本 bat 在同一目录
pause
exit /b 1

:no_python
echo [错误] 没找到 python，请安装 Python 3 并加入 PATH
pause
exit /b 1
