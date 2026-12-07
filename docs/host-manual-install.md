# Manual install of the machine part on Windows Server

These steps do by hand what `windows_server\install-machine.cmd` does: the machine part of the installation,
done once per server from an elevated console. Each step is a PowerShell block to paste into that console,
followed by a check. The users then install their own part with `install-user.cmd`, as usual (step 14).

The order and the values are those of `windows_server/server_install.py` and `windows_server/install.config.json`.
`tests/test_docs.py` keeps the pins, names and paths below equal to the configuration: when a pin changes
there, it changes here too.

A manual install records nothing in the machine journal, so it is not seen by the programs:

- `uninstall-machine.cmd` has nothing to revert. Remove a manual install by hand (step 16).
- `install-machine.cmd` refuses to run over it: its preflight stops at directories under `machine_root` that its
  journal did not record. Remove the manual install first, or keep maintaining it by hand.

## 0. Before you start

- Windows Server 2022 (build 20348) or later, 64-bit, with at least 32 GB of RAM.
- A fixed local drive `E:` with 40 GB free (70 GB with the optional `gpt-oss` models).
- Git for Windows and uv, installed with their own installers (the server has no winget).
- A clone of this repository outside `E:\projects\production\local-llm`, for example
  `C:\src\my-opencode-ollama-environment`.
- A console started with "Run as administrator": Windows PowerShell or PowerShell 7.

## 1. Session variables

Paste this first, and again whenever you open a new console. Change `$Clone` if the clone is elsewhere.

```powershell
# PowerShell 7 must pass quotes and empty arguments to nssm.exe as Windows PowerShell does.
$PSNativeCommandArgumentPassing = 'Legacy'
$ProgressPreference = 'SilentlyContinue'   # Invoke-WebRequest is much faster without the progress bar
$ErrorActionPreference = 'Stop'

$Clone  = 'C:\src\my-opencode-ollama-environment'
$Root   = 'E:\projects\production\local-llm'
$Py     = "$Root\python\cpython-3.14-windows-x86_64-none\python.exe"
$Ollama = "$Root\ollama\ollama.exe"
$Nssm   = "$Root\nssm\nssm.exe"
$Stage  = Join-Path $env:TEMP 'local-llm-staging'
New-Item -ItemType Directory -Force $Stage | Out-Null

# Download a file and stop unless its SHA-256 is the pinned one.
function Get-Verified([string]$Url, [string]$Path, [string]$Sha256) {
    Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $Path
    Assert-Sha256 $Path $Sha256
}
function Assert-Sha256([string]$Path, [string]$Sha256) {
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLower()
    if ($actual -ne $Sha256) { throw "SHA-256 of ${Path} is $actual, expected $Sha256" }
    "ok  $Path"
}
```

## 2. Preflight

```powershell
$os = Get-CimInstance Win32_OperatingSystem
'{0}, build {1}, ProductType {2}' -f $os.Caption, $os.BuildNumber, $os.ProductType
'64-bit: {0}' -f [Environment]::Is64BitOperatingSystem
'RAM: {0:N0} GB' -f ($os.TotalVisibleMemorySize / 1MB)
Get-Volume -DriveLetter E | Format-Table DriveType, FileSystem, @{ n = 'FreeGB'; e = { [int]($_.SizeRemaining / 1GB) } }
'Elevated: {0}' -f ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
Get-Command uv, git -ErrorAction SilentlyContinue | Format-Table Name, Source
'Root exists already: {0}' -f (Test-Path $Root)
Get-NetFirewallProfile -PolicyStore ActiveStore | Format-Table Name, Enabled, AllowLocalFirewallRules
'github.com', 'objects.githubusercontent.com', 'ollama.com', 'registry.ollama.ai', 'downloads.claude.ai', 'nssm.cc' |
    ForEach-Object { '{0,-32} {1}' -f $_, (Test-NetConnection $_ -Port 443 -InformationLevel Quiet -WarningAction SilentlyContinue) }
```

Expected:

- ProductType 3 (a server) or 2 (a domain controller), and a build of at least 20348.
- `64-bit: True`, at least 32 GB of RAM, `DriveType` `Fixed`, and enough `FreeGB`.
- `Elevated: True`, both commands found, and `Root exists already: False`.
- Every firewall profile `Enabled` `True`, and `AllowLocalFirewallRules` `True` or `NotConfigured`. When it is
  `False`, Group Policy ignores local rules, and the rules of step 13 would do nothing: ask the domain
  administrators for an exception first.
