# Stable-Marker: RUN_PROFILE_CONTRACT_V1
# Stable-Marker: RUN_PROFILE_CURRENT_STATE_V1
# Stable-Marker: RUN_LIVENESS_V1
# Stable-Marker: TEST_GATE_RELEVANCE_V1
# Stable-Marker: INDEPENDENT_TEST_AGGREGATION_V1
# Stable-Marker: SINGLE_LINE_TEST_PROGRESS_V1
# Stable-Marker: BEHAVIOR_TEST_LAYERS_V1
# Stable-Marker: SCRIPT_SURFACE_CURRENT_STATE_V1
# Stable-Marker: RUNTIME_VERIFICATION_HANDOFF_V1
# Copy this scaffold to <ProjectRoot>\scripts\run.ps1, then replace RUN_NOT_CONFIGURED
# with project-native stages backed by current evidence. Expand ValidateSet only with
# current supported capability/environment profiles. Retire dead profiles/stages/tests
# instead of preserving them for history; Git already owns history.

param(
    [ValidateSet("Default", "LiveURLs", "ReviewSamples", "ReviewEvaluation", "ReviewUI")]
    [string]$Profile = "Default",
    [switch]$AppendLog,
    [ValidateRange(0, 1)][int]$StageOffset = 0
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

# Stable-Marker: MASTER_ACCEPTANCE_GATE_V1
# Ordinary managed projects expose exactly these three script entrypoints.
# For a justified specialized build tool, declare its current filename here
# AND record ownership/callers/retirement in current architecture or optional docs/CODEBASE_MAP.md.
$DeclaredSpecializedScripts = @()
function Assert-ManagedScriptSurface {
    $Allowed = @('apply_fix.ps1', 'collect_context.ps1', 'run.ps1') + @($DeclaredSpecializedScripts)
    $Found = @(Get-ChildItem -LiteralPath $PSScriptRoot -File -Filter '*.ps1' | ForEach-Object { $_.Name })
    $Missing = @(@('apply_fix.ps1', 'collect_context.ps1', 'run.ps1') | Where-Object { $_ -notin $Found })
    $Unexpected = @($Found | Where-Object { $_ -notin $Allowed })
    if ($Missing.Count -gt 0 -or $Unexpected.Count -gt 0) {
        throw ('MANAGED_SCRIPT_SURFACE_INVALID: Missing={0}; Unexpected={1}' -f ($Missing -join ','), ($Unexpected -join ','))
    }
}

$ProjectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$ProjectName = Split-Path -Leaf $ProjectRoot
$LogRoot = "D:\AI_Logs"
$LogPath = Join-Path $LogRoot ("{0}.log" -f $ProjectName)
$Utf8 = [System.Text.UTF8Encoding]::new($false)

New-Item -ItemType Directory -Path $LogRoot -Force | Out-Null
if (-not $AppendLog) {
    [System.IO.File]::WriteAllText(
        $LogPath,
        ("=== AI VERIFY RUN ==={0}Project : {1}{0}Root    : {2}{0}Time    : {3}{0}Profile : {4}{0}{0}" -f [Environment]::NewLine, $ProjectName, $ProjectRoot, (Get-Date -Format 'yyyy-MM-dd HH:mm:ss zzz'), $Profile),
        $Utf8
    )
}

function Write-Evidence {
    param([string]$Message, [ConsoleColor]$Color = [ConsoleColor]::Gray, [switch]$LogOnly)
    [System.IO.File]::AppendAllText($LogPath, $Message + [Environment]::NewLine, $Utf8)
    if (-not $LogOnly) { Write-Host $Message -ForegroundColor $Color }
}

# Stable-Marker: SINGLE_LINE_STAGE_PROGRESS_V1
# Stable-Marker: SINGLE_LOG_LINE_V1
$script:StageBatchStarted = $false
$script:StageBatchReported = $false
$script:StagePlanned = 0
$script:StagePassed = 0
$script:StageFailed = 0

function Write-RequiredStageProgress {
    param([string]$Current = 'running')
    $Done = $script:StagePassed + $script:StageFailed
    $Line = ('{0}/{1} | PASS={2} FAIL={3} | {4}' -f $Done, $script:StagePlanned, $script:StagePassed, $script:StageFailed, $Current)
    Write-Progress -Id 0 -Activity 'STAGES' -Status $Line -PercentComplete ([int][Math]::Floor(100 * $Done / $script:StagePlanned))
}

function Clear-RequiredStageProgress {
    Write-Progress -Id 0 -Activity 'STAGES' -Completed
}

function Start-RequiredStageBatch {
    param([Parameter(Mandatory=$true)][ValidateRange(1,2147483647)][int]$Total)
    if ($script:StageBatchStarted) { throw 'STAGE_BATCH_ALREADY_STARTED' }
    $script:StageBatchStarted = $true
    $script:StagePlanned = $Total + $StageOffset
    $script:StagePassed = $StageOffset
    Write-RequiredStageProgress -Current 'starting'
}

function Invoke-RequiredStage {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][scriptblock]$Action
    )
    if (-not $script:StageBatchStarted) { throw 'STAGE_BATCH_PLAN_REQUIRED' }
    $Started = Get-Date
    Write-Evidence ("[STAGE] {0}" -f $Name) Cyan -LogOnly
    Write-RequiredStageProgress -Current $Name
    try {
        # A stage is Required and dependent. Never start subsequent stages after failure.
        & $Action
        $script:StagePassed++
        Write-Evidence ("[PASS] STAGE {0} | {1:c}" -f $Name, ((Get-Date)-$Started)) Green -LogOnly
        Write-RequiredStageProgress -Current $Name
    }
    catch {
        $script:StageFailed++
        Write-Evidence ("[STAGE_FAIL] Name={0} | Message={1}" -f $Name, $_.Exception.Message) Red -LogOnly
        Write-RequiredStageProgress -Current $Name
        throw
    }
}

