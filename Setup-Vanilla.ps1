# Create the isolated Python environment and install the pinned project runtime.
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Get-Command py.exe -ErrorAction SilentlyContinue
if ($null -eq $python) { throw 'Установи Python 3.14 и launcher py.exe, затем повтори запуск.' }
& $python.Source -3.14 -m venv (Join-Path $root '.venv')
if ($LASTEXITCODE -ne 0) { throw 'Не удалось создать виртуальное окружение Python.' }
$venvPython = Join-Path $root '.venv\Scripts\python.exe'
& $venvPython -m pip --isolated install --index-url https://pypi.org/simple -r (Join-Path $root 'requirements.lock.txt')
if ($LASTEXITCODE -ne 0) { throw 'Не удалось установить закреплённые зависимости.' }
Write-Output 'Окружение Vanilla подготовлено. Следующий шаг: Set-VanillaCredentials.ps1.'
