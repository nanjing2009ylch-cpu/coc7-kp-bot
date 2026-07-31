param(
    [Parameter(Mandatory = $true)]
    [string]$MaiBotRoot
)

$ErrorActionPreference = 'Stop'
$packageRoot = Split-Path -Parent $PSScriptRoot
$sourcePlugin = Join-Path $PSScriptRoot 'coc7_kp_bridge'
$maiBotPath = (Resolve-Path -LiteralPath $MaiBotRoot).Path
$pluginTarget = Join-Path $maiBotPath 'plugins\coc7_kp_bridge'

if (-not (Test-Path -LiteralPath (Join-Path $maiBotPath 'bot.py'))) {
    throw "MaiBotRoot must point to a MaiBot directory containing bot.py: $maiBotPath"
}
if (Test-Path -LiteralPath $pluginTarget) {
    throw "Target plugin directory already exists: $pluginTarget. Back it up or remove it before installation."
}

Copy-Item -LiteralPath $sourcePlugin -Destination $pluginTarget -Recurse
$engineRoot = $packageRoot.Replace('\', '/')
$config = @"
[plugin]
enabled = true
command_prefix = "/coc"
config_version = "1.0.0"

[runtime]
auto_action_enabled = true
auto_action_prefix = ">"
warn_on_unbound_auto_action = true
unbound_notice_cooldown_seconds = 120
auto_save_session = true
auto_resume_session = true
auto_bind_after_import = true
auto_bind_after_create = true
admin_user_ids = []
bootstrap_first_user_as_admin = true

[paths]
engine_root = "$engineRoot"
default_module_path = "$engineRoot/coc7_kp_bot/samples/haunted_manor_module.json"
default_rule_kb_path = "$engineRoot/coc7_kp_bot/data/coc7_rulebook_kb.json"
session_dir = "plugins/coc7_kp_bridge/data/sessions"
bindings_file = "plugins/coc7_kp_bridge/data/bindings.json"
"@
Set-Content -LiteralPath (Join-Path $pluginTarget 'config.toml') -Value $config -Encoding utf8NoBOM
Write-Host "[OK] QQ bridge installed: $pluginTarget"
Write-Host "Set admin_user_ids in config.toml, then restart MaiBot."