- Every host `True`.

## 3. Directories and their ACLs

Each directory gets an ACL of its own, by SID, so it holds whatever the volume root allows. The program
directories can be read by every user and by the services, and changed by administrators only. `data` and
`logs` are changed by the services (LocalService) and are not readable by users.

```powershell
$program = 'ollama', 'nssm', 'python', 'bin', 'proxy', 'installer'
$private = 'data', 'logs'
foreach ($d in $program + $private) { New-Item -ItemType Directory -Force "$Root\$d" | Out-Null }
foreach ($d in $program) {
    icacls "$Root\$d" /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-32-545:(OI)(CI)RX' '*S-1-5-19:(OI)(CI)RX'
}
foreach ($d in $private) {
    icacls "$Root\$d" /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F'
    icacls "$Root\$d" /grant '*S-1-5-19:(OI)(CI)M'
}
```

Check: `icacls "$Root\bin"` lists `NT AUTHORITY\SYSTEM` and `BUILTIN\Administrators` with `(F)`, and `BUILTIN\Users`
and `NT AUTHORITY\LOCAL SERVICE` with `(RX)`. `icacls "$Root\data"` lists `NT AUTHORITY\LOCAL SERVICE` with `(M)`
and no `Users`. No entry shows `(I)` among its flags, which would mean it is inherited.

## 4. Python

The Python that runs the proxy service and every user's `install-user.cmd`.

```powershell
uv python install 3.14 --install-dir "$Root\python" --no-bin --no-registry
& $Py --version
```

Check: `Python 3.14.` followed by the patch number.

## 5. Ollama

```powershell
Get-Verified 'https://github.com/ollama/ollama/releases/download/v0.40.14/ollama-windows-amd64.zip' `
    "$Stage\ollama-windows-amd64.zip" '65d68cade6cf6375f398b518224f8c8a15e062387f38cf477abfc848de7e7e29'
Expand-Archive "$Stage\ollama-windows-amd64.zip" -DestinationPath "$Root\ollama" -Force
& $Ollama --version
Test-Path "$Root\ollama\lib\ollama\llama-server.exe"
```

Check: `client version is 0.40.14` (a warning that no instance is running is expected), then `True`.

## 6. NSSM

```powershell
Get-Verified 'https://nssm.cc/ci/nssm-2.24-103-gdee49fc.zip' "$Stage\nssm.zip" 'dd65d65d805ce646148d7ba18a9fcd1a1e8402f9e3822981252a6544136aad22'
Expand-Archive "$Stage\nssm.zip" -DestinationPath "$Stage\nssm" -Force
Copy-Item "$Stage\nssm\nssm-2.24-103-gdee49fc\win64\nssm.exe" $Nssm
Assert-Sha256 $Nssm '2900f26d2ed74f4d5db77cbccbd4f2185fcce2625a1be724120984ac2418989b'
```

Check: every line starts with `ok`.

## 7. The private OpenCode and Claude Code binaries

```powershell
Get-Verified 'https://github.com/sst/opencode/releases/download/v1.18.34/opencode-windows-x64.zip' `
    "$Stage\opencode-windows-x64.zip" '8ec42ed1ad8db108052394b83ab69d0331398f761fbfff5fe50f91d65bdd3548'
Expand-Archive "$Stage\opencode-windows-x64.zip" -DestinationPath "$Stage\opencode" -Force
Assert-Sha256 "$Stage\opencode\opencode.exe" '5283c2cd5b4285855daa97e6f7d17bf48146227cdf2a940e79e0f2b7869fd06e'
Copy-Item "$Stage\opencode\opencode.exe" "$Root\bin\opencode.exe"

Get-Verified 'https://downloads.claude.ai/claude-code-releases/2.1.292/win32-x64/claude.exe' `
    "$Stage\claude.exe" 'eb95bb65955f8b1702e800815f9a2c0388a5de0f196c354c7ee1dd5cb9a2ba23'
Copy-Item "$Stage\claude.exe" "$Root\bin\claude.exe"

