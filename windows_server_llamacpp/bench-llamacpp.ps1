<#
.SYNOPSIS
Compare llama.cpp with the running Ollama on this server, for the three local models.

.DESCRIPTION
Read-only towards both services: it starts no service and changes no setting. Two sections:

  sweep    llama-bench over each GGUF of <LlamaRoot>\models: prompt processing and generation speed for
           up to three thread counts (the cores of one NUMA node, all cores, all logical processors) and
           two micro-batch sizes, then, with more than one NUMA node, once more with --numa distribute.
           The fastest settings for the prompt size are the ones to give llama-server
           (manual-install.md, step 7).
  servers  The same chat request, about PromptTokens of real code plus a review instruction, sent to
           Ollama (127.0.0.1:11434) and to llama-server (127.0.0.1:LlamaPort), each model warmed up first,
           then measured twice. A random first line keeps any prompt cache from helping.

Run it from an elevated console: the model files are readable by administrators and the services only.
Results go to <LlamaRoot>\tmp\bench-<date and time>.csv and to the screen. Run it when nobody else uses
the models: it watches the processors for a few seconds first, and refuses to start while they are
busy, naming the busiest processes, unless -Force is given.

.EXAMPLE
& "$Clone\windows_server_llamacpp\bench-llamacpp.ps1" -Sections sweep -Models qwen3-coder-q4-64k
#>
[CmdletBinding()]
param(
    [string]$LlamaRoot = 'E:\projects\production\local-llm-llamacpp',
    [string]$OllamaRoot = 'E:\projects\production\local-llm',
    [ValidateSet('sweep', 'servers')]
    [string[]]$Sections = @('sweep', 'servers'),
    [string[]]$Models = @(),
    [int]$PromptTokens = 4096,
    [int]$OutputTokens = 128,
    [int]$LlamaPort = 11435,
    [int]$OllamaPort = 11434,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0

$config = Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot 'install.config.json') | ConvertFrom-Json
$known = @($config.models.PSObject.Properties | ForEach-Object { $_.Name })
if ($Models.Count -eq 0) { $Models = $known }
foreach ($m in $Models) {
    if ($known -notcontains $m) { throw "unknown model '$m'; the configuration has: $($known -join ', ')" }
}

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'run this from an elevated console: the model files are readable by administrators and the services only'
}
if (-not (Test-Path -LiteralPath $LlamaRoot)) { throw "$LlamaRoot does not exist: follow manual-install.md first" }

# ----------------------------------------------------------------------------- the machine

$processors = @(Get-CimInstance Win32_Processor)
$sockets = $processors.Count
$cores = ($processors | Measure-Object -Property NumberOfCores -Sum).Sum
$logical = ($processors | Measure-Object -Property NumberOfLogicalProcessors -Sum).Sum
$ramGb = [Math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB)
$numaNodes = @(Get-CimInstance Win32_PerfFormattedData_PerfOS_NUMANodeMemory -ErrorAction SilentlyContinue |
    Where-Object { $_.Name -ne '_Total' }).Count
