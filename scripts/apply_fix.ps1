# Local-Wrapper-Contract: Apply-Fix
# Local-Wrapper-Contract-Version: 4

param(
    [switch]$ApplyOnly,
    [switch]$Run,
    [string]$ExpectedSha256 = "",
    [string]$ExpectedBundleSha256 = "",
    [ValidateNotNullOrEmpty()]
    [string]$RunProfile = "Default"
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$ProjectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$ProjectName = Split-Path -Leaf $ProjectRoot
$PatchPath = Join-Path $ProjectRoot "fix.patch"
$RunScript = Join-Path $PSScriptRoot "run.ps1"
$GlobalRunner = "D:\Code\My_Project\Coding_Rule\scripts\engines\APPLY_PATCH.ps1"
$LogRoot = "D:\AI_Logs"
$LogPath = Join-Path $LogRoot ("{0}.log" -f $ProjectName)
$Utf8 = [System.Text.UTF8Encoding]::new($false)

if ([string]::IsNullOrWhiteSpace($RunProfile)) { throw "RUN_PROFILE_INVALID: empty" }
$IsBundle = -not [string]::IsNullOrWhiteSpace($ExpectedBundleSha256)
if ($IsBundle -and -not [string]::IsNullOrWhiteSpace($ExpectedSha256)) {
    throw 'BUNDLE_SINGLE_PATCH_MODE_CONFLICT'
}
if ($ApplyOnly -and $Run) { throw "APPLY_MODE_CONFLICT: choose default verified behavior or -ApplyOnly, not both." }
if ($ApplyOnly -and $RunProfile -ne "Default") { throw "APPLY_MODE_CONFLICT: -RunProfile requires verification and cannot be combined with -ApplyOnly." }
$DoRun = -not $ApplyOnly

New-Item -ItemType Directory -Path $LogRoot -Force | Out-Null

$Header = @(
    "=== AI PATCH RUN ===",
    "Project : $ProjectName",
    "Root    : $ProjectRoot",
    "Time    : $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz')",
    "Patch   : $PatchPath",
    "ExpectedSHA256 : $ExpectedSha256",
    "Run     : $DoRun",
    "RunProfile : $RunProfile",
    ""
)
[System.IO.File]::WriteAllText($LogPath, ($Header -join [Environment]::NewLine), $Utf8)

function Add-LogText {
    param([string]$Text)
    if ([string]::IsNullOrEmpty($Text)) { return }
    [System.IO.File]::AppendAllText($LogPath, $Text + [Environment]::NewLine, $Utf8)
}

# Stable-Marker: SINGLE_LINE_STAGE_PROGRESS_V1
$script:PatchProgressVisible = $false
$script:PatchProgressWidth = 0
function Write-PatchStageProgress {
    param([string]$Text)
    try {
        if (-not [Console]::IsOutputRedirected) {
            $Width = [Console]::WindowWidth - 1
            if ($Width -gt 18) {
                if ($Text.Length -gt $Width) { $Text = $Text.Substring(0, $Width) }
                $Fill = [Math]::Max(0, $script:PatchProgressWidth - $Text.Length)
                [Console]::Write("`r" + $Text + (' ' * $Fill))
                $script:PatchProgressWidth = $Text.Length
                $script:PatchProgressVisible = $true
                return
            }
        }
    }
    catch { }
    Write-Host $Text
}
function Clear-PatchStageProgress {
    if ($script:PatchProgressVisible) {
        try { [Console]::Write("`r" + (' ' * $script:PatchProgressWidth) + "`r") } catch { }
        $script:PatchProgressVisible = $false
        $script:PatchProgressWidth = 0
    }
}

$script:LogPathAlreadyPrinted = $false
function Write-FinalLogPath {
    if ($script:LogPathAlreadyPrinted) { return }
    $script:LogPathAlreadyPrinted = $true
    Write-Host ('[LOG] {0}' -f $LogPath) -ForegroundColor Cyan
}

function Get-PowerShellHostPath {
    if ($PSVersionTable.PSEdition -eq "Core") { return (Join-Path $PSHOME "pwsh.exe") }
    return (Join-Path $PSHOME "powershell.exe")
}

function Fail-Run {
    param([string]$Label, [string]$Detail = "")
    $Line = if ([string]::IsNullOrWhiteSpace($Detail)) { "[FAIL] $Label" } else { "[FAIL] $Label :: $Detail" }
    Add-LogText $Line
    Clear-PatchStageProgress
    Write-Host ("[FAIL] STAGES 1/1 | PASS=0 FAIL=1 | {0}" -f $Label) -ForegroundColor Red
    Write-FinalLogPath
    exit 1
}

# Stable-Marker: GLOBAL_APPLY_INTAKE_LIFECYCLE_V1
# Forward only lifecycle events; the canonical shared engine owns all receipts.
function Invoke-SharedIntake {
    param(
        [Parameter(Mandatory=$true)][string]$Action,
        [string]$MemberHash = '',
        [string]$Failure = ''
    )
    $Hash = if ([string]::IsNullOrWhiteSpace($MemberHash)) {
        if ($IsBundle) { $ExpectedBundleSha256 } else { $ExpectedSha256 }
    } else { $MemberHash }
    if ([string]::IsNullOrWhiteSpace($Hash)) { return }
    $Shell = Get-PowerShellHostPath
    $Arguments = @('-NoProfile','-ExecutionPolicy','Bypass','-File',$GlobalRunner,$ProjectRoot,
        '-IntakeAction',$Action,'-ExternalDocsRoot',(Join-Path 'D:\Obsidian' ([regex]::Replace($ProjectName.Replace('_',' ').Trim(),'\s+',' '))))
    if ([string]::IsNullOrWhiteSpace($MemberHash) -and $IsBundle) {
        $Arguments += @('-ExpectedBundleSha256',$Hash)
    } else { $Arguments += @('-ExpectedSha256',$Hash) }
    if ($Action -ceq 'RegisterMember') { $Arguments += @('-ParentBundleSha256',$ExpectedBundleSha256) }
    if ($Action -ceq 'Retain' -and -not [string]::IsNullOrWhiteSpace($Failure)) {
        $Arguments += @('-FailureState',$Failure)
    }
    if ($Action -ceq 'Verified') { $Arguments += @('-VerificationLog',$LogPath) }
    $CaptureFile = Join-Path ([IO.Path]::GetTempPath()) ('AI_INTAKE_' + [guid]::NewGuid().ToString('N') + '.log')
    try {
        & $Shell @Arguments *> $CaptureFile
        $Code = $LASTEXITCODE
        if (Test-Path -LiteralPath $CaptureFile -PathType Leaf) {
            $Lines = [IO.File]::ReadAllText($CaptureFile)
            if ($Lines.Trim()) { Add-LogText $Lines.TrimEnd() }
        }
        if ($Code -ne 0) { throw ('INTAKE_ACTION_FAILED: ' + $Action + ' ExitCode=' + $Code) }
    } finally {
        if (Test-Path -LiteralPath $CaptureFile -PathType Leaf) {
            Remove-Item -LiteralPath $CaptureFile -Force -ErrorAction SilentlyContinue
        }
    }
}

function Try-SharedIntake {
    param([string]$Action,[string]$Failure = '')
    try { Invoke-SharedIntake -Action $Action -Failure $Failure }
    catch { Add-LogText ('[WARN] INTAKE_' + $Action + ': ' + $_.Exception.Message) }
}

if ([string]::IsNullOrWhiteSpace($ExpectedSha256)) {
    if (-not $IsBundle -and -not (Test-Path -LiteralPath $PatchPath -PathType Leaf)) { Fail-Run -Label "PATCH_NOT_FOUND" -Detail $PatchPath }
    if (-not $IsBundle -and (Get-Item -LiteralPath $PatchPath).Length -le 0) { Fail-Run -Label "PATCH_NOT_READY" -Detail $PatchPath }
}
if (-not (Test-Path -LiteralPath $GlobalRunner -PathType Leaf)) { Fail-Run -Label "GLOBAL_PATCH_RUNNER_NOT_FOUND" -Detail $GlobalRunner }
if ($DoRun -and -not (Test-Path -LiteralPath $RunScript -PathType Leaf)) { Fail-Run -Label "RUN_SCRIPT_NOT_FOUND" -Detail $RunScript }

$PatchStageTotal = 1
Add-LogText ("[RUN] Project={0} | Profile={1} | Action=Patch" -f $ProjectName, $RunProfile)
Write-PatchStageProgress ("[STAGE] 0/{0} | PASS=0 FAIL=0 | Apply patch" -f $PatchStageTotal)
$Capture = Join-Path ([System.IO.Path]::GetTempPath()) ("AI_PATCH_{0}.log" -f [Guid]::NewGuid().ToString("N"))
$HostPath = Get-PowerShellHostPath
$PatchArguments = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $GlobalRunner, $ProjectRoot)
if (-not [string]::IsNullOrWhiteSpace($ExpectedSha256)) { $PatchArguments += @("-ExpectedSha256", $ExpectedSha256) }
if ($IsBundle) { $PatchArguments += @('-ExpectedBundleSha256', $ExpectedBundleSha256) }
# The canonical engine independently validates the project/Obsidian identity.
$DocFolder = [regex]::Replace($ProjectName.Replace('_',' ').Trim(), '\s+', ' ')
$PatchArguments += @('-ExternalDocsRoot', (Join-Path 'D:\Obsidian' $DocFolder))
try {
    & $HostPath @PatchArguments *> $Capture
    $PatchCode = $LASTEXITCODE
    $PatchBody = if (Test-Path -LiteralPath $Capture) { [System.IO.File]::ReadAllText($Capture) } else { "" }
    Add-LogText ($PatchBody.TrimEnd())
    if ($PatchCode -ne 0) {
        Add-LogText ("[FAIL] PATCH ExitCode={0}" -f $PatchCode)
        Try-SharedIntake -Action 'Retain' -Failure 'FAILED_RETAINED'
        Clear-PatchStageProgress
        Write-Host ("[FAIL] STAGES 1/{0} | PASS=0 FAIL=1 | Patch" -f $PatchStageTotal) -ForegroundColor Red
        Write-FinalLogPath
        exit $PatchCode
    }
}
catch {
    Add-LogText ("[FAIL] PATCH_INVOCATION :: {0}" -f $_.Exception.Message)
    Try-SharedIntake -Action 'Retain' -Failure 'FAILED_RETAINED'
    Clear-PatchStageProgress
    Write-Host "[FAIL] STAGES 1/1 | PASS=0 FAIL=1 | Patch invocation" -ForegroundColor Red
    Write-FinalLogPath
    exit 1
}
finally {
    Remove-Item -LiteralPath $Capture -Force -ErrorAction SilentlyContinue
}

