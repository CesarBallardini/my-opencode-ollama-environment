# Manual install of the machine part on Windows Server

These steps do by hand what `windows_server_ollama\install-machine.cmd` does: the machine part of the installation,
done once per server from an elevated console. Each step is a PowerShell block to paste into that console,
followed by a check. The users then install their own part with `install-user.cmd`, as usual (step 14).

The order and the values are those of `windows_server_ollama/server_install.py` and `windows_server_ollama/install.config.json`.
`tests/test_docs.py` keeps the pins, names and paths below equal to the configuration: when a pin changes
there, it changes here too.

A manual install records nothing in the machine journal, so it is not seen by the programs:

- `uninstall-machine.cmd` has nothing to revert. Remove a manual install by hand (step 16).
- `install-machine.cmd` refuses to run over it: its preflight stops at directories under `machine_root` that its
  journal did not record. Remove the manual install first, or keep maintaining it by hand.

On the first target server, every user can rename the folders above the root, and no ACL inside the root can prevent
that: any user could take over the shared services, and so read other users' prompts and code. The administrator
accepted that risk on 2026-12-07. Section 17 explains it, and how to remove it.

## 0. Before you start

- Windows Server 2022 (build 20348) or later, 64-bit, with at least 48 GB of RAM: the largest model, the Q8 one,
  takes about 39 GB once loaded. Ollama loads one model at a time when two do not fit, so 48 GB is enough for all
  three.
- A fixed local drive `E:` with 90 GB free: the three models take 65 GB.
- Git for Windows and uv, installed with their own installers (the server has no winget).
- A clone of this repository outside `E:\projects\production\local-llm`, for example
  `C:\src\my-opencode-ollama-environment`.
- A console started with "Run as administrator": Windows PowerShell or PowerShell 7.

## 1. Session variables

Paste this first, and again whenever you open a new console. Change `$Clone` if the clone is elsewhere.

```powershell
# PowerShell 7 must pass quotes and empty arguments to nssm.exe as Windows PowerShell does.
$PSNativeCommandArgumentPassing = 'Legacy'
$ProgressPreference = 'SilentlyContinue'   # Expand-Archive is much faster without the progress bar
$ErrorActionPreference = 'Stop'

$Clone  = 'C:\src\my-opencode-ollama-environment'
$Root   = 'E:\projects\production\local-llm'
$Py     = "$Root\python\cpython-3.14-windows-x86_64-none\python.exe"
$Ollama = "$Root\ollama\ollama.exe"
$Nssm   = "$Root\nssm\nssm.exe"
$Curl   = "$env:SystemRoot\System32\curl.exe"   # Windows' own, never another curl.exe on PATH
$Stage  = "$Root\tmp"   # downloads and scratch files: under the root, never in your profile (created in step 3)

# Download a file and stop unless its SHA-256 is the pinned one. curl.exe fails when a transfer stops early, where
# Invoke-WebRequest left a 1.6 GB file at 82% without an error. Running the block again skips a file that is already
# complete, and resumes a partial one: the partial file is named after the pinned hash, so a file of another version
# is never resumed. The installer downloads with the same curl.exe options.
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
$os = Get-CimInstance Win32_OperatingSystem
'{0}, build {1}, ProductType {2}' -f $os.Caption, $os.BuildNumber, $os.ProductType
'64-bit: {0}' -f [Environment]::Is64BitOperatingSystem
'RAM: {0:N0} GB' -f ($os.TotalVisibleMemorySize / 1MB)
Get-Volume -DriveLetter E | Format-Table DriveType, FileSystem, @{ n = 'FreeGB'; e = { [int]($_.SizeRemaining / 1GB) } }
'Elevated: {0}' -f ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
Get-Command uv, git -ErrorAction SilentlyContinue | Format-Table Name, Source
'Root exists already: {0}' -f (Test-Path $Root)
if (Test-Path $Root) { Get-ChildItem -Force $Root | Format-Table Mode, LastWriteTime, Name }
# Every folder above the root, the drive included: renaming E:\projects needs only rights on E:\.
$parent = Split-Path $Root
while ($parent) { icacls $parent; $parent = Split-Path $parent }
Get-NetFirewallProfile -PolicyStore ActiveStore | Format-Table Name, Enabled, AllowLocalFirewallRules
Get-NetConnectionProfile | Format-Table InterfaceAlias, NetworkCategory
'github.com', 'objects.githubusercontent.com', 'ollama.com', 'registry.ollama.ai', 'downloads.claude.ai', 'nssm.cc' |
    ForEach-Object { '{0,-32} {1}' -f $_, (Test-NetConnection $_ -Port 443 -InformationLevel Quiet -WarningAction SilentlyContinue) }
```

