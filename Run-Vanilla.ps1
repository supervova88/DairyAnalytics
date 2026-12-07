#Requires -Version 7.0
param([switch]$Trials, [ValidateRange(1,5)][int]$StartAt=1, [ValidateRange(1,5)][int]$EndAt=5, [switch]$Check)
$ErrorActionPreference='Stop'
$root=$PSScriptRoot
if($Check){
 & (Join-Path $root '.venv/Scripts/python.exe') -B -X utf8 (Join-Path $root 'check_vanilla_startup.py')
 exit $LASTEXITCODE
}
$profileRoot=Join-Path $env:LOCALAPPDATA 'DairyAnalyticsVanilla'
$protected=Join-Path $profileRoot 'deepseek-key.dpapi'
$protectedProfile=Join-Path $profileRoot 'ugk-profile.dpapi'
if(!(Test-Path -LiteralPath $protected)){throw 'Ключ Vanilla не настроен. Запусти Set-VanillaCredentials.ps1.'}
if(!(Test-Path -LiteralPath $protectedProfile)){throw 'Профиль MCP Vanilla не настроен. Запусти Set-VanillaCredentials.ps1.'}
$credential=[IntPtr]::Zero
$profileCredential=[IntPtr]::Zero
function New-StartInfo([string]$script){
 $p=[Diagnostics.ProcessStartInfo]::new()
 $p.FileName=Join-Path $root '.venv/Scripts/python.exe'
 $p.WorkingDirectory=$root
 $p.UseShellExecute=$false
 $p.ArgumentList.Add('-B')
 $p.ArgumentList.Add((Join-Path $root $script))
 $p.Environment['PYTHONUTF8']='1'
 $p.Environment['DEEPSEEK_API_KEY']=[Runtime.InteropServices.Marshal]::PtrToStringBSTR($credential)
 $p.Environment['DAIRY_UGK_PRIVATE_ACCESS']=[Runtime.InteropServices.Marshal]::PtrToStringBSTR($profileCredential)
 return $p
}
try {
 $secret=(Get-Content -LiteralPath $protected -Raw).Trim() | ConvertTo-SecureString
 $credential=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
 $profileSecret=(Get-Content -LiteralPath $protectedProfile -Raw).Trim() | ConvertTo-SecureString
 $profileCredential=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($profileSecret)
 if(!$Trials){
  $p=New-StartInfo 'vanilla_web.py'
  $p.ArgumentList.Add('--port')
  $p.ArgumentList.Add('0')
  $p.ArgumentList.Add('--open')
  $p.CreateNoWindow=$true
  $p.RedirectStandardOutput=$true
  $child=[Diagnostics.Process]::Start($p)
  $null=$p.Environment.Remove('DEEPSEEK_API_KEY')
  $null=$p.Environment.Remove('DAIRY_UGK_PRIVATE_ACCESS')
  $ready=$child.StandardOutput.ReadLineAsync()
  if(!$ready.Wait(12000) -or $ready.Result -notmatch 'http://127\.0\.0\.1:(\d+)/\?token='){throw 'VANILLA_WEB_NOT_READY'}
  Write-Output "Vanilla запущен на http://127.0.0.1:$($Matches[1])/ и открыл вкладку с локальной авторизацией."
  return
 }
 $questions=@(
  'Сколько животных на [название фермы]?',
  'Сколько тёлок на [название фермы]?',
  'Сколько нетелей на [название фермы]?',
  'Покажи структуру стада на [название фермы].',
  'Покажи динамику мастита за последние шесть месяцев на [название фермы].'
 )
 $resultDir=Join-Path $root 'state/trials'
 New-Item -ItemType Directory -Force $resultDir | Out-Null
 $run=Get-Date -Format 'yyyyMMdd-HHmmss'
 for($i=$StartAt;$i -le $EndAt;$i++){
  $q=$questions[$i-1]
  $p=New-StartInfo 'vanilla_agent.py'
  $p.ArgumentList.Add('--json')
  $p.RedirectStandardInput=$true
  $p.RedirectStandardOutput=$true
  $p.StandardInputEncoding=[Text.UTF8Encoding]::new($false)
  $p.StandardOutputEncoding=[Text.UTF8Encoding]::new($false)
  $child=[Diagnostics.Process]::Start($p)
  $null=$p.Environment.Remove('DEEPSEEK_API_KEY')
  $null=$p.Environment.Remove('DAIRY_UGK_PRIVATE_ACCESS')
  $child.StandardInput.Write((@{question=$q;thread_id=[guid]::NewGuid().ToString('N')} | ConvertTo-Json -Compress))
  $child.StandardInput.Close()
  try {
   $json=$child.StandardOutput.ReadToEndAsync()
   if(!$child.WaitForExit(550000)){throw 'VANILLA_TRIAL_TIMEOUT'}
   $value=$json.Result | ConvertFrom-Json
   $path=Join-Path $resultDir "$run-$i.json"
   @{question=$q;result=$value} | ConvertTo-Json -Depth 60 | Set-Content -Encoding utf8 -LiteralPath $path
   [pscustomobject]@{test=$i;status=$value.status;answer=$value.answer;metrics=$value.metrics;path=$path} | ConvertTo-Json -Depth 6 -Compress
   if($value.status -eq 'blocked' -and $value.metrics.spend_limit_reached){break}
  }finally{if(!$child.HasExited){$child.Kill($true)};$child.Dispose()}
 }
}finally{
 if($credential -ne [IntPtr]::Zero){[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($credential)}
 if($profileCredential -ne [IntPtr]::Zero){[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($profileCredential)}
}
