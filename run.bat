@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
REM M2 will add report generation.
if not exist "out\" mkdir "out"
set "PYTHONIOENCODING=utf-8"
python collector\collect.py %* 2>"out\last_run.log"
set "VIEWCURRENT_EXIT=%errorlevel%"

REM Replay stderr and pass the last nonblank line without interpreting it as batch code.
powershell -NoProfile -NonInteractive -Command ^
    "$message = $null;" ^
    "Get-Content -LiteralPath 'out\last_run.log' -Encoding UTF8 -ErrorAction SilentlyContinue | ForEach-Object { [Console]::Error.WriteLine($_); if ($_.Trim()) { $message = $_.Trim() } };" ^
    "if ($env:VIEWCURRENT_EXIT -eq '0') { exit };" ^
    "try {" ^
    "    if (-not $message) { $message = 'Collector exited with code ' + $env:VIEWCURRENT_EXIT };" ^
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
    "    $start.Arguments = '-NoProfile -ExecutionPolicy Bypass -File notify.ps1 -Title ' + $quote + 'ViewCurrent collection failed' + $quote + ' -Message ' + $quote + ' ' + $message + $quote;" ^
    "    $start.UseShellExecute = $false; $start.CreateNoWindow = $true;" ^
    "    $toast = [Diagnostics.Process]::Start($start);" ^
    "    if (-not $toast.WaitForExit(5000)) { $toast.Kill() }" ^
    "} catch {}"
exit /b %VIEWCURRENT_EXIT%
