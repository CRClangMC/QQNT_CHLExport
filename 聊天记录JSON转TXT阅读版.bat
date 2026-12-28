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
set "SCRIPT=%QX_BASE%json_to_txt.py"

if not exist "%SCRIPT%" goto :no_script
where python >nul 2>nul
if errorlevel 1 goto :no_python

set "FILES="
if "%~1"=="" goto :askfile
:collect
if "%~1"=="" goto :gotfiles
set "FILES=!FILES! "%~1""
shift
goto :collect

:askfile
set "QX_ONE="
set /p "QX_ONE=请把 JSON 文件拖到本窗口，或粘贴单个文件路径（直接回车退出）: "
if not defined QX_ONE exit /b 0
for /f "tokens=1,* delims==" %%a in ('set QX_ONE 2^>nul') do set "QX_ONE=%%b"
set "QX_ONE=%QX_ONE:"=%"
if not defined QX_ONE exit /b 0
set "FILES="%QX_ONE%""

:gotfiles
echo.
echo 请选择阅读版格式:
echo   [1] 简约 simple   -- 一行一条（完整时间 + [收]/[发] + 内容）
echo   [2] 标准 standard -- 按日期分节 + 类型标签
echo   [3] 华丽 fancy    -- 方框标题 + 日期星期 + 图标 + 类型/方向统计
echo   [4] 全部生成（三种都来一份）
set "QX_SEL="
set /p "QX_SEL=输入 1/2/3/4，直接回车 = 4: "
for /f "tokens=1,* delims==" %%a in ('set QX_SEL 2^>nul') do set "QX_SEL=%%b"
set "STYLE=all"
if "%QX_SEL%"=="1" set "STYLE=simple"
if "%QX_SEL%"=="2" set "STYLE=standard"
if "%QX_SEL%"=="3" set "STYLE=fancy"

set "QX_ME="
set /p "QX_ME=自己的 QQ 号（群聊用来分收/发，留空直接回车）: "
if not defined QX_ME goto :run
for /f "tokens=1,* delims==" %%a in ('set QX_ME 2^>nul') do set "QX_ME=%%b"
echo(!QX_ME!| findstr /r "^[0-9][0-9]*$" >nul || set "QX_ME="

:run
echo.
if defined QX_ME goto :run_me
python "%SCRIPT%" %FILES% --style %STYLE%
goto :after_run
:run_me
python "%SCRIPT%" %FILES% --style %STYLE% --me %QX_ME%
:after_run
echo.
pause
exit /b 0

:no_script
echo [错误] 找不到 json_to_txt.py，请确认它和本 bat 在同一目录
pause
exit /b 1

:no_python
echo [错误] 没找到 python，请安装 Python 3 并加入 PATH
pause
exit /b 1
