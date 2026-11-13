<#
Runs Retail Vision on this Windows computer, without Docker:
  - the API and dashboard run directly on this PC (http://localhost:3000)
  - data is kept in one file: data\retail-vision.db
  - the camera agent reads a network camera (RTSP) or a USB webcam

Needs Python 3.10+ and Node.js 20.9+.

    powershell -ExecutionPolicy Bypass -File scripts\run-local.ps1
    powershell -ExecutionPolicy Bypass -File scripts\run-local.ps1 -Reconfigure   (change the camera)
    powershell -ExecutionPolicy Bypass -File scripts\run-local.ps1 -SetGoogleVisionKey   (optional scene description)

Ctrl+C stops everything.
#>
param([switch]$Reconfigure, [switch]$SetGoogleVisionKey)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$Root = Split-Path -Parent $PSScriptRoot
$Api = Join-Path $Root "api"
$Edge = Join-Path $Root "edge"
$Web = Join-Path $Root "web"
$Data = Join-Path $Root "data"
$Logs = Join-Path $Data "logs"
$Venv = Join-Path $Root ".venv"
$VenvPython = Join-Path $Venv "Scripts\python.exe"
$Marker = Join-Path $Data "camera-configured"
$ModelUrl = "https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_s.onnx"

function Fail($message) { Write-Host ""; Write-Host "STOPPED: $message" -ForegroundColor Red; exit 1 }
function Step($message) { Write-Host ""; Write-Host "== $message" -ForegroundColor Cyan }
# Windows PowerShell 5 turns anything a program writes to stderr into an error
# when stderr is redirected, so quiet calls run with errors set to "continue".
function Quiet([scriptblock]$block) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $block 2>$null } finally { $ErrorActionPreference = $previous }
}
function Check($what) { if ($LASTEXITCODE -ne 0) { Fail "$what failed (see the messages above)." } }
function PortInUse($port) {
    return [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
}
function WaitFor($url, $name, $log) {
    foreach ($i in 1..60) {
        try { Invoke-WebRequest -UseBasicParsing $url -TimeoutSec 3 | Out-Null; return }
        catch { Start-Sleep -Seconds 1 }
    }
    Fail "The $name did not start. The end of its log ($log):`n$((Get-Content $log -Tail 20 -ErrorAction SilentlyContinue) -join "`n")"
}

# --- prerequisites ----------------------------------------------------------
Step "Checking Python and Node.js"
$Py = $null
foreach ($candidate in @(@("py", "-3"), @("python"))) {
    if (Get-Command $candidate[0] -ErrorAction SilentlyContinue) {
        $rest = @($candidate | Select-Object -Skip 1)
        $version = Quiet { & $candidate[0] @rest -c "import sys; print('%d.%d' % sys.version_info[:2])" }
        if ($LASTEXITCODE -eq 0 -and $version -and [version]$version -ge [version]"3.10") { $Py = $candidate; break }
    }
}
if (-not $Py) { Fail "Python 3.10 or newer is not installed. Get Python 3.12 from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), then open a new PowerShell window and run this again." }

if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    Fail "Node.js is not installed. Get the LTS version from https://nodejs.org/, then open a new PowerShell window and run this again."
}
$nodeVersion = (Quiet { node --version }) -replace "^v", ""
if (-not $nodeVersion -or [version]$nodeVersion -lt [version]"20.9.0") {
    Fail "Node.js $nodeVersion is too old; version 20.9 or newer is needed. Get the LTS version from https://nodejs.org/"
}
foreach ($port in 8000, 3000, 8001) {
    if (PortInUse $port) { Fail "Port $port is already in use. Close the program using it (or a previous run of this script) and try again." }
}
New-Item -ItemType Directory -Force $Data, $Logs | Out-Null

# --- camera -----------------------------------------------------------------
$CameraSource = ""
if ($Reconfigure -or -not (Test-Path $Marker)) {
    Step "Camera"
    Write-Host "Network camera (IMOU, Dahua and most CCTV): enter its IP address, e.g. 192.168.1.50."
    Write-Host "USB webcam on this computer: just press Enter."
    $ip = (Read-Host "Camera IP address").Trim()
    if ($ip) {
        $user = (Read-Host "Camera username [admin]").Trim()
        if (-not $user) { $user = "admin" }
        $secure = Read-Host "Camera password (for IMOU: the safety code on the camera's label, unless you changed it)" -AsSecureString
        $plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
        Write-Host "Stream path: press Enter for IMOU/Dahua, or type the path your camera's manual gives (starting with /)."
        $path = (Read-Host "Stream path [/cam/realmonitor?channel=1&subtype=1]").Trim()
        if (-not $path) { $path = "/cam/realmonitor?channel=1&subtype=1" }
        $CameraSource = "rtsp://{0}:{1}@{2}:554{3}" -f [uri]::EscapeDataString($user), [uri]::EscapeDataString($plain), $ip, $path
        $test = Test-NetConnection -ComputerName $ip -Port 554 -WarningAction SilentlyContinue
        if (-not $test.TcpTestSucceeded) {
            Write-Host "Warning: nothing answered at ${ip}:554. Check the IP address and that this PC is on the same network as the camera." -ForegroundColor Yellow
            Write-Host "Continuing anyway; the agent keeps retrying." -ForegroundColor Yellow
        }
    } else {
        $CameraSource = "webcam:0"
    }
}

# --- Python packages and model ----------------------------------------------
Step "Installing Python packages (the first run downloads about 400 MB)"
if (-not (Test-Path $VenvPython)) {
    $rest = @($Py | Select-Object -Skip 1)
    & $Py[0] @rest -m venv $Venv
    Check "Creating the Python environment"
}
& $VenvPython -m pip install --quiet --disable-pip-version-check -r (Join-Path $Api "requirements.txt") -r (Join-Path $Edge "requirements.txt") tzlocal
Check "Installing the Python packages"

$Model = Join-Path $Edge "models\yolox_s.onnx"
if (-not (Test-Path $Model)) {
    Write-Host "Downloading the person detector (35 MB)"
    New-Item -ItemType Directory -Force (Join-Path $Edge "models") | Out-Null
    Invoke-WebRequest -UseBasicParsing $ModelUrl -OutFile "$Model.part"
    Move-Item -Force "$Model.part" $Model
}

# --- dashboard build --------------------------------------------------------
$commit = ""
if (Get-Command git -ErrorAction SilentlyContinue) { $commit = Quiet { git -C $Root rev-parse HEAD } }
$builtFile = Join-Path $Data "dashboard-built-from"
$built = if (Test-Path $builtFile) { (Get-Content $builtFile -Raw).Trim() } else { "" }
$needBuild = -not (Test-Path (Join-Path $Web ".next\BUILD_ID")) -or -not $commit -or $built -ne $commit
if ($needBuild) {
    Step "Building the dashboard (a few minutes the first time)"
    Push-Location $Web
    try {
        & npm.cmd ci --no-audit --no-fund
        Check "Installing the dashboard's packages"
        & npm.cmd run build
        Check "Building the dashboard"
    } finally { Pop-Location }
    if ($commit) { Set-Content -Path $builtFile -Value $commit }
}

# --- settings shared by the API and setup -----------------------------------
$keyFile = Join-Path $Data "secret.key"
if (-not (Test-Path $keyFile)) {
    Set-Content -Path $keyFile -Value (& $VenvPython -c "import secrets; print(secrets.token_urlsafe(32))")
}
$env:SECRET_KEY = (Get-Content $keyFile -Raw).Trim()
$env:DATABASE_URL = "sqlite:///" + (Join-Path $Data "retail-vision.db").Replace("\", "/")
$env:PYTHONUTF8 = "1"

# Optional: Google Cloud Vision API key for scene description, kept in a file
# (never on the command line, so it does not end up in the shell history).
$visionKeyFile = Join-Path $Data "google-vision.key"
if ($SetGoogleVisionKey) {
    Step "Google Cloud Vision"
    Write-Host "Paste an API key from Google Cloud (APIs & Services > Credentials) with the Cloud Vision API enabled."
    Write-Host "Leave it empty and press Enter to remove the saved key."
    $secureKey = Read-Host "API key" -AsSecureString
    $plainKey = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureKey)).Trim()
    if ($plainKey) { Set-Content -Path $visionKeyFile -Value $plainKey; Write-Host "Saved." }
    elseif (Test-Path $visionKeyFile) { Remove-Item $visionKeyFile; Write-Host "Removed." }
}
if (Test-Path $visionKeyFile) { $env:GOOGLE_VISION_API_KEY = (Get-Content $visionKeyFile -Raw).Trim() }

$Timezone = ""
if ($CameraSource) {
    $Timezone = Quiet { & $VenvPython -c "import tzlocal; print(tzlocal.get_localzone_name() or '')" }
    if ($LASTEXITCODE -ne 0 -or -not $Timezone) { $Timezone = "" }
}

# --- account, store, camera, device token -----------------------------------
Step "Setting up your store"
$env:CAMERA_SOURCE = $CameraSource
$env:STORE_TIMEZONE = $Timezone
Push-Location $Api
try { $output = & $VenvPython -m scripts.setup_local } finally { Pop-Location }
Check "Setting up the store"
# An empty value already deletes an environment variable in PowerShell, so these may be gone.
Remove-Item Env:CAMERA_SOURCE, Env:STORE_TIMEZONE -ErrorAction SilentlyContinue
$line = $output | Where-Object { $_ -like "RV_LOCAL *" } | Select-Object -Last 1
if (-not $line) { Fail "Setup did not return a device token. Output was: $output" }
$info = $line.Substring(9) | ConvertFrom-Json
if ($CameraSource) { Set-Content -Path $Marker -Value (Get-Date -Format o) }

# --- run --------------------------------------------------------------------
Step "Starting the API and dashboard"
$apiLog = Join-Path $Logs "api.log"
$webLog = Join-Path $Logs "dashboard.log"
$processes = @()
try {
    $processes += Start-Process -PassThru -WindowStyle Hidden -WorkingDirectory $Api -FilePath $VenvPython `
        -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000" `
        -RedirectStandardOutput $apiLog -RedirectStandardError "$apiLog.err"
    $processes += Start-Process -PassThru -WindowStyle Hidden -WorkingDirectory $Web -FilePath "node" `
        -ArgumentList "node_modules\next\dist\bin\next", "start", "-H", "127.0.0.1", "-p", "3000" `
        -RedirectStandardOutput $webLog -RedirectStandardError "$webLog.err"
    WaitFor "http://127.0.0.1:8000/health" "API" "$apiLog.err"
    WaitFor "http://127.0.0.1:3000/login" "dashboard" "$webLog.err"

    Step "Running"
    Write-Host "Dashboard:  http://localhost:3000"
    Write-Host "Sign in:    $($info.email)  /  $($info.password)"
    Write-Host "Counts appear about a minute after someone walks through the camera's view."
    Write-Host "Live video and live counts: open Cameras > Camera 1 (Live) or Overview on this PC."
    Write-Host "Draw your own zones under Cameras > Camera 1; the agent picks them up within a minute."
    Write-Host "Press Ctrl+C to stop everything."
    Write-Host ""
    Start-Process "http://localhost:3000"
    $agentLog = Join-Path $Logs "agent.log"
    Push-Location $Edge
    # Errors set to "continue" so that output from the agent can never stop this script.
    $ErrorActionPreference = "Continue"
    try {
        & $VenvPython -m agent.main --api "http://127.0.0.1:8000" --token $info.token --fps 10 `
            --outbox (Join-Path $Data "outbox.sqlite") --log-file $agentLog --sounds-dir (Join-Path $Data "sounds")
        $agentExit = $LASTEXITCODE
    } finally {
        Pop-Location
        $ErrorActionPreference = "Stop"
    }
    if ($agentExit -ne 0) {
        Write-Host ""
        Write-Host "The camera agent stopped unexpectedly (exit code $agentExit). Its log is $agentLog" -ForegroundColor Red
        Write-Host "Last lines of the log:" -ForegroundColor Red
        Get-Content $agentLog -Tail 8 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "  $_" }
        $crash = "$agentLog.crash"
        if ((Test-Path $crash) -and (Get-Item $crash).Length -gt 0) {
            Write-Host "Crash details:" -ForegroundColor Red
            Get-Content $crash -Tail 25 | ForEach-Object { Write-Host "  $_" }
        }
    }
} finally {
    Write-Host "Stopping the API and dashboard"
    foreach ($p in $processes) {
        if ($p -and -not $p.HasExited) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
    }
}
