@echo off
rem Claude Code against the server's llama.cpp only (Anthropic-format /v1/messages on
rem 127.0.0.1:11435). It shares the configuration and history of claude-local, the Ollama launcher:
rem the model names are the same on both servers. Every model slot points at the local model
rem (LOCAL_LLM_MODEL, default qwen3-coder-q8-64k; also qwen3-coder-q4-64k or gpt-oss-64k);
rem non-essential traffic off; web access only through the shared egress proxy. The binary, the
rem proxy and machine-root.cmd are the Ollama variant's: install that one first (install-user.cmd).
setlocal
call "%USERPROFILE%\local-llm\ensure-proxy.cmd" || exit /b 1
call "%USERPROFILE%\local-llm\machine-root.cmd"
set "CLAUDE_CONFIG_DIR=%USERPROFILE%\local-llm\claude\config"
set ANTHROPIC_BASE_URL=http://127.0.0.1:11435
set ANTHROPIC_AUTH_TOKEN=llamacpp
set ANTHROPIC_API_KEY=
if not defined LOCAL_LLM_MODEL set LOCAL_LLM_MODEL=qwen3-coder-q8-64k
set ANTHROPIC_MODEL=%LOCAL_LLM_MODEL%
set ANTHROPIC_DEFAULT_OPUS_MODEL=%LOCAL_LLM_MODEL%
set ANTHROPIC_DEFAULT_SONNET_MODEL=%LOCAL_LLM_MODEL%
set ANTHROPIC_DEFAULT_HAIKU_MODEL=%LOCAL_LLM_MODEL%
set ANTHROPIC_SMALL_FAST_MODEL=%LOCAL_LLM_MODEL%
set CLAUDE_CODE_SUBAGENT_MODEL=%LOCAL_LLM_MODEL%
set CLAUDE_CODE_MAX_OUTPUT_TOKENS=8192
rem Context window of the local model, as set by ctx-size in models.ini.
set LOCAL_LLM_CONTEXT=65536
set CLAUDE_CODE_AUTO_COMPACT_WINDOW=%LOCAL_LLM_CONTEXT%
set CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
set DISABLE_TELEMETRY=1
set DISABLE_ERROR_REPORTING=1
set DISABLE_AUTOUPDATER=1
set DISABLE_BUG_COMMAND=1
set DISABLE_PROMPT_CACHING=1
set CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY=1
set CLAUDE_CODE_DISABLE_OFFICIAL_MARKETPLACE_AUTOINSTALL=1
"%LOCAL_LLM_ROOT%\bin\claude.exe" %*