if ($numaNodes -lt 1) { $numaNodes = [Math]::Max($sockets, 1) }   # the counter is missing: one node per socket
$perNode = [int][Math]::Max([Math]::Floor($cores / $numaNodes), 1)
'{0}; {1} socket(s), {2} cores, {3} logical processors, {4} NUMA node(s), {5} GB of RAM' -f `
    $processors[0].Name.Trim(), $sockets, $cores, $logical, $numaNodes, $ramGb

# Five samples a second apart, so that a short spike does not stop the run. The performance classes
# have the same names on every display language, unlike the Get-Counter paths.
$samples = 1..5 | ForEach-Object {
    if ($_ -gt 1) { Start-Sleep -Seconds 1 }
    (Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name = '_Total'").PercentProcessorTime
}
$load = [int]($samples | Measure-Object -Average).Average
if ($load -gt 20 -and -not $Force) {
    Get-CimInstance Win32_PerfFormattedData_PerfProc_Process | Out-Null   # a first reading can be all zeros
    Start-Sleep -Seconds 1
    $busiest = Get-CimInstance Win32_PerfFormattedData_PerfProc_Process |
        Where-Object { $_.Name -ne '_Total' -and $_.Name -ne 'Idle' } |
        Sort-Object PercentProcessorTime -Descending | Select-Object -First 5 |
        ForEach-Object { '{0} (pid {1}) {2}%' -f $_.Name, $_.IDProcess, [int]($_.PercentProcessorTime / $logical) }
    throw ("the processors are $load% busy, mostly: $($busiest -join ', '). " +
        'Run when nobody uses the models, or add -Force to measure anyway')
}

$results = New-Object System.Collections.Generic.List[object]
$started = Get-Date
$benchDatetimeLocalAsStr = $started.ToString('yyyyMMdd-HHmmss')
$tmp = Join-Path $LlamaRoot 'tmp'
New-Item -ItemType Directory -Force $tmp | Out-Null

function Get-Rounded($Value) {
    if ($null -eq $Value -or "$Value" -eq '') { return $null }
    [Math]::Round([double]$Value, 1)
}

function Add-Result([string]$Model, [string]$Server, [string]$Settings, [string]$Test, $PromptTps, $OutputTps) {
    $promptRounded = Get-Rounded $PromptTps
    $outputRounded = Get-Rounded $OutputTps
    $results.Add([pscustomobject]@{
            model      = $Model
            server     = $Server
            settings   = $Settings
            test       = $Test
            prompt_tps = $promptRounded
            output_tps = $outputRounded
        })
}

# ----------------------------------------------------------------------------- sweep: llama-bench

function Invoke-LlamaBench([string]$File, [string[]]$Arguments) {
    $out = Join-Path $tmp 'llama-bench.out.csv'
    $err = Join-Path $tmp 'llama-bench.err.txt'
    $exe = Join-Path $LlamaRoot 'llama\llama-bench.exe'
    $all = @('-m', "`"$File`"") + $Arguments + @('-o', 'csv')
    $p = Start-Process -FilePath $exe -ArgumentList $all -NoNewWindow -Wait -PassThru `
        -RedirectStandardOutput $out -RedirectStandardError $err
    if ($p.ExitCode -ne 0) {
        throw "llama-bench exited with code $($p.ExitCode) for ${File}: $(Get-Content -Raw $err)"
    }
    Import-Csv -LiteralPath $out
}

if ($Sections -contains 'sweep') {
    $threads = @($perNode, $cores, $logical) | Sort-Object -Unique
    foreach ($m in $Models) {
        $file = Join-Path $LlamaRoot ("models\" + $config.models.$m.file)
        if (-not (Test-Path -LiteralPath $file)) { Write-Warning "$m skipped: $file is missing"; continue }
        "sweep  $m"
        $common = @('-p', "512,$PromptTokens", '-n', "$OutputTokens", '-fa', 'on', '-r', '2')
        $runs = @(@{ label = ''; args = @('-t', ($threads -join ','), '-ub', '512,2048') })
        if ($numaNodes -gt 1) {
            $runs += @{ label = ' numa=distribute'; args = @('-t', "$cores", '-ub', '2048', '--numa', 'distribute') }
        }
        foreach ($run in $runs) {
            foreach ($row in (Invoke-LlamaBench $file ($common + $run.args))) {
                $test = if ([int]$row.n_prompt -gt 0) { "pp$($row.n_prompt)" } else { "tg$($row.n_gen)" }
                $settings = "t=$($row.n_threads) ub=$($row.n_ubatch)$($run.label)"
                if ($test -like 'pp*') { Add-Result $m 'llama-bench' $settings $test $row.avg_ts $null }
                else { Add-Result $m 'llama-bench' $settings $test $null $row.avg_ts }
            }
        }
    }
}

# ----------------------------------------------------------------------------- servers: the same request

function Test-Port([int]$Port) {
    $client = New-Object Net.Sockets.TcpClient
    try { $client.Connect('127.0.0.1', $Port); $true } catch { $false } finally { $client.Dispose() }
}

function Invoke-Json([string]$Url, $Body) {
    $json = $Body | ConvertTo-Json -Depth 6 -Compress
    Invoke-RestMethod -Uri $Url -Method Post -ContentType 'application/json' -TimeoutSec 3600 `
        -Body ([Text.Encoding]::UTF8.GetBytes($json))
}

