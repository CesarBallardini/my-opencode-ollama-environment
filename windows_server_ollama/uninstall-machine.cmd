@echo off
rem Reverts what install-machine.cmd recorded. Run it elevated, from a clone, never from machine_root.
uv run --no-project --python 3.14 python -I "%~dp0server_uninstall.py" --scope machine %*