Try-SharedIntake -Action 'Delivered'
Add-LogText "[PASS] PATCH_DELIVERY_PASS"
Clear-PatchStageProgress
if (-not $DoRun) {
    Add-LogText "[STAGE_SUMMARY] Profile=ApplyOnly | Batch=Patch | Total=1 | Passed=1 | Failed=0 | Blocked=0"
    Write-Host "[PASS] STAGES 1/1 | PASS=1 FAIL=0" -ForegroundColor Green
    exit 0
}

$RunArguments = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $RunScript, "-Profile", $RunProfile, "-AppendLog")
# Backward-compatible: only current runners declaring StageOffset receive it.
try {
    $RunCommand = Get-Command -Name $RunScript -ErrorAction Stop
    if ($RunCommand.Parameters.ContainsKey('StageOffset')) { $RunArguments += @('-StageOffset', '1') }
    & $HostPath @RunArguments
    $RunCode = $LASTEXITCODE
}
catch {
    Add-LogText ("[FAIL] PROJECT_VERIFY_INVOCATION :: {0}" -f $_.Exception.Message)
    Try-SharedIntake -Action 'Retain' -Failure 'FAILED_RETAINED'
    Write-Host "[FAIL] STAGES 2/2 | PASS=1 FAIL=1 | Verify invocation" -ForegroundColor Red
    Write-FinalLogPath
    exit 1
}
if ($RunCode -ne 0) {
    Add-LogText ("[FAIL] PROJECT_VERIFY ExitCode={0} Profile={1}" -f $RunCode, $RunProfile)
    Try-SharedIntake -Action 'Retain' -Failure 'FAILED_RETAINED'
    # The owning runner already wrote the terminal TESTS / STAGES outcome.
    Write-FinalLogPath
    exit $RunCode
}

Try-SharedIntake -Action 'Verified'
$FixPass = "[PASS] FIX_PASS | Profile={0}" -f $RunProfile
Add-LogText $FixPass