function Complete-RequiredStages {
    if (-not $script:StageBatchStarted) { throw 'STAGE_BATCH_PLAN_REQUIRED' }
    $Done = $script:StagePassed + $script:StageFailed
    $Blocked = [Math]::Max(0, $script:StagePlanned - $Done)
    Clear-RequiredStageProgress
    Write-Evidence ("[STAGE_SUMMARY] Profile={0} | Batch=RequiredStages | Total={1} | Passed={2} | Failed={3} | Blocked={4}" -f $Profile, $script:StagePlanned, $script:StagePassed, $script:StageFailed, $Blocked) Cyan -LogOnly
    $Outcome = if ($Blocked -eq 0 -and $script:StageFailed -eq 0) { 'PASS' } else { 'FAIL' }
    $Color = if ($Outcome -eq 'PASS') { [ConsoleColor]::Green } else { [ConsoleColor]::Red }
    Write-Host ("[{0}] STAGES {1}/{2} | PASS={3} FAIL={4}" -f $Outcome, $Done, $script:StagePlanned, $script:StagePassed, $script:StageFailed) -ForegroundColor $Color
    $script:StageBatchReported = $true
    if ($Outcome -eq 'FAIL') { throw 'REQUIRED_STAGE_BATCH_FAILED' }
}

# The private native unittest result adapter discovers all cases once and
# reports native results, not a guessed count or verbose per-case transcript.
function Invoke-OfflineUcTests {
    param([Parameter(Mandatory=$true)][string]$PythonPath)
    $Info = [System.Diagnostics.ProcessStartInfo]::new()
    $Info.FileName = $PythonPath
    $Info.Arguments = ('-u "{0}"' -f (Join-Path $ProjectRoot 'tests\_suite_results.py'))
    $Info.WorkingDirectory = $ProjectRoot
    $Info.UseShellExecute = $false
    $Info.CreateNoWindow = $true
    $Info.RedirectStandardOutput = $true
    $Info.RedirectStandardError = $true
    $Info.StandardOutputEncoding = $Utf8
    $Info.StandardErrorEncoding = $Utf8
    $Process = [System.Diagnostics.Process]::new()
    $Process.StartInfo = $Info
    $Started = Get-Date
    $Reported = $false
    try {
        if (-not $Process.Start()) { throw 'TEST_PROCESS_START_FAILED' }
        $Output = $Process.StandardOutput.ReadToEndAsync()
        $Errors = $Process.StandardError.ReadToEndAsync()
        while (-not $Process.WaitForExit(1000)) {
            Write-Progress -Id 1 -Activity 'TESTS' -Status ('Required suite | elapsed {0}s' -f ([int]((Get-Date) - $Started).TotalSeconds)) -PercentComplete -1
        }
        $Process.WaitForExit()
        $Code = [int]$Process.ExitCode
        Write-Progress -Id 1 -Activity 'TESTS' -Completed
        $ErrorText = $Errors.GetAwaiter().GetResult()
        if ($ErrorText.Trim()) { Write-Evidence ('[TEST_PROCESS_ERROR] ' + $ErrorText.Trim()) Yellow -LogOnly }
        $Summary = ConvertFrom-Json -InputObject ($Output.GetAwaiter().GetResult())
        if ($Summary.PSObject.Properties['harness_error']) {
            throw ('TEST_HARNESS_ERROR: ' + $Summary.harness_error)
        }
        if ($Summary.total -lt 1 -or @($Summary.selected).Count -ne $Summary.total -or
            ($Summary.passed + $Summary.failed + $Summary.skipped + $Summary.blocked) -ne $Summary.total -or
            ($Summary.required_failed + $Summary.advisory_failed) -ne $Summary.failed -or
            $Summary.required_blocked -gt $Summary.blocked) {
            throw 'TEST_SUMMARY_COUNTS_INVALID'
        }
        Write-Evidence ('[TEST_SELECTION] ' + (ConvertTo-Json -InputObject $Summary.selected -Depth 4 -Compress)) Gray -LogOnly
        foreach ($Case in @($Summary.diagnostics)) {
            if ($null -ne $Case) {
                Write-Evidence ('[TEST_{0}] Name={1} | TestId={2} | Gate={3} | Message={4}' -f $Case.status, $Case.name, $Case.test_id, $Case.gate, $Case.detail) Yellow -LogOnly
            }
        }
        foreach ($Case in @($Summary.suite_errors)) {
            if ($null -ne $Case) { Write-Evidence ('[TEST_SUITE_ERROR] Name={0} | Message={1}' -f $Case.name, $Case.detail) Red -LogOnly }
        }
        $Pass = ($Code -eq 0 -and $Summary.gate_passed -eq $true -and
                 $Summary.required_failed -eq 0 -and $Summary.required_blocked -eq 0 -and
                 @($Summary.suite_errors | Where-Object { $null -ne $_ }).Count -eq 0)
        $Outcome = if ($Pass) { 'PASS' } else { 'FAIL' }
        $Color = if ($Pass) { [ConsoleColor]::Green } else { [ConsoleColor]::Red }
        Write-Evidence ('[TEST_SUMMARY] Profile={0} | Batch=TESTS | Total={1} | Passed={2} | Failed={3} | Skipped={4} | Blocked={5} | RequiredFailed={6} | AdvisoryFailed={7} | RequiredBlocked={8}' -f `
            $Profile, $Summary.total, $Summary.passed, $Summary.failed, $Summary.skipped, $Summary.blocked, $Summary.required_failed, $Summary.advisory_failed, $Summary.required_blocked) Gray -LogOnly
        $Suffix = if ($Summary.skipped -or $Summary.blocked) { ' | Skipped={0} Blocked={1}' -f $Summary.skipped, $Summary.blocked } else { '' }
        Write-Host ('[{0}] TESTS {1}P {2}F | selected {3}/{3}{4}' -f $Outcome, $Summary.passed, $Summary.failed, $Summary.total, $Suffix) -ForegroundColor $Color
        $Reported = $true
        if (-not $Pass) { throw ('PYTHON_REQUIRED_TESTS_FAILED: Exit={0}' -f $Code) }
    }
    catch {
        if (-not $Reported) {
            Write-Progress -Id 1 -Activity 'TESTS' -Completed
            Write-Evidence ('[TEST_HARNESS_FAIL] ' + $_.Exception.Message) Red -LogOnly
            Write-Host '[FAIL] TESTS | Result not verified' -ForegroundColor Red
        }
        throw
    }
    finally {
        Write-Progress -Id 1 -Activity 'TESTS' -Completed
        try { if (-not $Process.HasExited) { $Process.Kill() } } catch { }
        $Process.Dispose()
    }
}

# LiveURLs extends Full Required with a real, bounded URL + BIR research run.
# The CLI owns model/brand logic; the runner owns verification, liveness and the
# single canonical project log. Temporary redirected streams are always removed.
function Invoke-LiveUrlResearchCases {
    $Python = Get-Command python -ErrorAction SilentlyContinue
    if ($null -eq $Python) { throw 'PYTHON_NOT_FOUND' }
    $LinkFile = Join-Path $ProjectRoot 'link.txt'
    $BirDir = Join-Path $ProjectRoot 'models\bir'
    # Only a user-provided, hash-pinned local DINOv2 snapshot is eligible.
    # No download, install or automatic fallback to a remote model is allowed.
    $DinoDir = Join-Path $ProjectRoot 'models\dinov2-small'
    $DinoArg = if (Test-Path -LiteralPath (Join-Path $DinoDir 'encoder_manifest.json') -PathType Leaf) {
        (' --bir-dinov2-dir "{0}"' -f $DinoDir)
    } else { '' }
    $OutputDir = Join-Path $ProjectRoot 'output'
    $ReportFile = Join-Path $OutputDir 'link_results.json'
    if (-not (Test-Path -LiteralPath $LinkFile -PathType Leaf)) { throw 'LIVE_LINK_FILE_MISSING' }
    if (-not (Test-Path -LiteralPath (Join-Path $BirDir 'MANIFEST.json') -PathType Leaf)) {
        throw 'LIVE_BIR_CHECKPOINT_MISSING'
    }
    if (Test-Path -LiteralPath $OutputDir) {
        $Directory = Get-Item -LiteralPath $OutputDir -Force
        if (-not $Directory.PSIsContainer -or
            ($Directory.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'LIVE_OUTPUT_DIRECTORY_UNSAFE'
        }
    }
    else { New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null }
    if (Test-Path -LiteralPath $ReportFile) {
        $Previous = Get-Item -LiteralPath $ReportFile -Force
        if ($Previous.PSIsContainer -or
            ($Previous.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'LIVE_REPORT_PATH_UNSAFE'
        }
        # Remove only the previous generated report, so a failed process cannot
        # accidentally be reported using a stale JSON from a previous run.
        Remove-Item -LiteralPath $ReportFile -Force
    }

    $PriorPythonPath = $env:PYTHONPATH
    $PriorPythonEncoding = $env:PYTHONIOENCODING
    $Process = $null
    try {
        $env:PYTHONPATH = Join-Path $ProjectRoot 'src'
        $env:PYTHONIOENCODING = 'utf-8'
        # A real .NET Process provides a numeric ExitCode after WaitForExit.
        # Start-Process -PassThru returned an empty ExitCode on a Windows live run.
        # Drain both redirected streams asynchronously to prevent pipe deadlocks.
        $StartInfo = [System.Diagnostics.ProcessStartInfo]::new()
        $StartInfo.FileName = $Python.Source
        $StartInfo.Arguments = ('-u -m brand_discovery --links "{0}" --bir-review-dir "{1}" --output "{2}" --case-log --bir-visual{3}' -f `
            $LinkFile, $BirDir, $ReportFile, $DinoArg)
        $StartInfo.WorkingDirectory = $ProjectRoot
        $StartInfo.UseShellExecute = $false
        $StartInfo.CreateNoWindow = $true
        $StartInfo.RedirectStandardOutput = $true
        $StartInfo.RedirectStandardError = $true
        $StartInfo.StandardOutputEncoding = $Utf8
        $StartInfo.StandardErrorEncoding = $Utf8
        $Process = [System.Diagnostics.Process]::new()
        $Process.StartInfo = $StartInfo
        $Started = Get-Date
        Write-Evidence '[LIVE_START] Source=link.txt | Model=BIR CatBoost | Mode=research_only | Visual=isolated-html' Gray -LogOnly
        if (-not $Process.Start()) { throw 'LIVE_PYTHON_START_FAILED' }
        $OutTask = $Process.StandardOutput.ReadToEndAsync()
        $ErrTask = $Process.StandardError.ReadToEndAsync()
        while (-not $Process.WaitForExit(5000)) {
            $Elapsed = [int]((Get-Date) - $Started).TotalSeconds
            Write-Progress -Activity 'Live website/BIR research' `
                -Status ('Running public URL cases | elapsed {0}s' -f $Elapsed) -PercentComplete -1
        }
        $Process.WaitForExit()
        $Code = [int]$Process.ExitCode
        $LivePythonElapsedMs = [Math]::Round(((Get-Date) - $Started).TotalMilliseconds, 3)
        Write-Evidence ('[LIVE_PROCESS_TIMING] PythonWallMs={0} | Exit={1}' -f $LivePythonElapsedMs, $Code) Gray -LogOnly
        $OutputLines = [regex]::Split($OutTask.GetAwaiter().GetResult(), '\r\n|\n|\r')
        $ErrorLines = [regex]::Split($ErrTask.GetAwaiter().GetResult(), '\r\n|\n|\r')
        Write-Progress -Activity 'Live website/BIR research' -Completed
        $CaseLines = 0
        foreach ($Line in $OutputLines) {
            $Value = [string]$Line
            if ($Value.Length -gt 1000) { $Value = $Value.Substring(0, 1000) }
            if ($Value -match '^\[LIVE_CASE\] ') { $CaseLines++ }
            if (-not [string]::IsNullOrWhiteSpace($Value)) {
                Write-Evidence $Value Gray -LogOnly
            }
        }
        foreach ($Line in @($ErrorLines | Select-Object -First 50)) {
            $Value = [string]$Line
            if ($Value.Length -gt 1000) { $Value = $Value.Substring(0, 1000) }
            if (-not [string]::IsNullOrWhiteSpace($Value)) {
                Write-Evidence ('[LIVE_PROCESS_ERROR] ' + $Value) Yellow -LogOnly
            }
        }
        if (-not (Test-Path -LiteralPath $ReportFile -PathType Leaf)) {
            throw ('LIVE_REPORT_MISSING: PythonExit={0}' -f $Code)
        }
        $Report = ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($ReportFile, $Utf8))
        if ($null -eq $Report.summary -or $null -eq $Report.entries -or
            $Report.summary.total -ne @($Report.entries).Count -or
            $CaseLines -ne @($Report.entries).Count) {
            throw 'LIVE_CASE_EVIDENCE_MISMATCH'
        }
        Write-Evidence ('[LIVE_REPORT] {0}' -f $ReportFile) Cyan -LogOnly
        Write-Evidence ('[LIVE_GATE] PythonExit={0} | Batch={1} | Fetched={2} | NotVerified={3} | AuditedCases={4}' -f `
            $Code, $Report.batch_status, $Report.summary.fetched, $Report.summary.not_verified, $CaseLines) Gray -LogOnly
        if ($Code -ne 0 -or $Report.batch_status -ne 'FETCH_COMPLETE' -or
            $Report.summary.not_verified -ne 0 -or $CaseLines -lt 1) {
            throw ('LIVE_URL_CASES_INCOMPLETE: Fetched={0} NotVerified={1} Exit={2}' -f `
                $Report.summary.fetched, $Report.summary.not_verified, $Code)
        }
    }
    finally {
        Write-Progress -Activity 'Live website/BIR research' -Completed
        $env:PYTHONPATH = $PriorPythonPath
        $env:PYTHONIOENCODING = $PriorPythonEncoding
        if ($null -ne $Process) {
            try {
                if (-not $Process.HasExited) { $Process.Kill() }
            }
            catch { }
            $Process.Dispose()
        }
    }
}

# Operator-only review operations are not substitutes for Default acceptance.
# Progress records are private child-process transport, never terminal/log lines.
function Invoke-ReviewSamples {
    param([string]$PythonPath)
    $Info = [System.Diagnostics.ProcessStartInfo]::new()
    $Info.FileName = $PythonPath
    $Info.Arguments = '-u -m brand_discovery --review-samples --review-progress-records'
    $Info.WorkingDirectory = $ProjectRoot
    $Info.UseShellExecute = $false
    $Info.CreateNoWindow = $true
    $Info.RedirectStandardOutput = $true
    $Info.RedirectStandardError = $true
    $Info.StandardOutputEncoding = $Utf8
    $Info.StandardErrorEncoding = $Utf8
    $Process = [System.Diagnostics.Process]::new()
    $Process.StartInfo = $Info
    $Completed = 0
    $Expected = 1000
    $SummaryLine = $null
    $Started = Get-Date
    $LastProgress = [datetime]::MinValue
    try {
        if (-not $Process.Start()) { throw 'REVIEW_SAMPLE_PYTHON_START_FAILED' }
        $Errors = $Process.StandardError.ReadToEndAsync()
        $Pending = $Process.StandardOutput.ReadLineAsync()
        while ($true) {
            if ($Pending.Wait(1000)) {
                $Line = $Pending.GetAwaiter().GetResult()
                if ($null -eq $Line) { break }
                if ($Line -match '^\[REVIEW_PROGRESS\] (\d+)/(\d+)$') {
                    $Index = [int]$Matches[1]
                    if ([int]$Matches[2] -ne $Expected -or $Index -ne ($Completed + 1) -or $Index -gt $Expected) {
                        throw 'REVIEW_SAMPLE_PROGRESS_INVALID'
                    }
                    $Completed = $Index
                }
                elseif ($Line.StartsWith('{')) {
                    if ($null -ne $SummaryLine) { throw 'REVIEW_SAMPLE_MULTIPLE_SUMMARIES' }
                    $SummaryLine = $Line
                }
                elseif ($Line.Trim()) {
                    Write-Evidence ('[REVIEW_PROCESS] ' + $Line.Substring(0, [Math]::Min(1000, $Line.Length))) Gray -LogOnly
                }
                $Pending = $Process.StandardOutput.ReadLineAsync()
            }
            if (((Get-Date) - $LastProgress).TotalSeconds -ge 1) {
                $Seconds = [int]((Get-Date) - $Started).TotalSeconds
                Write-Progress -Id 1 -Activity 'BIR_SAMPLES' `
                    -Status ('{0}/{1} completed | {2}s' -f $Completed, $Expected, $Seconds) `
                    -PercentComplete ([int][Math]::Floor(100 * $Completed / $Expected))
                $LastProgress = Get-Date
            }
        }
        $Process.WaitForExit()
        $Code = [int]$Process.ExitCode
        $ErrorText = $Errors.GetAwaiter().GetResult()
        if (-not [string]::IsNullOrWhiteSpace($ErrorText)) {
            foreach ($Line in @([regex]::Split($ErrorText, '\r\n|\n|\r') | Select-Object -First 100)) {
                if ($Line.Trim()) {
                    Write-Evidence ('[REVIEW_PROCESS_ERROR] ' + $Line.Substring(0, [Math]::Min(1000, $Line.Length))) Yellow -LogOnly
                }
            }
        }
        if ($null -eq $SummaryLine) { throw ('REVIEW_SAMPLE_SUMMARY_MISSING: Exit={0}' -f $Code) }
        $Summary = ConvertFrom-Json -InputObject $SummaryLine
        $ReportFile = Join-Path $ProjectRoot 'output\review_samples.json'
        if ($Completed -ne $Expected -or $Summary.total -ne $Expected -or
            $Summary.fetched -lt 0 -or $Summary.not_verified -lt 0 -or
            ($Summary.fetched + $Summary.not_verified) -ne $Expected -or
            $Summary.bir_inferred -lt 0 -or $Summary.bir_no_verdict -lt 0 -or
            ($Summary.bir_inferred + $Summary.bir_no_verdict) -ne $Expected -or
            $Summary.bir_inferred -gt $Summary.fetched -or
            ($Summary.bkb_possible_existing + $Summary.bkb_not_found + $Summary.bkb_unknown) -ne $Expected -or
            $Summary.bkb_mutated -ne $false -or $Summary.review_queue_mutated -ne $false -or
            -not (Test-Path -LiteralPath $ReportFile -PathType Leaf)) {
            throw 'REVIEW_SAMPLE_REPORT_INCOMPLETE'
        }
        # Independently reconcile the persisted, bounded JSON; do not trust a stale summary.
        $Item = Get-Item -LiteralPath $ReportFile -Force
        if (($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $Item.Length -gt 16MB) {
            throw 'REVIEW_SAMPLE_REPORT_UNSAFE'
        }
        $Report = ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($ReportFile, $Utf8))
        $Rows = @($Report.samples)
        $Fetched = @($Rows | Where-Object { $_.sample_status -eq 'FETCHED' }).Count
        $FailedRows = @($Rows | Where-Object { $_.sample_status -eq 'NOT_VERIFIED' })
        $Inferred = @($Rows | Where-Object {
            $_.sample_status -eq 'FETCHED' -and $_.PSObject.Properties['bir'] -and
            $_.bir -and $_.bir.PSObject.Properties['research_decision'] -and
            $_.bir.role -eq 'BIR' -and $_.bir.research_only -eq $true -and $_.bir.status -eq 'UNKNOWN' -and
            (-not $_.bir.PSObject.Properties['error'] -or -not $_.bir.error) -and
            (($_.bir.PSObject.Properties['feature_mode'] -and $_.bir.feature_mode -eq 'TEXT_RANKING' -and $_.bir.research_decision -in @('RANKED','NO_CANDIDATES')) -or
             ((-not $_.bir.PSObject.Properties['feature_mode'] -or $_.bir.feature_mode -ne 'TEXT_RANKING') -and $_.bir.research_decision -in @('MATCHED','UNKNOWN','AMBIGUOUS')))
        })
        $Existing = @($Rows | Where-Object { $_.bkb_status -eq 'POSSIBLE_EXISTING' }).Count
        $NotFound = @($Rows | Where-Object { $_.bkb_status -eq 'NOT_FOUND' }).Count
        $Unknown = @($Rows | Where-Object { $_.bkb_status -eq 'NOT_CHECKED' }).Count
        if ($Report.recognition_contract -cne 'BIR_BKB_V1' -or $Rows.Count -ne $Expected -or
            @($Rows | Where-Object { $_.recognition_contract -cne 'BIR_BKB_V1' }).Count -ne 0 -or
            $Fetched -ne $Summary.fetched -or $FailedRows.Count -ne $Summary.not_verified -or
            ($Fetched + $FailedRows.Count) -ne $Expected -or $Inferred.Count -ne $Summary.bir_inferred -or
            ($Expected - $Inferred.Count) -ne $Summary.bir_no_verdict -or
            $Existing -ne $Summary.bkb_possible_existing -or $NotFound -ne $Summary.bkb_not_found -or
            $Unknown -ne $Summary.bkb_unknown -or ($Existing + $NotFound + $Unknown) -ne $Expected) {
            throw 'REVIEW_SAMPLE_REPORT_COUNTS_MISMATCH'
        }
        foreach ($Row in $Rows) {
            if ($Row.bkb_status -eq 'NOT_CHECKED') {
                $HostName = [regex]::Replace([string]$Row.site_host, '[^a-zA-Z0-9.:-]', '?')
                $ErrorId = [regex]::Replace([string]$Row.classification_reason, '[^A-Z0-9_]', '?')
                if ($Row.PSObject.Properties['fetch_error']) {
                    $ErrorId += ':' + [regex]::Replace([string]$Row.fetch_error, '[^A-Z0-9_]', '?')
                }
                elseif ($Row.PSObject.Properties['bir'] -and $Row.bir -and $Row.bir.PSObject.Properties['error']) {
                    $ErrorId += ':' + [regex]::Replace([string]$Row.bir.error, '[^A-Z0-9_]', '?')
                }
                Write-Evidence ('[SAMPLE_UNRESOLVED] Host={0} | Reason={1}' -f $HostName, $ErrorId) Yellow -LogOnly
            }
        }
        Write-Evidence ('[SAMPLE_SUMMARY] ' + $SummaryLine) Gray -LogOnly
        if ($Code -ne 0 -or $Inferred.Count -eq 0) { throw ('REVIEW_SAMPLE_BIR_NOT_VERIFIED: Exit={0} Inferred={1}' -f $Code, $Inferred.Count) }
        Write-Progress -Id 1 -Activity 'BIR_SAMPLES' -Completed
        $Status = if ($Summary.bir_no_verdict -gt 0) { 'WARN' } else { 'PASS' }
        $Color = if ($Status -eq 'WARN') { [ConsoleColor]::Yellow } else { [ConsoleColor]::Green }
        Write-Host ('[{0}] SAMPLES {1}/{2} | BIR={3}/{2} | Existing={4} Missing={5} Unknown={6}' -f $Status, $Completed, $Expected, $Inferred.Count, $Existing, $NotFound, $Unknown) -ForegroundColor $Color
    }
    finally {
        Write-Progress -Id 1 -Activity 'BIR_SAMPLES' -Completed
        try { if (-not $Process.HasExited) { $Process.Kill() } } catch { }
        $Process.Dispose()
    }
}

# Explicit labeled, offline text-only training; never invoked by ReviewUI or Default.
function Invoke-ReviewEvaluation {
    param([Parameter(Mandatory=$true)][string]$PythonPath)
    $Started = Get-Date
    $PreviousErrorAction = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $script:ReplaySummary = ''
    try {
        Write-Progress -Activity 'BIR TEXT RANKING' -Status 'Checking OCR and frozen outer split' -PercentComplete -1
        & $PythonPath -u -m brand_discovery.bir_text_training 2>&1 | ForEach-Object {
            $Line = [string]$_
            if ($Line.StartsWith('[PROGRESS] ')) {
                Write-Progress -Activity 'BIR TEXT RANKING' -Status $Line.Substring('[PROGRESS] '.Length) -PercentComplete -1
            }
            elseif ($Line.StartsWith('[PASS] BIR_TEXT_TRAIN |')) {
                $script:ReplaySummary = $Line
            }
            elseif ($Line.Trim()) { Write-Evidence ('[BIR_EVAL_PROCESS] ' + $Line) Gray -LogOnly }
        }
        $Code = $LASTEXITCODE
        if ($Code -ne 0 -or -not $script:ReplaySummary) {
            throw ('BIR_TEXT_TRAIN_FAILED: Exit={0}' -f $Code)
        }
        Write-Evidence ($script:ReplaySummary + (' | Elapsed={0}s' -f [int]((Get-Date) - $Started).TotalSeconds)) Green
    }
    finally {
        Write-Progress -Activity 'BIR TEXT RANKING' -Completed
        $ErrorActionPreference = $PreviousErrorAction
    }
}

function Invoke-ReviewOperatorProfile {
    if ($AppendLog -or $StageOffset -ne 0) { throw 'REVIEW_OPERATOR_PROFILE_NOT_PATCH_ACCEPTANCE' }
    Assert-ManagedScriptSurface
    $Python = Get-Command python -ErrorAction SilentlyContinue
    if ($null -eq $Python) { throw 'PYTHON_NOT_FOUND' }
    $PriorPythonPath = $env:PYTHONPATH
    $PriorPythonEncoding = $env:PYTHONIOENCODING
    $PriorErrorAction = $ErrorActionPreference
    try {
        $env:PYTHONPATH = Join-Path $ProjectRoot 'src'
        $env:PYTHONIOENCODING = 'utf-8'
        if ($Profile -eq 'ReviewSamples') {
            Invoke-ReviewSamples -PythonPath $Python.Source
        }
        if ($Profile -eq 'ReviewEvaluation') {
            Invoke-ReviewEvaluation -PythonPath $Python.Source
        }
        # A successful evaluation or sample run opens the same dashboard; ReviewUI alone only
        # serves saved data. Both preserve one canonical log for the operation.
        if ($Profile -in @('ReviewSamples', 'ReviewEvaluation', 'ReviewUI')) {
            # Live BIR runs only on an explicit UI submission.
            # The session token is intentionally displayed locally, not persisted.
            $ErrorActionPreference = 'Continue'
            & $Python.Source -u -m brand_discovery --review-ui 2>&1 | ForEach-Object {
                $Line = [string]$_
                if ($Line.StartsWith('[REVIEW_UI] ')) { Write-Host $Line }
                elseif ($Line.StartsWith('[REVIEW_UI_START] ')) {
                    Write-Evidence '[START] BIR_RECOGNITION' Cyan -LogOnly
                }
                elseif ($Line.StartsWith('[REVIEW_UI_PROGRESS] ')) {
                    Write-Progress -Activity 'BIR recognition' -Status $Line.Substring('[REVIEW_UI_PROGRESS] '.Length)
                }
                elseif ($Line.StartsWith('[REVIEW_UI_LIVE] ')) {
                    Write-Progress -Activity 'BIR recognition' -Completed
                    Write-Evidence $Line Gray -LogOnly
                }
                elseif ($Line.Trim()) { Write-Evidence ('[REVIEW_UI_PROCESS] ' + $Line) Gray -LogOnly }
            }
            $Code = $LASTEXITCODE
            Write-Progress -Activity 'BIR recognition' -Completed
            if ($Code -ne 0) { throw ('REVIEW_UI_PROCESS_FAILED: Exit={0}' -f $Code) }
            Write-Evidence '[PASS] REVIEW_UI | Session closed' Green
        }
    }
    finally {
        $env:PYTHONPATH = $PriorPythonPath
        $env:PYTHONIOENCODING = $PriorPythonEncoding
        $ErrorActionPreference = $PriorErrorAction
    }
}

Write-Evidence ("[RUN] Project={0} | Profile={1}" -f $ProjectName, $Profile) Cyan -LogOnly

if ($Profile -in @('ReviewSamples', 'ReviewEvaluation', 'ReviewUI')) {
    try {
        Invoke-ReviewOperatorProfile
        exit 0
    }
    catch {
        Write-Evidence ('[FAIL] {0} :: {1}' -f $Profile, $_.Exception.Message) Red
        if (-not $AppendLog) { Write-Host ("[LOG] {0}" -f $LogPath) -ForegroundColor Cyan }
        exit 1
    }
}


try {
    Assert-ManagedScriptSurface
    # Reserved Default runs every Required offline test. LiveURLs adds a real
    # dependent E2E stage only after those exact Required tests pass.
    $StageCount = if ($Profile -eq 'LiveURLs') { 2 } else { 1 }
    Start-RequiredStageBatch -Total $StageCount
    Invoke-RequiredStage -Name 'PrepareBIRInferencePackage' -Action {
        $Python = Get-Command python -ErrorAction SilentlyContinue
        if ($null -eq $Python) { throw 'PYTHON_NOT_FOUND' }
        $PriorPythonPath = $env:PYTHONPATH
        $PriorErrorAction = $ErrorActionPreference
        try {
            $env:PYTHONPATH = Join-Path $ProjectRoot 'src'
            # Windows PowerShell 5.1 unittest sends progress on stderr; exit is truth.
            $ErrorActionPreference = 'Continue'
            # A one-time, offline migration from the verified local archive.
            # Subsequent runs only verify the installed inference package.
            $PrepareOutput = & $Python.Source -c 'import sys; from pathlib import Path; from brand_discovery.model_setup import prepare_local_bir_package; print(prepare_local_bir_package(Path(sys.argv[1])))' $ProjectRoot 2>&1
            $PrepareExit = $LASTEXITCODE
            foreach ($Line in @($PrepareOutput)) {
                Write-Evidence ('[BIR_PACKAGE] {0}' -f [string]$Line) Gray -LogOnly
            }
            if ($PrepareExit -ne 0) { throw "BIR_LOCAL_PACKAGE_PREPARE_FAILED: Exit=$PrepareExit" }

        }
        finally {
            $env:PYTHONPATH = $PriorPythonPath
            $ErrorActionPreference = $PriorErrorAction
        }
    }
    Clear-RequiredStageProgress
    $Python = Get-Command python -ErrorAction Stop
    $PriorPythonPath = $env:PYTHONPATH
    $PriorPythonEncoding = $env:PYTHONIOENCODING
    try {
        $env:PYTHONPATH = Join-Path $ProjectRoot 'src'
        $env:PYTHONIOENCODING = 'utf-8'
        Invoke-OfflineUcTests -PythonPath $Python.Source
    }
    finally {
        $env:PYTHONPATH = $PriorPythonPath
        $env:PYTHONIOENCODING = $PriorPythonEncoding
    }
    if ($Profile -eq 'LiveURLs') {
        Invoke-RequiredStage -Name 'LiveUrlResearchCases' -Action {
            Invoke-LiveUrlResearchCases
        }
    }
    Complete-RequiredStages
    if ($Profile -eq 'LiveURLs') {
        # Only announce an existing, validated live report after the full gate passed.
        Write-Evidence ('[REPORT] {0}' -f (Join-Path $ProjectRoot 'output\link_results.json')) Cyan
    }

    Write-Evidence ("[PASS] PROJECT_VERIFY_PASS | Profile={0}" -f $Profile) Green -LogOnly
    exit 0
}
catch {
    Write-Evidence ("[FAIL] PROJECT_VERIFY | Profile={0} :: {1}" -f $Profile, $_.Exception.Message) Red -LogOnly
    # A failed stage stops dependent work and gets one final STAGES outcome.
    if ($script:StageBatchStarted -and -not $script:StageBatchReported) {
        $Done = $script:StagePassed + $script:StageFailed
        $Blocked = [Math]::Max(0, $script:StagePlanned - $Done)
        Clear-RequiredStageProgress
        Write-Evidence ("[STAGE_SUMMARY] Profile={0} | Batch=RequiredStages | Total={1} | Passed={2} | Failed={3} | Blocked={4}" -f $Profile, $script:StagePlanned, $script:StagePassed, $script:StageFailed, $Blocked) Red -LogOnly
        $StageOutcome = if ($script:StageFailed -gt 0) { 'FAIL' } elseif ($Blocked -gt 0) { 'BLOCKED' } else { 'PASS' }
        $StageColor = if ($StageOutcome -eq 'FAIL') { [ConsoleColor]::Red } elseif ($StageOutcome -eq 'BLOCKED') { [ConsoleColor]::Yellow } else { [ConsoleColor]::Green }
        Write-Host ("[{0}] STAGES {1}/{2} | PASS={3} FAIL={4} | Blocked={5}" -f $StageOutcome, $Done, $script:StagePlanned, $script:StagePassed, $script:StageFailed, $Blocked) -ForegroundColor $StageColor
    }
    elseif (-not $script:StageBatchStarted) {
        Write-Host "[FAIL] PROJECT_VERIFY | Preflight not verified" -ForegroundColor Red
    }
    if (-not $AppendLog) { Write-Host ("[LOG] {0}" -f $LogPath) -ForegroundColor Cyan }
    exit 1
}
