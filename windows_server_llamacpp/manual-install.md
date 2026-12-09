# Manual install of llama.cpp on Windows Server, beside Ollama

These steps install llama.cpp's `llama-server` as a second shared model server, next to the Ollama one of
`docs/host-manual-install.md`, so the two can be compared on the same machine with the same models and the same
users. Each step is a PowerShell block to paste into an elevated console, followed by a check.

The values are those of `windows_server_llamacpp/install.config.json`, and `tests/test_docs.py` keeps them equal:
when a pin changes there, it changes here too. There is no installer program for this variant yet, so nothing is
recorded in a journal: step 14 removes it by hand.

| What | Where |
| --- | --- |
| Root | `E:\projects\production\local-llm-llamacpp` |
| Service | `local-llm-llamacpp` (display name `local-llm llama.cpp`), as `NT AUTHORITY\LocalService` |
| Listener | `127.0.0.1:11435`, beside Ollama's `127.0.0.1:11434` |
| Server | `llama-server` in router mode: one process that starts one instance per model, from `models.ini` |
| Firewall rule | `local-llm-llamacpp: llama-server direct outbound` |
| Users' files | `%USERPROFILE%\local-llm-llamacpp`: `opencode-llamacpp.cmd`, `claude-llamacpp.cmd` |

The model names are those of the Ollama variant (`qwen3-coder-q8-64k`, `qwen3-coder-q4-64k`, `gpt-oss-64k`), so a
user changes server by changing launcher, and nothing else.

## 0. Before you start

- The Ollama variant installed through step 13 of `docs/host-manual-install.md`, at
  `E:\projects\production\local-llm`. This variant uses its NSSM, its private OpenCode and Claude Code binaries,
  its egress proxy (`127.0.0.1:8899`), and each user's `%USERPROFILE%\local-llm` from `install-user.cmd`.
- 75 GB free on drive `E:`: the three GGUF files take 63 GB.
- The clone updated, so that it has `windows_server_llamacpp\`.
- A console started with "Run as administrator".

## 1. Session variables

Paste this first, and again whenever you open a new console. Change `$Clone` if the clone is elsewhere.

```powershell
$PSNativeCommandArgumentPassing = 'Legacy'   # PowerShell 7: pass quotes to nssm.exe as Windows PowerShell does
$ProgressPreference = 'SilentlyContinue'
$ErrorActionPreference = 'Stop'

$Clone      = 'C:\src\my-opencode-ollama-environment'
$Root       = 'E:\projects\production\local-llm-llamacpp'
$OllamaRoot = 'E:\projects\production\local-llm'
$Nssm       = "$OllamaRoot\nssm\nssm.exe"
$Llama      = "$Root\llama\llama-server.exe"
$Curl       = "$env:SystemRoot\System32\curl.exe"
$Stage      = "$Root\tmp"

