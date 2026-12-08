@echo off
rem Machine scope, once per server, from an elevated console: Ollama, the models, the services,
rem the private binaries and the firewall rules, all under machine_root.
uv run --no-project --python 3.14 python -I "%~dp0server_install.py" --scope machine %*