& "$Root\bin\opencode.exe" --version
& "$Root\bin\claude.exe" --version
```

Check: every line starts with `ok`, then `1.18.34` and `2.1.292 (Claude Code)`. `Copy-Item` writes new files, so they
take the ACL of `bin`; moving them there would keep the ACL of the staging folder.

## 8. The egress proxy files

```powershell
Copy-Item "$Clone\windows_server\machine\egress_proxy.py", "$Clone\windows_server\machine\egress-denylist.txt" "$Root\proxy\"
if (-not (Test-Path "$Root\proxy\egress.log")) { New-Item -ItemType File "$Root\proxy\egress.log" | Out-Null }
icacls "$Root\proxy\egress.log" /inheritance:r /grant:r '*S-1-5-18:F' '*S-1-5-32-544:F' '*S-1-5-19:M'
```

Check: `icacls "$Root\proxy\egress.log"` lists SYSTEM and Administrators `(F)` and LOCAL SERVICE `(M)`, nothing else.
The proxy writes every request to that log, next to itself; users cannot read it.

## 9. Ollama's server settings

The service runs with `USERPROFILE` set to `$Root\data\ollama`, so it reads its settings from there.

```powershell
New-Item -ItemType Directory -Force "$Root\data\ollama\.ollama" | Out-Null
[IO.File]::WriteAllText("$Root\data\ollama\.ollama\server.json", "{`n  `"disable_ollama_cloud`": true`n}`n")
Get-Content "$Root\data\ollama\.ollama\server.json"
```

## 10. The installer copy for the users

Users run `install-user.cmd` from here, on the Python of step 4. If you install with a private configuration (the
real `shell.confidential_roots`), copy it over `install.config.json` in the copy: every user's install reads it.

```powershell
robocopy "$Clone\windows_server" "$Root\installer\windows_server" /E /XD logs __pycache__ /NFL /NDL /NJH /NP
"robocopy exit code: $LASTEXITCODE"
robocopy "$Clone\shared" "$Root\installer\shared" envsetup.py envtypes.py /NFL /NDL /NJH /NP
"robocopy exit code: $LASTEXITCODE"
# Only with a private configuration:
# Copy-Item 'C:\path\to\private\install.config.json' "$Root\installer\windows_server\install.config.json"
```

Check: both exit codes are below 8 (1 means files were copied), and no summary shows `FAILED` files.

## 11. The two services

Ollama and the proxy run at boot as `NT AUTHORITY\LocalService`, and NSSM restarts them when they exit.

```powershell
& $Nssm install local-llm-ollama $Ollama
& $Nssm set local-llm-ollama AppParameters serve
& $Nssm set local-llm-ollama AppDirectory "$Root\data\ollama"
& $Nssm set local-llm-ollama AppEnvironmentExtra 'OLLAMA_HOST=127.0.0.1:11434' "OLLAMA_MODELS=$Root\data\ollama\models" `
    "USERPROFILE=$Root\data\ollama" 'OLLAMA_FLASH_ATTENTION=1' 'OLLAMA_VULKAN=0'
& $Nssm set local-llm-ollama AppStdout "$Root\logs\ollama.log"
& $Nssm set local-llm-ollama AppStderr "$Root\logs\ollama.log"
& $Nssm set local-llm-ollama DisplayName 'local-llm Ollama'

& $Nssm install local-llm-egress-proxy $Py
& $Nssm set local-llm-egress-proxy AppParameters "-I \`"$Root\proxy\egress_proxy.py\`" --port 8899"
& $Nssm set local-llm-egress-proxy AppDirectory "$Root\proxy"
& $Nssm set local-llm-egress-proxy AppStdout "$Root\logs\egress-proxy.log"
& $Nssm set local-llm-egress-proxy AppStderr "$Root\logs\egress-proxy.log"
& $Nssm set local-llm-egress-proxy DisplayName 'local-llm egress proxy'

foreach ($s in 'local-llm-ollama', 'local-llm-egress-proxy') {
    & $Nssm set $s ObjectName 'NT AUTHORITY\LocalService' '""'
    & $Nssm set $s Start SERVICE_AUTO_START
    & $Nssm set $s AppExit Default Restart
    & $Nssm start $s
}

$deadline = (Get-Date).AddSeconds(120)
do {
    Start-Sleep -Seconds 2
    try { $version = Invoke-RestMethod 'http://127.0.0.1:11434/api/version' -TimeoutSec 3 } catch { $version = $null }
} until ($version -or (Get-Date) -gt $deadline)
$version
```

Check: the last line shows `version` `0.40.14`. Then:

