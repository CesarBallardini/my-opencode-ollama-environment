@echo off
rem Reverts what install-user.cmd recorded for this user.
rem From the copy the machine install puts under machine_root\installer, it runs on the server's
rem shared Python; from a clone of the repository, through uv.
set "LOCAL_LLM_PYTHON=%~dp0..\..\python\cpython-3.14-windows-x86_64-none\python.exe"
if exist "%LOCAL_LLM_PYTHON%" goto shared
uv run --no-project --python 3.14 python -I "%~dp0server_uninstall.py" --scope user %*
exit /b %ERRORLEVEL%
:shared
"%LOCAL_LLM_PYTHON%" -I "%~dp0server_uninstall.py" --scope user %*
exit /b %ERRORLEVEL%
