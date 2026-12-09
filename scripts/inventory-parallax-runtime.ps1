<#
.SYNOPSIS
  Read-only Parallax wiring inventory for the current Windows profile (issue #32).

.DESCRIPTION
  Run from the project directory with Python 3.11+ on PATH. Reports configuration
  status and recognised launch patterns without printing paths or config values.
  Does not launch configured commands, open databases, or change app settings.
#>
[CmdletBinding()]
param()

if (-not (Get-Command python -CommandType Application -ErrorAction SilentlyContinue)) {
    Write-Error 'The runtime inventory requires Python 3.11 or newer on PATH.'
    exit 1
}
& python -I -B (Join-Path $PSScriptRoot 'inventory_parallax_runtime.py')
exit $LASTEXITCODE
