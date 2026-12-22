param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^20[0-9]{2}AZ[0-9]{9}$')]
    [string]$TaskId,

    [Parameter(Mandatory = $true)]
    [ValidateSet(
        'CASE_PDF_ID',
        'CASE_PADDLE_PPT_STRUCT',
        'CASE_MUPDF_LINE',
        'CASE_PPT_TREE',
        'CASE_TWEET',
        'CASE_BLOCK',
        'CASE_PAGE_IMG_KEY',
        'CASE_PAGE_IMG_MAX_KEY'
    )]
    [string[]]$Type,

    [Parameter(Mandatory = $true)]
    [string]$Output,

    [Parameter(Mandatory = $true)]
    [ValidateSet('prod', 'uat')]
    [string]$Environment,

    [switch]$AllowNetwork
)

$ErrorActionPreference = 'Stop'

if (-not $AllowNetwork) {
    throw 'No request sent. Explicit -AllowNetwork is required for an authorized TaskID.'
}
if (-not [System.IO.Path]::IsPathRooted($Output)) {
    throw 'No request sent. Output must be an absolute path.'
}

$previousToken = [Environment]::GetEnvironmentVariable('AZ_CACHE_BEARER_TOKEN', 'Process')
$token = $null
try {
    $token = ([string](Get-Clipboard -Raw)).Trim()
    if ($token.Length -eq 0 -or $token.Length -gt 8192 -or
        $token -notmatch '^[A-Za-z0-9._~+/-]+=*$') {
        throw 'No request sent. Clipboard does not contain a bare cache token.'
    }

    # This process-scoped override also replaces a stale inherited token.
    [Environment]::SetEnvironmentVariable('AZ_CACHE_BEARER_TOKEN', $token, 'Process')
    $arguments = @(
        (Join-Path $PSScriptRoot 'download_case_cache.py'),
        '--task-id', $TaskId,
        '--environment', $Environment,
        '--output', $Output,
        '--allow-network'
    )
    foreach ($cacheType in $Type) {
        $arguments += @('--type', $cacheType)
    }
    & python @arguments
    if ($LASTEXITCODE -ne 0) {
        throw 'Cache query failed; stopped without retrying.'
    }
}
finally {
    [Environment]::SetEnvironmentVariable('AZ_CACHE_BEARER_TOKEN', $previousToken, 'Process')
    $token = $null
}
