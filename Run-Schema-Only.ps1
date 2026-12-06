$ErrorActionPreference='Stop'
$root='D:\_dev\DairyAnalyticsVanilla'
$p=Join-Path ([Environment]::GetFolderPath('UserProfile')) 'AppData\Local\DairyAnalytics\deepseek-key.dpapi'
if (-not (Test-Path -LiteralPath $p)) {$p=Join-Path $env:LOCALAPPDATA 'DairyAnalytics\deepseek-key.dpapi'}
$b=[IntPtr]::Zero
try {
 $startInfo=[Diagnostics.ProcessStartInfo]::new()
 $startInfo.FileName=Join-Path $root '.venv\Scripts\python.exe'
 $startInfo.WorkingDirectory=$root
 $startInfo.UseShellExecute=$false
 $startInfo.ArgumentList.Add('-B'); $startInfo.ArgumentList.Add((Join-Path $root 'run_schema_only.py'))
 $startInfo.Environment['PYTHONPATH']='D:\_dev\DairyAnalytics\experiments\deepagents'
 $startInfo.Environment['PYTHONUTF8']='1'
 $null=$startInfo.Environment.Remove('DAIRY_UGK_PRIVATE_ACCESS')
 if (Test-Path -LiteralPath $p) {
   $k=(Get-Content -LiteralPath $p -Raw).Trim() | ConvertTo-SecureString
   $b=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($k)
   $startInfo.Environment['DEEPSEEK_API_KEY']=[Runtime.InteropServices.Marshal]::PtrToStringBSTR($b)
 } elseif ([string]::IsNullOrWhiteSpace($env:DEEPSEEK_API_KEY)) { throw 'DeepSeek key is missing.' }
 $child=[Diagnostics.Process]::Start($startInfo)
 $null=$startInfo.Environment.Remove('DEEPSEEK_API_KEY')
 if ($b -ne [IntPtr]::Zero) {[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b);$b=[IntPtr]::Zero}
 $child.WaitForExit()
 exit $child.ExitCode
} finally {
 if ($b -ne [IntPtr]::Zero) {[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b)}
}
