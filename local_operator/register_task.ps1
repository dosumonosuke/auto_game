# Register the scheduled task "auto_game_operator" (run once, as admin, from operator_autostart_setup.bat).
# After this, the operator can be started as ADMIN with NO UAC prompt and NO window:
#   schtasks /run /tn auto_game_operator      (operator_start.bat does this automatically)
# Why admin: StarRail.exe runs as admin, so keys/mouse from a normal-rights program are dropped (UIPI).
# Why the logged-in user (not SYSTEM): input must go to the user's desktop session.
# Why pythonw: no console window at all (it also used to cover the minimap).
# The task has NO trigger: it never starts by itself, only when asked.
# ASCII only on purpose.
param([string]$Root = (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)))

$ErrorActionPreference = 'Stop'
$py = $null
try { $py = (& py -c "import sys; print(sys.executable)" 2>$null) } catch {}
if (-not $py) { try { $py = (& python -c "import sys; print(sys.executable)" 2>$null) } catch {} }
if (-not $py) { throw 'Python 3 was not found.' }
$pyw = Join-Path (Split-Path -Parent $py) 'pythonw.exe'
if (-not (Test-Path $pyw)) { throw "pythonw.exe not found next to $py" }

$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $pyw -Argument '-m local_operator.operator --auto-reload' -WorkingDirectory $Root
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -StartWhenAvailable
Register-ScheduledTask -TaskName 'auto_game_operator' -Action $action -Principal $principal -Settings $settings `
    -Description 'auto_game local operator (admin, no window). Started on demand only. Stop: local_operator\QUIT file.' -Force | Out-Null

Write-Host "Registered task auto_game_operator"
Write-Host "  python : $pyw"
Write-Host "  folder : $Root"
