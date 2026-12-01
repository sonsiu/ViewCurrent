@echo off
setlocal
if /i "%~1"=="on" goto toggle
if /i "%~1"=="off" goto toggle
if /i "%~1"=="status" goto toggle
echo Usage: task.bat on^|off^|status
exit /b 2

:toggle
set "VIEWCURRENT_TASK_MODE=%~1"
set "VIEWCURRENT_TASK_ROOT=%~dp0."
powershell -NoProfile -Command ^
    "$ErrorActionPreference = 'Stop';" ^
    "$name = 'ViewCurrent Collector';" ^
    "function Find-CollectorTask { try { Get-ScheduledTask -TaskName $name -TaskPath '\' } catch { if ($_.CategoryInfo.Category -ne 'ObjectNotFound') { throw } } };" ^
    "$task = Find-CollectorTask;" ^
    "switch ($env:VIEWCURRENT_TASK_MODE) {" ^
    "  'on' {" ^
    "    $user = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value;" ^
    "    $root = [Security.SecurityElement]::Escape((Get-Item -LiteralPath $env:VIEWCURRENT_TASK_ROOT).FullName);" ^
    "    $exe = [Security.SecurityElement]::Escape((Join-Path $PSHOME 'powershell.exe'));" ^
    "    $script = '$process = Start-Process -FilePath $env:ComSpec -ArgumentList ''/d /c .\run.bat'' -WindowStyle Hidden -Wait -PassThru; exit $process.ExitCode';" ^
    "    $arguments = '-NoProfile -WindowStyle Hidden -Command ' + [char]34 + $script + [char]34;" ^
    "    $xml = '<Task version={0} xmlns={1}>' -f ('{0}1.2{0}' -f [char]34), ('{0}http://schemas.microsoft.com/windows/2004/02/mit/task{0}' -f [char]34);" ^
    "    $xml += '<Triggers><LogonTrigger><Repetition><Interval>PT3H</Interval></Repetition><UserId>{0}</UserId></LogonTrigger></Triggers>' -f $user;" ^
    "    $xml += '<Principals><Principal id={0}Collector{0}><UserId>{1}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>' -f [char]34, $user;" ^
    "    $xml += '<Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><ExecutionTimeLimit>PT1H</ExecutionTimeLimit><Enabled>true</Enabled></Settings>';" ^
    "    $xml += '<Actions Context={0}Collector{0}><Exec><Command>{1}</Command><Arguments>{2}</Arguments><WorkingDirectory>{3}</WorkingDirectory></Exec></Actions></Task>' -f [char]34, $exe, [Security.SecurityElement]::Escape($arguments), $root;" ^
    "    Register-ScheduledTask -TaskName $name -TaskPath '\' -Xml $xml -Force | Out-Null;" ^
    "  }" ^
    "  'off' { if ($task) { Disable-ScheduledTask -InputObject $task | Out-Null } }" ^
    "};" ^
    "$task = Find-CollectorTask;" ^
    "if ($task) { $info = Get-ScheduledTaskInfo -InputObject $task; [pscustomobject]@{State = $task.State; LastRunTime = $info.LastRunTime; NextRunTime = $info.NextRunTime} | Format-List }" ^
    "else { 'ViewCurrent Collector is not registered.' }"
exit /b %errorlevel%
