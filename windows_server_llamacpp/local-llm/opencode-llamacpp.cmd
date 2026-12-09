@echo off
rem opencode against the server's llama.cpp (llama-server on 127.0.0.1:11435) only. Own
rem config/data/cache/state, so neither the cloud profile nor the Ollama one is read; vendor-facing
rem features disabled; web access only through the shared egress proxy. The binary, the proxy and
rem machine-root.cmd are the Ollama variant's: install that one first (install-user.cmd).
setlocal
call "%USERPROFILE%\local-llm\ensure-proxy.cmd" || exit /b 1
call "%USERPROFILE%\local-llm\machine-root.cmd"
set "ROOT=%USERPROFILE%\local-llm-llamacpp\opencode"
set "XDG_CONFIG_HOME=%ROOT%\config"
set "XDG_DATA_HOME=%ROOT%\data"
set "XDG_CACHE_HOME=%ROOT%\cache"
set "XDG_STATE_HOME=%ROOT%\state"
set "OPENCODE_CONFIG_DIR=%ROOT%\config\opencode"
set OPENCODE_DISABLE_MODELS_FETCH=true
set OPENCODE_DISABLE_AUTOUPDATE=true
set OPENCODE_DISABLE_SHARE=true
set OPENCODE_DISABLE_DEFAULT_PLUGINS=true
set OPENCODE_DISABLE_LSP_DOWNLOAD=true
set OPENCODE_DISABLE_EXTERNAL_SKILLS=true
set OPENCODE_DISABLE_CLAUDE_CODE=true
set OPENCODE_PURE=true
set ANTHROPIC_API_KEY=
set OPENAI_API_KEY=
set OPENCODE_API_KEY=
"%LOCAL_LLM_ROOT%\bin\opencode.exe" %*
