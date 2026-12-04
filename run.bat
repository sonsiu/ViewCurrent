@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
if not exist "out\" mkdir "out"
set "PYTHONIOENCODING=utf-8"
set "VIEWCURRENT_SCHEDULED="
if /i "%~1"=="--scheduled" goto scheduled
python collector\collect.py %* 2>"out\last_run.log"
goto collected

:scheduled
set "VIEWCURRENT_SCHEDULED=1"
set "VIEWCURRENT_ARGS="
REM SHIFT leaves %%* unchanged, so forward the remaining arguments individually.
:scheduled_arg
shift /1
if [%1]==[] goto collect
set VIEWCURRENT_ARGS=%VIEWCURRENT_ARGS% %1
goto scheduled_arg

:collect
python collector\collect.py %VIEWCURRENT_ARGS% 2>"out\last_run.log"

:collected
set "VIEWCURRENT_EXIT=%errorlevel%"
set "VIEWCURRENT_LOG_OFFSET=0"
call :replay_stderr %VIEWCURRENT_EXIT% "ViewCurrent collection failed" Collector

python -m collector.analyze 2>>"out\last_run.log"
set "VIEWCURRENT_REPORT_EXIT=%errorlevel%"
call :replay_stderr %VIEWCURRENT_REPORT_EXIT% "ViewCurrent report failed" Analyze
if not "%VIEWCURRENT_REPORT_EXIT%"=="0" goto finish
python -m collector.report 2>>"out\last_run.log"
set "VIEWCURRENT_REPORT_EXIT=%errorlevel%"
call :replay_stderr %VIEWCURRENT_REPORT_EXIT% "ViewCurrent report failed" Report
if "%VIEWCURRENT_REPORT_EXIT%"=="0" if not defined VIEWCURRENT_SCHEDULED start "" "out\report.html"

:finish
if not "%VIEWCURRENT_EXIT%"=="0" exit /b %VIEWCURRENT_EXIT%
exit /b %VIEWCURRENT_REPORT_EXIT%

:replay_stderr
setlocal
set "VIEWCURRENT_STAGE_EXIT=%~1"
set "VIEWCURRENT_TOAST_TITLE=%~2"
set "VIEWCURRENT_STAGE=%~3"
REM Replay stderr and pass the last nonblank line without interpreting it as batch code.
powershell -NoProfile -NonInteractive -Command ^
    "$message = $null;" ^
    "try {" ^
    "    $log = [IO.File]::OpenRead((Join-Path $PWD 'out\last_run.log'));" ^
    "    [void]$log.Seek([long]$env:VIEWCURRENT_LOG_OFFSET, [IO.SeekOrigin]::Begin);" ^
    "    $reader = [IO.StreamReader]::new($log, [Text.Encoding]::UTF8);" ^
    "    while ($null -ne ($line = $reader.ReadLine())) { [Console]::Error.WriteLine($line); if ($line.Trim()) { $message = $line.Trim() } }" ^
    "} catch {} finally { if ($reader) { $reader.Dispose() } elseif ($log) { $log.Dispose() } };" ^
    "if ($env:VIEWCURRENT_STAGE_EXIT -eq '0') { exit };" ^
    "try {" ^
    "    if (-not $message) { $message = $env:VIEWCURRENT_STAGE + ' exited with code ' + $env:VIEWCURRENT_STAGE_EXIT };" ^
    "    if (Test-Path -LiteralPath '.env' -ErrorAction Stop) {" ^
    "        $keyLine = Get-Content -LiteralPath '.env' -Encoding UTF8 -ErrorAction Stop | Where-Object { $_ -cmatch '^\s*YT_API_KEY\s*=' } | Select-Object -First 1;" ^
    "    };" ^
    "    if ($keyLine) {" ^
    "        $key = ($keyLine -split '=', 2)[1].Trim().Trim([char[]]@(34, 39));" ^
    "        if ($key) {" ^
    "            $encoded = [uri]::EscapeDataString($key);" ^
    "            $message = $message.Replace($key, '[redacted]').Replace($encoded, '[redacted]').Replace($encoded.Replace('%20', '+'), '[redacted]');" ^
    "        }" ^
    "    };" ^
    "    if ($message.Length -gt 200) { $message = $message.Substring(0, 197) + '...' };" ^
    "    $quote = [char]34;" ^
    "    $message = $message -replace '(\\*)(\x22)', '$1$1\$2' -replace '(\\+)$', '$1$1';" ^
    "    $start = New-Object Diagnostics.ProcessStartInfo;" ^
    "    $start.FileName = Join-Path $PSHOME 'powershell.exe';" ^
    "    $start.Arguments = '-NoProfile -ExecutionPolicy Bypass -File notify.ps1 -Title ' + $quote + $env:VIEWCURRENT_TOAST_TITLE + $quote + ' -Message ' + $quote + ' ' + $message + $quote;" ^
    "    $start.UseShellExecute = $false; $start.CreateNoWindow = $true;" ^
    "    $toast = [Diagnostics.Process]::Start($start);" ^
    "    if (-not $toast.WaitForExit(5000)) { $toast.Kill() }" ^
    "} catch {}"
endlocal
REM Keep each stage's stderr separate even if it ends without a newline.
for %%I in ("out\last_run.log") do set "VIEWCURRENT_LOG_OFFSET=%%~zI"
exit /b