function New-ReviewPrompt {
    # Real code from the Ollama variant's installer copy, repeated up to about PromptTokens tokens
    # (about 3.3 characters a token for Python), after a first line no cache has seen.
    $source = Join-Path $OllamaRoot 'installer\shared\envsetup.py'
    $code = Get-Content -Raw -LiteralPath $source
    $wanted = [int]($PromptTokens * 3.3)
    $text = $code
    while ($text.Length -lt $wanted) { $text += "`n" + $code }
    "Run $([guid]::NewGuid()). Review this Python code for coding style only. List the five most " +
    "important issues as file:line - problem - fix.`n`n" + $text.Substring(0, $wanted)
}

function Measure-Ollama([string]$Model, [string]$Prompt) {
    $body = @{
        model    = $Model
        messages = @(@{ role = 'user'; content = $Prompt })
        stream   = $false
        options  = @{ temperature = 0; num_predict = $OutputTokens }
    }
    $r = Invoke-Json "http://127.0.0.1:$OllamaPort/api/chat" $body
    @{ prompt = $r.prompt_eval_count / ($r.prompt_eval_duration / 1e9); output = $r.eval_count / ($r.eval_duration / 1e9) }
}

function Measure-LlamaServer([string]$Model, [string]$Prompt) {
    $body = @{
        model       = $Model
        messages    = @(@{ role = 'user'; content = $Prompt })
        stream      = $false
        temperature = 0
        max_tokens  = $OutputTokens
    }
    $r = Invoke-Json "http://127.0.0.1:$LlamaPort/v1/chat/completions" $body
    if (-not $r.PSObject.Properties['timings']) { throw 'llama-server sent no timings in its answer' }
    @{ prompt = $r.timings.prompt_per_second; output = $r.timings.predicted_per_second }
}

if ($Sections -contains 'servers') {
    $servers = @(
        @{ name = 'ollama'; port = $OllamaPort; measure = ${function:Measure-Ollama} },
        @{ name = 'llama-server'; port = $LlamaPort; measure = ${function:Measure-LlamaServer} }
    )
    foreach ($server in $servers) {
        if (-not (Test-Port $server.port)) {
            Write-Warning "$($server.name) skipped: nothing listens on 127.0.0.1:$($server.port)"
            continue
        }
        foreach ($m in $Models) {
            "servers  $($server.name)  $m"
            try {
                & $server.measure $m 'Say ok.' | Out-Null   # loads the model, if it is not loaded yet
                foreach ($i in 1, 2) {
                    $speed = & $server.measure $m (New-ReviewPrompt)
                    Add-Result $m $server.name "run $i" "chat pp~$PromptTokens tg$OutputTokens" $speed.prompt $speed.output
                }
            }
            catch {
                Write-Warning "$($server.name) $m skipped: $($_.Exception.Message)"
            }
        }
    }
}

# ----------------------------------------------------------------------------- report

$csv = Join-Path $tmp "bench-$benchDatetimeLocalAsStr.csv"
$results | Export-Csv -NoTypeInformation -Encoding UTF8 -LiteralPath $csv
$results | Format-Table model, server, settings, test, prompt_tps, output_tps -AutoSize | Out-String -Width 200

foreach ($m in $Models) {
    $best = $results | Where-Object { $_.model -eq $m -and $_.server -eq 'llama-bench' -and $_.test -eq "pp$PromptTokens" } |
        Sort-Object prompt_tps -Descending | Select-Object -First 1
    if ($best) { "fastest prompt processing for {0}: {1} ({2} tokens/s)" -f $m, $best.settings, $best.prompt_tps }
}
"results: $csv ({0:N0} minutes)" -f ((Get-Date) - $started).TotalMinutes