# The same two functions as step 1 of docs/host-manual-install.md: resumable, verified downloads.
function Get-Verified([string]$Url, [string]$Path, [string]$Sha256) {
    if ((Test-Path -LiteralPath $Path) -and (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash -eq $Sha256) {
        return "ok  $Path (already downloaded)"
    }
    $part = "$Path.$($Sha256.Substring(0, 12)).part"
    & $Curl --location --fail --continue-at - --connect-timeout 60 --speed-limit 1 --speed-time 60 --output $part $Url
    if ($LASTEXITCODE) { throw "curl.exe exited with code $LASTEXITCODE for $Url; run the block again to resume" }
    Assert-Sha256 $part $Sha256 | Out-Null
    Move-Item -LiteralPath $part -Destination $Path -Force
    "ok  $Path"
}
function Assert-Sha256([string]$Path, [string]$Sha256) {
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLower()
    if ($actual -ne $Sha256) { throw "SHA-256 of ${Path} is $actual, expected $Sha256; delete the file and run the block again" }
    "ok  $Path"
}
```

## 2. Preflight

```powershell
Get-Volume -DriveLetter E | Format-Table DriveType, @{ n = 'FreeGB'; e = { [int]($_.SizeRemaining / 1GB) } }
'NSSM present: {0}' -f (Test-Path $Nssm)
'User binaries present: {0}' -f ((Test-Path "$OllamaRoot\bin\opencode.exe") -and (Test-Path "$OllamaRoot\bin\claude.exe"))
Get-Service local-llm-ollama, local-llm-egress-proxy | Format-Table Name, Status
'Port 11435 free: {0}' -f (-not (Get-NetTCPConnection -LocalPort 11435 -ErrorAction SilentlyContinue))
'Root exists already: {0}' -f (Test-Path $Root)
'github.com', 'huggingface.co' |
    ForEach-Object { '{0,-16} {1}' -f $_, (Test-NetConnection $_ -Port 443 -InformationLevel Quiet -WarningAction SilentlyContinue) }
```

Expected: `FreeGB` at least 75; every line `True`, except `Root exists already: False`; both services `Running`.
Hugging Face sends the downloads on to its own content servers: if step 5 stops at a redirect, ask for those hosts
too.

## 3. Directories and their ACLs

The same scheme as step 3 of the Ollama guide. The root: only administrators change it; users and the service list
it. `llama`, `config` and `templates` are read by everyone and changed by administrators. `models` is read by the
service and administrators only, and changed by administrators only, so that no request to the server can delete a
model. `data` and `logs` are the service's, and `tmp` is for these steps, administrators only.

```powershell
New-Item -ItemType Directory -Force $Root | Out-Null
icacls $Root /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-32-545:RX' '*S-1-5-19:RX'
$program = 'llama', 'config', 'templates'
$private = 'data', 'logs'
foreach ($d in $program + $private + 'models') { New-Item -ItemType Directory -Force "$Root\$d" | Out-Null }
foreach ($d in $program) {
    icacls "$Root\$d" /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX' '*S-1-5-19:(OI)(CI)RX'
}
icacls "$Root\models" /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-19:(OI)(CI)RX'
foreach ($d in $private) {
    icacls "$Root\$d" /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F'
    icacls "$Root\$d" /grant '*S-1-5-19:(OI)(CI)M'
}
New-Item -ItemType Directory -Force $Stage, "$Root\data\tmp", "$Root\data\cache" | Out-Null
icacls $Stage /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F'
```

Check: `icacls "$Root\models"` lists SYSTEM and Administrators with `(F)` and `NT AUTHORITY\LOCAL SERVICE` with
`(RX)`, and no `Users`. `icacls "$Root\data"` lists LOCAL SERVICE with `(M)`.

## 4. llama.cpp

The Windows CPU build, pinned by its SHA-256 as GitHub publishes it. llama.cpp publishes several builds a day, all
of them marked as pre-releases; this one, `b13075`, was the newest on 2026-12-08.

```powershell
Get-Verified 'https://github.com/ggml-org/llama.cpp/releases/download/b13075/llama-b13075-bin-win-cpu-x64.zip' `
    "$Stage\llama-b13075-bin-win-cpu-x64.zip" 'f4f91398056d28d5259419f683599221972bb3ca5dc062109cccb3e6b003d93b'
Expand-Archive -Force "$Stage\llama-b13075-bin-win-cpu-x64.zip" "$Root\llama"
& $Llama --version
& $Llama --help | Select-String -SimpleMatch -- '--models-preset', '--models-max', '--offline', '--no-webui', '--no-slots'
```

Check: `--version` names `b13075`, and the help shows all five options. The zip carries one CPU library per
processor family (`ggml-cpu-*.dll`); `llama-server` picks the best one for this processor when it starts, and
`--version` names it.

## 5. The models

The GGUF files from Hugging Face, each pinned by the repository commit and its SHA-256. The Q8 and Q4 files are the
same quantizations as the Ollama tags `qwen3-coder:30b-a3b-q8_0` and `qwen3-coder:30b-a3b-q4_K_M`, but not the same
files: small differences in speed and answers between the two servers can come from that. All three are
Apache-2.0.

| Name | File | Bytes |
| --- | --- | --- |
| `qwen3-coder-q8-64k` | `Qwen3-Coder-30B-A3B-Instruct-Q8_0.gguf` | 32483935392 |
| `qwen3-coder-q4-64k` | `Qwen3-Coder-30B-A3B-Instruct-Q4_K_M.gguf` | 18556689568 |
| `gpt-oss-64k` | `gpt-oss-20b-MXFP4.gguf` | 12109566624 |

```powershell
$hf = 'https://huggingface.co'
Get-Verified "$hf/unsloth/Qwen3-Coder-30B-A3B-Instruct-GGUF/resolve/b17cb02dd882d5b6ab62fc777ad2995f19668350/Qwen3-Coder-30B-A3B-Instruct-Q8_0.gguf" `
    "$Root\models\Qwen3-Coder-30B-A3B-Instruct-Q8_0.gguf" '4ff1cff607804037bf6d2168249c570baa4e1621292b159c0e06591e0d7c3066'
Get-Verified "$hf/unsloth/Qwen3-Coder-30B-A3B-Instruct-GGUF/resolve/b17cb02dd882d5b6ab62fc777ad2995f19668350/Qwen3-Coder-30B-A3B-Instruct-Q4_K_M.gguf" `
    "$Root\models\Qwen3-Coder-30B-A3B-Instruct-Q4_K_M.gguf" 'fadc3e5f8d42bf7e894a785b05082e47daee4df26680389817e2093056f088ad'
Get-Verified "$hf/ggml-org/gpt-oss-20b-GGUF/resolve/41e8a94d15d62070b36cf4553a0250717ecf46b8/gpt-oss-20b-MXFP4.gguf" `
    "$Root\models\gpt-oss-20b-MXFP4.gguf" '27cd6c432c7672cb812a92f611cf3ba7bbc35928262bb1e1253ff4ee6ae35901'
Get-ChildItem "$Root\models" | Format-Table Name, Length
```

Check: three `ok` lines, and the three lengths of the table. A stopped download resumes when the block runs again.

## 6. The model presets

`models.ini` names the three models and their settings. Its `[*]` section applies to all of them: a 64k context,
flash attention, the model's own chat template (`jinja`, which tool calls need) and one request at a time per model.
Each model section names its file and loads it when the service starts.

```powershell
Copy-Item "$Clone\windows_server_llamacpp\machine\models.ini" "$Root\config\models.ini"
Get-Content "$Root\config\models.ini"
```

The file names the model paths under `E:/projects/production/local-llm-llamacpp`. With another `$Root`, edit the
three `model =` lines to match.

## 7. Benchmark: the best settings for this processor

`llama-bench` measures each model with up to three thread counts (the cores of one NUMA node, all cores, and all
logical processors) and two micro-batch sizes. On a machine with more than one NUMA node it runs once more with the
memory spread over the nodes. Run it before the service exists, while nobody uses Ollama; it takes about half an hour
for the three models. It watches the processors for five seconds first, and does not start while they are more than
20 % busy: it names the busiest processes instead. `-Force` measures anyway, with numbers that are then too low.

```powershell
& "$Clone\windows_server_llamacpp\bench-llamacpp.ps1" -Sections sweep
```

If the execution policy refuses the script, run `Set-ExecutionPolicy -Scope Process RemoteSigned` first; it lasts
until the console closes.

The script prints a table and names, for each model, the settings with the fastest prompt processing at 4096
tokens: reading the code under review is most of the time a review takes. Put those settings into the `[*]` section
of `$Root\config\models.ini`, for example:

```ini
threads = 16
ubatch-size = 2048
batch-size = 2048
numa = distribute
```

`numa = distribute` only when the `numa=distribute` row was the fastest. Without a line, llama.cpp chooses on its own.

## 8. The service

```powershell
& $Nssm install local-llm-llamacpp $Llama
& $Nssm set local-llm-llamacpp AppParameters "--models-preset \`"$Root\config\models.ini\`" --models-max 3 --host 127.0.0.1 --port 11435 --no-webui --no-slots --offline"
& $Nssm set local-llm-llamacpp AppDirectory "$Root\data"
& $Nssm set local-llm-llamacpp AppEnvironmentExtra "LLAMA_CACHE=$Root\data\cache" "TEMP=$Root\data\tmp" "TMP=$Root\data\tmp"
& $Nssm set local-llm-llamacpp AppStdout "$Root\logs\llamacpp.log"
& $Nssm set local-llm-llamacpp AppStderr "$Root\logs\llamacpp.log"
& $Nssm set local-llm-llamacpp DisplayName 'local-llm llama.cpp'
& $Nssm set local-llm-llamacpp ObjectName 'NT AUTHORITY\LocalService' '""'
& $Nssm set local-llm-llamacpp Start SERVICE_AUTO_START
& $Nssm set local-llm-llamacpp AppExit Default Restart
& $Nssm start local-llm-llamacpp

$deadline = (Get-Date).AddSeconds(600)
do {
    Start-Sleep -Seconds 5
    try { $health = Invoke-RestMethod 'http://127.0.0.1:11435/health' -TimeoutSec 3 } catch { $health = $null }
} until ($health -or (Get-Date) -gt $deadline)
$health
(Invoke-RestMethod 'http://127.0.0.1:11435/v1/models').data | Format-Table id
```

- `--models-max 3` keeps the three models loaded together; this server has the memory for it.
- `--offline` stops the server from downloading models, and `--no-webui` drops the browser interface.
- `--no-slots` hides the endpoint that shows what each model is working on, other users' prompts included.
- `LLAMA_CACHE`, `TEMP` and `TMP` keep every file of the service under `$Root\data`, out of any profile.

Check: `$health` shows `ok`, and the list shows the three names of `models.ini`. Loading 63 GB from disk takes a few
minutes. Then one short chat with each model, through the OpenAI and the Anthropic interfaces:

```powershell
foreach ($m in 'qwen3-coder-q8-64k', 'qwen3-coder-q4-64k', 'gpt-oss-64k') {
    $openai = @{ model = $m; max_tokens = 256; messages = @(@{ role = 'user'; content = 'Say ok.' }) } | ConvertTo-Json -Depth 4
    $r = Invoke-RestMethod 'http://127.0.0.1:11435/v1/chat/completions' -Method Post -ContentType 'application/json' -Body $openai -TimeoutSec 900
    $a = Invoke-RestMethod 'http://127.0.0.1:11435/v1/messages' -Method Post -ContentType 'application/json' -Body $openai -TimeoutSec 900
    '{0,-20} openai: {1}  anthropic: {2}' -f $m, $r.choices[0].message.content, ($a.content | Where-Object type -eq 'text').text
}
Get-CimInstance Win32_Service -Filter "Name = 'local-llm-llamacpp'" | Format-Table Name, State, StartMode, StartName
Get-NetTCPConnection -LocalPort 11435 | Where-Object RemotePort -eq 0 | Format-Table LocalAddress, LocalPort
```

Expected: an answer from each model on both lines; the service `Running`, `Auto`, `NT AUTHORITY\LocalService`;
port 11435 listening on `127.0.0.1` only. If the service does not start, read `$Root\logs\llamacpp.log`.

## 9. The firewall rule

`llama-server.exe` must not reach the internet. Its model instances talk to the router over the loopback, which
Windows Firewall does not filter: the Ollama runner works the same way under its own rule.

```powershell
$name = 'local-llm-llamacpp: llama-server direct outbound'
if (-not (Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -DisplayName $name -Direction Outbound -Action Block -Program $Llama -Profile Any -Enabled True | Out-Null
}
Get-NetFirewallRule -DisplayName 'local-llm*' |
    Format-Table DisplayName, Enabled, Direction, Action, @{ n = 'Program'; e = { ($_ | Get-NetFirewallApplicationFilter).Program } }
```

Check: the new rule `True`, `Outbound`, `Block`, with `$Root\llama\llama-server.exe`, beside the four rules of the
Ollama variant.

## 10. Benchmark: Ollama against llama.cpp

The same review request, about 4096 tokens of real Python plus an instruction, sent to each server and each model:
one warm-up, then two measured runs. Run it while nobody uses the models.

```powershell
& "$Clone\windows_server_llamacpp\bench-llamacpp.ps1" -Sections servers
```

The table has one row per server, model and run: `prompt_tps` is how fast the server reads the request, and
`output_tps` how fast it writes the answer. For reviewing a dozen files, the first counts most. The results are kept
in `$Root\tmp\bench-*.csv`.

## 11. The users' files

```powershell
robocopy "$Clone\windows_server_llamacpp\local-llm" "$Root\templates" /MIR /NFL /NDL /NJH
if ($LASTEXITCODE -ge 8) { throw "robocopy failed with exit code $LASTEXITCODE" }
Get-ChildItem -Recurse -File "$Root\templates" | Format-Table FullName
```

Check: `opencode-llamacpp.cmd`, `claude-llamacpp.cmd`, and `opencode\config\opencode\opencode.json` and `AGENTS.md`.

## 12. Each user

Once the user has run the Ollama variant's `install-user.cmd`, in their own session, not elevated:

```bat
robocopy E:\projects\production\local-llm-llamacpp\templates "%USERPROFILE%\local-llm-llamacpp" /E /NFL /NDL /NJH
"%USERPROFILE%\local-llm-llamacpp\opencode-llamacpp.cmd"
```

`opencode-llamacpp.cmd` and `claude-llamacpp.cmd` start OpenCode and Claude Code against llama.cpp. They are not on
the Path: `opencode` and `claude` stay on Ollama. For Claude Code, `LOCAL_LLM_MODEL` chooses the model, as with
`claude-local`, which it shares its configuration and history with.

## 13. Clean up

```powershell
Get-ChildItem -LiteralPath $Stage -Force | Where-Object Name -notlike 'bench-*.csv' | Remove-Item -Recurse -Force
```

This keeps the benchmark results.

## 14. Removing

Each user: `rmdir /s /q "%USERPROFILE%\local-llm-llamacpp"`. Then, elevated, after step 1:

```powershell
sc.exe stop local-llm-llamacpp; Start-Sleep -Seconds 10; sc.exe delete local-llm-llamacpp
Remove-NetFirewallRule -DisplayName 'local-llm-llamacpp: llama-server direct outbound' -ErrorAction SilentlyContinue
foreach ($d in 'llama', 'config', 'templates', 'models', 'data', 'logs', 'tmp') {
    if (Test-Path "$Root\$d") { Remove-Item -Recurse -Force "$Root\$d" }
}
if (-not (Get-ChildItem -Force $Root)) { Remove-Item $Root }
```

This deletes the models too: to keep them, move `$Root\models` elsewhere first. The Ollama variant is not touched.

## 15. Known risks

- **No authentication.** As with Ollama, every user session on the server can send requests to `127.0.0.1:11435`.
  In router mode that includes loading and unloading models (`/models/load`, `/models/unload`): a user can unload
  a model in the middle of another user's request. Downloads through the server are stopped twice, by `--offline`
  and by the firewall rule, and the service cannot delete a model file, since it only reads `models`.
- **The folders above the root.** The same risk as section 17 of `docs/host-manual-install.md`, and the same fix: on
  the first target server it is accepted for both roots.
- **Pre-release builds.** Every llama.cpp build is published as a pre-release. Before a newer build replaces
  `b13075`, run both benchmarks again on it.
