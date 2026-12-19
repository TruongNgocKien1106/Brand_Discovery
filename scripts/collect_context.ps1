# Local-Wrapper-Contract: Collect-Context
# Local-Wrapper-Contract-Version: 2

param(
    [Parameter(Mandatory = $true)]
    [ValidateNotNullOrEmpty()]
    [string]$Title,

    [ValidateSet("Discovery", "Focused", "FullAudit")]
    [string]$Mode = "Focused",

    [string[]]$Terms = @(),
    [string[]]$Include = @(),
    [string[]]$Exclude = @(),
    [switch]$IncludeGenerated,
    # Opt-in external evidence only. Select exact relative files/folders under a verified root.
    [string]$ExternalRoot = '',
    [string[]]$ExternalPaths = @()
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$ProjectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$GlobalCollector = "D:\Code\My_Project\Coding_Rule\scripts\engines\COLLECT_CONTEXT.ps1"

if (-not (Test-Path -LiteralPath $GlobalCollector -PathType Leaf)) {
    throw "[FAIL] GLOBAL_CONTEXT_COLLECTOR_NOT_FOUND: $GlobalCollector"
}

$Forward = @{}
foreach ($Key in $PSBoundParameters.Keys) {
    $Forward[$Key] = $PSBoundParameters[$Key]
}
$Forward["ProjectRoot"] = $ProjectRoot
if (-not $Forward.ContainsKey("Mode")) {
    $Forward["Mode"] = $Mode
}

$RequiredInclude = @(
    "AGENTS.md",
    "docs/PROJECT_OVERVIEW.md",
    "docs/ARCHITECTURE.md",
    "docs/CURRENT_STATE.md",
    "docs/VERIFICATION.md",
    "tests/USE_CASES.md",
    "scripts/apply_fix.ps1",
    "scripts/run.ps1",
    "scripts/collect_context.ps1",
    "src/brand_discovery/review_sample_domains.txt",
    "Input_BIR/BKB/brands_summary.csv",
    "Input_BIR/BKB/brands.csv",
    "Input_BIR/BKB/manifest.json",
    "Input_BIR/BKB/logo_sync_notebook_result.json",
    "Input_BIR/brand_labeled/labels.csv"
)
# Optional documents are included only when they exist, not scaffolded to satisfy a template.
$OptionalDocs = @(
    "docs/PROJECT_DISCOVERY.md",
    "docs/README.md",
    "docs/HANDOFF.md",
    "docs/CODEBASE_MAP.md",
    "docs/DEVELOPMENT.md",
    "docs/USER_PROFILE.md"
) | Where-Object { Test-Path -LiteralPath (Join-Path $ProjectRoot $_) -PathType Leaf }
$RequiredInclude = @($RequiredInclude + $OptionalDocs | Select-Object -Unique)
$MergedInclude = @($RequiredInclude + @($Include) | Select-Object -Unique)
$Forward["Include"] = $MergedInclude
# The raw machine-level advisory registry is local data, not a context payload.
# The global collector owns the separate bounded _context/workflow_lessons.jsonl export.
# Project-owned bounded-context policy. The global engine prunes these
# directory boundaries before inventory traversal. Includes cannot undo them.
$DefaultBulkExcludes = @(
    'Input_BIR/BKB/brands/**',
    'Input_BIR/brand_labeled/bkb_found/**',
    'Input_BIR/brand_labeled/bkb_not_found/**',
    'BIR_Training_Review (3).zip',
    'output/**',
    'outputs/**',
    '.venv/**',
    '__pycache__/**',
    'WORKFLOW_LESSONS.jsonl'
)
$Forward["Exclude"] = @(@($DefaultBulkExcludes) + @($Exclude) | Select-Object -Unique)

& $GlobalCollector @Forward
$Code = $LASTEXITCODE
if ($null -eq $Code) { $Code = 0 }
exit $Code