Expected:

- ProductType 3 (a server) or 2 (a domain controller), and a build of at least 20348.
- `64-bit: True`, at least 48 GB of RAM, `DriveType` `Fixed`, and enough `FreeGB`.
- `Elevated: True`, and both commands found.
- `Root exists already: False`, or `True` with none of `ollama`, `nssm`, `python`, `bin`, `proxy`, `installer`,
  `data`, `logs` or `tmp` in the listing under it. If one of them is there, find out what put it there before going on:
  step 3 replaces its ACL, the later steps write into it, and step 16 deletes it.
- In each folder above the root, the drive included (`icacls`), only SYSTEM, Administrators, TrustedInstaller and
  `CREATOR OWNER` (on an `(IO)` entry) hold `(F)`, `(M)`, `(D)` or `(DC)`. Users may hold `(AD)`, which only lets
  them create folders. Anyone else holding one of those four can rename a folder on the way to the root and put a
  folder of their own where the services look for their programs. Section 17 explains the danger and the fix.
  Either fix it first, or go on only as a recorded decision to accept the risk, as on the first target server.
- `AllowLocalFirewallRules` `True` or `NotConfigured` on every profile. When it is `False`, Group Policy ignores
  local rules, and the rules of step 13 would do nothing: ask the domain administrators for an exception first.
- `Enabled` `True` on the profile of every network adapter: `DomainAuthenticated` uses the Domain profile,
  `Private` the Private one, `Public` the Public one. On a profile that is off, the rules of step 13 do not apply.
- Every host `True`.

## 3. Directories and their ACLs

Each directory gets an ACL of its own, by SID, so it holds whatever the folders above it allow. The root comes
first: only administrators may change it, so that no user can rename or replace a folder inside it; users and the
services may only list it. The program directories can be read by every user and by the services, and changed by
administrators only. `data` and `logs` are changed by the services (LocalService) and are not readable by users.
`tmp` holds the downloads and scratch files of these steps, for administrators only, and `data\tmp` is the Ollama
service's: nothing of the install is left in a profile.

```powershell
New-Item -ItemType Directory -Force $Root | Out-Null
icacls $Root /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-32-545:RX' '*S-1-5-19:RX'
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
New-Item -ItemType Directory -Force $Stage, "$Root\data\tmp" | Out-Null   # data\tmp inherits the ACL of data
icacls $Stage /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F'
```

Check: `icacls $Root` lists SYSTEM and Administrators with `(OI)(CI)(F)`, and Users and LOCAL SERVICE with `(RX)`,
nothing else. `icacls "$Root\bin"` lists `NT AUTHORITY\SYSTEM` and `BUILTIN\Administrators` with `(F)`, and `BUILTIN\Users`
and `NT AUTHORITY\LOCAL SERVICE` with `(RX)`. `icacls "$Root\data"` lists `NT AUTHORITY\LOCAL SERVICE` with `(M)`
and no `Users`. `icacls $Stage` lists SYSTEM and Administrators only. No entry shows `(I)` among its flags, which
would mean it is inherited; only `data\tmp` inherits, from `data`.

## 4. Python

The Python that runs the proxy service and every user's `install-user.cmd`.

```powershell
$env:UV_CACHE_DIR = "$Stage\uv-cache"   # uv's cache under the root, not in your profile
uv python install 3.14 --install-dir "$Root\python" --no-bin --no-registry
& $Py --version
```

Check: `Python 3.14.` followed by the patch number.

## 5. Ollama

```powershell
Get-Verified 'https://github.com/ollama/ollama/releases/download/v0.40.21/ollama-windows-amd64.zip' `
    "$Stage\ollama-windows-amd64.zip" 'fa72024c5efea1161a595d09838e045f2a100feb8ab0c01f4d5b3c9d92c64130'
