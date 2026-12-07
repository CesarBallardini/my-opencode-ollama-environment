@echo off
rem The egress proxy of this server runs for every user as the service local-llm-egress-proxy on
rem 127.0.0.1:8899. This script only checks that it listens, then points this shell's HTTP(S)
rem traffic at it. Loopback (Ollama) bypasses it.
netstat -ano | findstr /R /C:"127\.0\.0\.1:8899 .*LISTENING" >nul
if errorlevel 1 (
  echo the shared egress proxy is not listening on 127.0.0.1:8899; ask an administrator to start the service local-llm-egress-proxy. 1>&2
  exit /b 1
)
set "HTTPS_PROXY=http://127.0.0.1:8899"
set "HTTP_PROXY=http://127.0.0.1:8899"
set "https_proxy=http://127.0.0.1:8899"
set "http_proxy=http://127.0.0.1:8899"
set "NO_PROXY=127.0.0.1,localhost,::1"
set "no_proxy=127.0.0.1,localhost,::1"
exit /b 0
