<#
.SYNOPSIS
  READ-ONLY inventory of where Parallax is wired into local apps (issue #32, step 1).

.DESCRIPTION
  Changes nothing. Reports, per app config, whether a "parallax" MCP entry exists and
  which command/args it launches. Prints only entry names, commands and args. It never
  prints env blocks, headers, tokens or any other entry's contents.

  Checked: Codex (~/.codex/config.toml), Claude Code (~/.claude.json, user and
  per-project mcpServers), Claude Desktop (claude_desktop_config.json), Antigravity
  (~/.gemini/config/mcp_config.json, ~/.gemini/antigravity-ide/mcp_config.json), the
  default store root, PARALLAX_HOME, and installed packages.
#>
[CmdletBinding()]
param()
$ErrorActionPreference = 'Continue'
$h = $env:USERPROFILE

function Show-JsonServers([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { "  MISSING  $Path"; return }
    $len = (Get-Item -LiteralPath $Path).Length
    "  FILE     $Path ($len bytes)"
    if ($len -eq 0) { return }
    # Python tolerates duplicate keys (differing-case paths) that ConvertFrom-Json rejects.
    $code = @'
import json, sys
j = json.load(open(sys.argv[1], encoding="utf8"))
def emit(scope, servers):
    for name, s in (servers or {}).items():
        if "parallax" in name.lower() or "parallax" in json.dumps(s).lower():
            print("    PARALLAX", scope, name, s.get("command"), s.get("args"))
emit("user", j.get("mcpServers"))
for p, v in (j.get("projects") or {}).items():
    emit("project:" + p, v.get("mcpServers"))
print("    servers:", sorted((j.get("mcpServers") or {}).keys()))
'@
    $tmp = Join-Path $env:TEMP "parallax-inventory-$PID.py"
    Set-Content -LiteralPath $tmp -Value $code -Encoding utf8
    try { python $tmp $Path } finally { Remove-Item -LiteralPath $tmp -ErrorAction SilentlyContinue }
}

"== Codex"
$codex = Join-Path $h '.codex\config.toml'
if (Test-Path $codex) {
    $hits = Select-String -Path $codex -Pattern '^\[mcp_servers\.parallax' | ForEach-Object { $_.Line }
    if ($hits) { "  parallax tables: $($hits -join ', ')" } else { "  no [mcp_servers.parallax] table" }
    "  other MCP tables: " + ((Select-String -Path $codex -Pattern '^\[mcp_servers\.([^.\]]+)\]' | ForEach-Object { $_.Matches[0].Groups[1].Value }) -join ', ')
}
"== Claude Code"
Show-JsonServers (Join-Path $h '.claude.json')
"== Claude Desktop"
Get-ChildItem (Join-Path $env:LOCALAPPDATA 'Claude-Data') -Recurse -Depth 2 -Filter claude_desktop_config.json -ErrorAction SilentlyContinue |
    ForEach-Object { Show-JsonServers $_.FullName }
"== Antigravity"
Show-JsonServers (Join-Path $h '.gemini\config\mcp_config.json')
Show-JsonServers (Join-Path $h '.gemini\antigravity-ide\mcp_config.json')
"== Legacy hook registrations mentioning parallax (counts only)"
foreach ($f in '.codex\hooks.json', '.claude\settings.json') {
    $p = Join-Path $h $f
    if (Test-Path $p) { "  $p : " + @(Select-String -Path $p -Pattern 'parallax' -SimpleMatch).Count }
}
"== Store"
"  PARALLAX_HOME set: " + [bool]$env:PARALLAX_HOME
$default = Join-Path $h '.config\prism\parallax'
"  default root exists ($default): " + (Test-Path $default)
$lad = Join-Path $env:LOCALAPPDATA 'Parallax'
"  LOCALAPPDATA\Parallax exists: " + (Test-Path $lad)
"== Packages"
python -m pip list 2>$null | Select-String -Pattern 'parallax'
"== Processes"
Get-Process | Where-Object { $_.ProcessName -match 'parallax' } | Select-Object Id, ProcessName | Format-Table -AutoSize