Get-ChildItem -LiteralPath "$Root\ollama" | Remove-Item -Recurse -Force   # no file of an earlier version stays
Expand-Archive "$Stage\ollama-windows-amd64.zip" -DestinationPath "$Root\ollama" -Force
& $Ollama --version
Test-Path "$Root\ollama\lib\ollama\llama-server.exe"
```

Check: `client version is 0.40.21` (a warning that no instance is running is expected), then `True`.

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
Copy-Item "$Clone\windows_server_ollama\machine\egress_proxy.py", "$Clone\windows_server_ollama\machine\egress-denylist.txt" "$Root\proxy\"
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

Users run `install-user.cmd` from here, on the Python of step 4, with the configuration of the copy. Its
`shell.confidential_roots` lists every drive, `A:\` to `Z:\`, so every folder on the server is confidential and
`opencode` and `claude` always start the local profile. Only to narrow that list, copy a private configuration over
`install.config.json` in the copy: every user's install reads it.

```powershell
robocopy "$Clone\windows_server_ollama" "$Root\installer\windows_server_ollama" /E /XD logs __pycache__ /NFL /NDL /NJH /NP
"robocopy exit code: $LASTEXITCODE"
robocopy "$Clone\shared" "$Root\installer\shared" envsetup.py envtypes.py /NFL /NDL /NJH /NP
"robocopy exit code: $LASTEXITCODE"
# Only with a private configuration:
# Copy-Item 'C:\path\to\private\install.config.json' "$Root\installer\windows_server_ollama\install.config.json"
```

Check: both exit codes are below 8 (1 means files were copied), and no summary shows `FAILED` files.

## 11. The two services

Ollama and the proxy run at boot as `NT AUTHORITY\LocalService`, and NSSM restarts them when they exit.

```powershell
& $Nssm install local-llm-ollama $Ollama
& $Nssm set local-llm-ollama AppParameters serve
& $Nssm set local-llm-ollama AppDirectory "$Root\data\ollama"
& $Nssm set local-llm-ollama AppEnvironmentExtra 'OLLAMA_HOST=127.0.0.1:11434' "OLLAMA_MODELS=$Root\data\ollama\models" `
    "USERPROFILE=$Root\data\ollama" "TEMP=$Root\data\tmp" "TMP=$Root\data\tmp" 'OLLAMA_FLASH_ATTENTION=1' 'OLLAMA_VULKAN=0'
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

Check: the last line shows `version` `0.40.21`. Then:

```powershell
Get-CimInstance Win32_Service -Filter "Name like 'local-llm-%'" | Format-Table Name, State, StartMode, StartName
Get-NetTCPConnection -LocalPort 11434, 8899 | Where-Object RemotePort -eq 0 | Format-Table LocalAddress, LocalPort
& $Nssm get local-llm-egress-proxy AppParameters
& $Curl -s -o NUL -I -x http://127.0.0.1:8899 https://api.openai.com -w '%{http_connect}\n'
& $Curl -s -o NUL -I -x http://127.0.0.1:8899 https://docs.python.org -w '%{http_connect} %{http_code}\n'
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
& $Ollama pull qwen3-coder:30b-a3b-q8_0
& $Ollama pull qwen3-coder:30b-a3b-q4_K_M
& $Ollama pull gpt-oss:20b
& $Ollama create qwen3-coder-q8-64k -f "$Clone\windows_server_ollama\machine\qwen3-coder-q8-64k.Modelfile"
& $Ollama create qwen3-coder-q4-64k -f "$Clone\windows_server_ollama\machine\qwen3-coder-q4-64k.Modelfile"
& $Ollama create gpt-oss-64k -f "$Clone\windows_server_ollama\machine\gpt-oss-64k.Modelfile"
# Enable-NetFirewallRule -DisplayName 'local-llm: ollama server direct outbound'
& $Ollama list
```

Check: `ollama list` shows the three pulled models, `qwen3-coder:30b-a3b-q8_0` (32 GB),
`qwen3-coder:30b-a3b-q4_K_M` (19 GB) and `gpt-oss:20b` (14 GB), and the three created ones,
`qwen3-coder-q8-64k:latest`, `qwen3-coder-q4-64k:latest` and `gpt-oss-64k:latest`.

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
E:\projects\production\local-llm\installer\windows_server_ollama\install-user.cmd --dry-run
E:\projects\production\local-llm\installer\windows_server_ollama\install-user.cmd
```

