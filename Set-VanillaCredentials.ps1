# Store the model key and MCP profile encrypted with Windows DPAPI for this user.
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:LOCALAPPDATA 'DairyAnalyticsVanilla'
New-Item -ItemType Directory -Force -Path $root | Out-Null

function Convert-SecureStringToPlain([Security.SecureString]$Value) {
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($Value)
    try { [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}

$apiKeySecure = Read-Host 'DeepSeek API key' -AsSecureString
$apiKey = Convert-SecureStringToPlain $apiKeySecure
if ([string]::IsNullOrWhiteSpace($apiKey)) { throw 'DeepSeek API key is empty.' }
$apiProtected = ConvertFrom-SecureString (ConvertTo-SecureString $apiKey -AsPlainText -Force)
Set-Content -LiteralPath (Join-Path $root 'deepseek-key.dpapi') -Value $apiProtected -Encoding ascii
Remove-Variable apiKey -ErrorAction SilentlyContinue

$url = Read-Host 'MCP endpoint URL (must end in /UGK/hs/mcp)'
$mode = (Read-Host 'MCP auth mode (bearer or basic)').Trim().ToLowerInvariant()
if ($mode -notin @('bearer', 'basic')) { throw 'Auth mode must be bearer or basic.' }
$tokenSecure = Read-Host 'MCP access token (or Basic user:password)' -AsSecureString
$token = Convert-SecureStringToPlain $tokenSecure
if ([string]::IsNullOrWhiteSpace($token)) { throw 'MCP access token is empty.' }
$profile = @{ MCP_SERVER_URL = $url; MCP_AUTH_MODE = $mode; MCP_ACCESS_TOKEN = $token } | ConvertTo-Json -Compress
$profileProtected = ConvertFrom-SecureString (ConvertTo-SecureString $profile -AsPlainText -Force)
Set-Content -LiteralPath (Join-Path $root 'ugk-profile.dpapi') -Value $profileProtected -Encoding ascii
Remove-Variable token, profile -ErrorAction SilentlyContinue

Write-Output 'Учётные данные сохранены в DPAPI для текущей Windows-учётной записи.'