```powershell
Get-CimInstance Win32_Service -Filter "Name like 'local-llm-%'" | Format-Table Name, State, StartMode, StartName
Get-NetTCPConnection -LocalPort 11434, 8899 | Where-Object RemotePort -eq 0 | Format-Table LocalAddress, LocalPort
& $Nssm get local-llm-egress-proxy AppParameters
curl.exe -s -o NUL -I -x http://127.0.0.1:8899 https://api.openai.com -w '%{http_connect}\n'
curl.exe -s -o NUL -I -x http://127.0.0.1:8899 https://docs.python.org -w '%{http_connect} %{http_code}\n'
```

Expected:

- Both services `Running`, `Auto`, `NT AUTHORITY\LocalService`.
- Both ports listening on `127.0.0.1` only.
- The proxy's parameters with the script path in double quotes.
- `403` for the denied host, and `200 200` for the allowed one.

If a service does not start, read `$Root\logs\ollama.log` or `$Root\logs\egress-proxy.log`.

## 12. The models

The client runs here and the service downloads, so the Ollama service needs internet access for this step: the rule
of step 13 that blocks `ollama.exe` must not exist yet, or must be disabled for the pull.

```powershell
# Only when the rule of step 13 already exists:
# Disable-NetFirewallRule -DisplayName 'local-llm: ollama server direct outbound'
& $Ollama pull qwen3-coder:30b
& $Ollama create qwen3-coder-32k -f "$Clone\windows_server\machine\qwen3-coder-32k.Modelfile"
# Optional models (minimum_free_gb_with_optional):
# & $Ollama pull gpt-oss:20b
# & $Ollama create gpt-oss-64k -f "$Clone\windows_server\machine\gpt-oss-64k.Modelfile"
# Enable-NetFirewallRule -DisplayName 'local-llm: ollama server direct outbound'
& $Ollama list
```

Check: `ollama list` shows `qwen3-coder:30b` and `qwen3-coder-32k:latest`.

## 13. The firewall rules

Outbound block rules for the programs that must reach the internet only through the proxy, or not at all. One rule
set covers every user.

```powershell
$rules = [ordered]@{
    'local-llm: opencode direct outbound'      = "$Root\bin\opencode.exe"
    'local-llm: claude direct outbound'        = "$Root\bin\claude.exe"
    'local-llm: ollama runner direct outbound' = "$Root\ollama\lib\ollama\llama-server.exe"
    'local-llm: ollama server direct outbound' = $Ollama
}
foreach ($name in $rules.Keys) {
    if (-not (Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName $name -Direction Outbound -Action Block -Program $rules[$name] -Profile Any -Enabled True | Out-Null
    }
}
Get-NetFirewallRule -DisplayName 'local-llm:*' |
    Format-Table DisplayName, Enabled, Direction, Action, @{ n = 'Program'; e = { ($_ | Get-NetFirewallApplicationFilter).Program } }
```

Check: four rules, each `True`, `Outbound`, `Block`, with the program under `$Root`.

## 14. Each user

Each user, once, in their own session, from a console that is not elevated:

```bat
E:\projects\production\local-llm\installer\windows_server\install-user.cmd --dry-run
E:\projects\production\local-llm\installer\windows_server\install-user.cmd
```

Then a new console, so that the Path entry and the aliases apply. `opencode` or `claude` inside a confidential folder
starts the local profile; `opencode-local` and `claude-local` start it anywhere.

## 15. Clean up

```powershell
Remove-Item -Recurse -Force $Stage
```

## 16. Removing a manual install

First every user removes their own part, while `$Root\installer` still exists:

```bat
E:\projects\production\local-llm\installer\windows_server\uninstall-user.cmd --yes
```

Then, in an elevated console, after step 1:

```powershell
foreach ($s in 'local-llm-egress-proxy', 'local-llm-ollama') { sc.exe stop $s; Start-Sleep -Seconds 5; sc.exe delete $s }
'local-llm: opencode direct outbound', 'local-llm: claude direct outbound', 'local-llm: ollama runner direct outbound',
    'local-llm: ollama server direct outbound' | ForEach-Object { Remove-NetFirewallRule -DisplayName $_ -ErrorAction SilentlyContinue }
Remove-Item -Recurse -Force $Root
```

This deletes the models too. To keep them, move `$Root\data\ollama\models` elsewhere first.