Then a new console, so that the Path entry and the aliases apply. `opencode` and `claude` start the local profile in
any folder, since every folder is confidential (step 10). `opencode-local` and `claude-local` start it too; they
are in `%USERPROFILE%\local-llm`, not in `bin`. OpenCode offers the three models of step 12 (`/models`) and starts on
`qwen3-coder-q8-64k`. For Claude Code, set `LOCAL_LLM_MODEL` first, for example `set LOCAL_LLM_MODEL=gpt-oss-64k`.

## 15. Clean up

```powershell
Get-ChildItem -LiteralPath $Stage -Force | Remove-Item -Recurse -Force
Remove-Item Env:UV_CACHE_DIR -ErrorAction SilentlyContinue
Test-Path "$env:USERPROFILE\.ollama"
```

Check: `False`, so nothing of Ollama is in your profile. `True` means the `ollama` client created that folder, unless
you had an Ollama of your own before: then remove it with `Remove-Item -Recurse -Force "$env:USERPROFILE\.ollama"`.

## 16. Removing a manual install

First every user removes their own part, while `$Root\installer` still exists:

```bat
E:\projects\production\local-llm\installer\windows_server_ollama\uninstall-user.cmd --yes
```

Then, in an elevated console, after step 1:

```powershell
foreach ($s in 'local-llm-egress-proxy', 'local-llm-ollama') { sc.exe stop $s; Start-Sleep -Seconds 5; sc.exe delete $s }
'local-llm: opencode direct outbound', 'local-llm: claude direct outbound', 'local-llm: ollama runner direct outbound',
    'local-llm: ollama server direct outbound' | ForEach-Object { Remove-NetFirewallRule -DisplayName $_ -ErrorAction SilentlyContinue }
foreach ($d in 'ollama', 'nssm', 'python', 'bin', 'proxy', 'installer', 'data', 'logs', 'tmp') {
    if (Test-Path "$Root\$d") { Remove-Item -Recurse -Force "$Root\$d" }
}
if (-not (Get-ChildItem -Force $Root)) { Remove-Item $Root }
# A root that existed before the install, and still holds something else, gets its inherited ACL back.
if (Test-Path $Root) { icacls $Root /reset }
```

This deletes only the folders of step 3, the models included: to keep the models, move
`$Root\data\ollama\models` elsewhere first. `$Root` itself goes only when nothing else is left in it, so whatever was
there before the install stays.

## 17. Known risk: the folders above the root

### The decision

On the first target server, on 2026-12-07, the administrator accepted this risk: `E:\projects` and
`E:\projects\production` were left as they were, and the install went on. This section records what that means,
and how to remove the risk later. Read it again before installing on another server.

### What the folders allow

As `icacls` showed in step 2 on 2026-12-07:

| Folder | Entries | Where they come from |
|---|---|---|
| `E:\projects` and `E:\projects\production` | SYSTEM and Administrators `(OI)(CI)(F)`; `BUILTIN\Users` `(OI)(CI)(F)`; `CREATOR OWNER` `(OI)(CI)(IO)(F)`; an account that Windows can no longer name, `(F)` on the folder itself | inherited, `(I)`: from `E:\` |
| `E:\projects\production\local-llm`, before step 3 | the same | inherited |
| `E:\projects\production\local-llm`, after step 3 | SYSTEM and Administrators `(OI)(CI)(F)`; Users and LOCAL SERVICE `(RX)` | its own |

Full control, `(F)`, on a folder lets a user:

- delete or rename anything inside it (delete child, `DC`), whatever the ACL of that thing says;
- delete or rename the folder itself (`D`);
- change its ACL (`WDAC`) and take its ownership (`WO`). A deny entry added later can therefore be removed by the
  same users it is meant to stop.

The account that Windows can no longer name got its `(F)` through `CREATOR OWNER`: it created those folders. It is
a deleted account, or one whose name the domain could not return. If it still exists, it has the same power.

### The danger

Step 3 protects what is inside the root: no user can change, rename or replace `ollama`, `python`, `proxy`, `bin`
or the other folders through the root. It cannot protect the root's own name, or the folders above it. Any user who
signs in can rename `E:\projects\production`, `E:\projects` or the root itself, and build the same path again with
programs of their own. The services keep their configured paths, so at their next start:

- the Ollama service runs that user's `ollama.exe`, and receives every user's prompts, with the code and the
  documents they put in them;
- the proxy service runs that user's `egress_proxy.py`, sees every user's web traffic, and can send anything out:
  the firewall rules of step 13 block `ollama.exe`, `llama-server.exe`, `opencode.exe` and `claude.exe` by path,
  not Python;
- every user's `opencode` and `claude` start that user's binaries from `bin`.

Windows may refuse the rename while a service holds files open under the folder. It succeeds while the services are
stopped: during an update, after a restart by an administrator, after a failure. Both services run as LocalService,
so the takeover gives no administrator rights. It gives what the risk accepted here says: one user can read other
users' prompts and code.

Larger than this install: if `E:\` itself gives Users the same rights, every program on `E:` that an administrator
runs (a Git or a uv installed on `E:`, for example) can be replaced by any user. The next administrator who runs
it then runs that user's code with administrator rights. Check those programs with `icacls`, and fix that first.

### How to check

```powershell
$parent = Split-Path $Root
while ($parent) { icacls $parent; $parent = Split-Path $parent }
icacls $Root
```

The risk is gone when no folder above the root, the drive included, gives `(F)`, `(M)`, `(D)`, `(DC)`, `(WDAC)` or
`(WO)` to anyone but SYSTEM, Administrators, TrustedInstaller, and `CREATOR OWNER` on an `(IO)` entry.

### How to fix it later

Changing these ACLs takes away write access that people may be using, and Windows applies each change to every file
below the folder, which takes a long time on a large tree. Before you start:

- agree on it with the owner of the drive and with whoever writes under `E:\projects`;
- list who needs to write where;
- try the commands on a test folder.

None of these commands has been run on the server yet.

1. Give `E:\projects` an ACL of its own, in which Users can read and nothing more:

   ```powershell
   icacls E:\projects /inheritance:d                      # keep the inherited entries, now as its own
   icacls E:\projects /remove:g '*S-1-5-32-545'           # take away Users' full control
   icacls E:\projects /grant '*S-1-5-32-545:(OI)(CI)RX'   # Users may read, here and below
   ```

2. Give write access back only where it is needed. Never on `E:\projects` itself, `E:\projects\production` or the
   root:

   ```powershell
   icacls 'E:\projects\<folder>' /grant '<group or user>:(OI)(CI)M'
   ```

3. Look at `icacls E:\`. Users must not hold `(F)`, `(M)`, `(DC)`, `(WDAC)` or `(WO)` on the drive itself, or they
   can still rename `E:\projects`. If they do, let them only read and create folders on the drive itself, and keep
   what the other folders of the drive inherit from it:

   ```powershell
   icacls E:\ /remove:g '*S-1-5-32-545'
   icacls E:\ /grant '*S-1-5-32-545:RX' '*S-1-5-32-545:(AD)' '*S-1-5-32-545:(OI)(CI)(IO)F'
   ```

   Run the two lines together at a quiet time: between them, every folder of the drive loses Users' inherited
   entries, and the second line gives them back.

4. Once it is confirmed that the account Windows cannot name is gone, remove its entry from both folders, using the
   SID that `icacls` shows: `icacls E:\projects /remove:g '*<SID>'`, and the same for `E:\projects\production`.

5. Run "How to check" again.

## 18. Updating an install

After the repository changes (new models, new templates, a new configuration), in the elevated console of step 1:

```powershell
git -C $Clone pull
git -C $Clone log --oneline -1
```

Then:

1. Step 10 again, after emptying the copy, so that no file the repository dropped stays behind:
   `Get-ChildItem -LiteralPath "$Root\installer" | Remove-Item -Recurse -Force`, then the two `robocopy` lines.
   A copy made before the repository folder was renamed sits in `installer\windows_server`; emptying the folder
   removes it, and the users' path becomes `installer\windows_server_ollama\install-user.cmd`.
2. Step 12 again. A model already pulled is only checked, and `ollama create` of an existing name rebuilds it from
   its Modelfile, so the whole block is safe to repeat. Mind the disk: step 0 lists the space the models need.
3. Each user, without elevation, from a new console:

   ```bat
   E:\projects\production\local-llm\installer\windows_server_ollama\install-user.cmd --update-templates --dry-run
   E:\projects\production\local-llm\installer\windows_server_ollama\install-user.cmd --update-templates
   ```

   `--update-templates` replaces the user's copies that differ from the new ones, `opencode.json` with the models
   included, and writes `confidential-roots.txt` from the configuration again; any change the user made to those
   files is lost. The run ends with the checks, which should show no FAIL.
