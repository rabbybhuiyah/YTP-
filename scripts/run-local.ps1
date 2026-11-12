<#
Runs Retail Vision on this Windows computer:
  - database, API and dashboard in Docker Desktop (http://localhost:3000)
  - the camera agent in Python, reading a network camera (RTSP) or a USB webcam

    powershell -ExecutionPolicy Bypass -File scripts\run-local.ps1
    powershell -ExecutionPolicy Bypass -File scripts\run-local.ps1 -Reconfigure   (change the camera)

Ctrl+C stops the agent. The dashboard keeps running; "docker compose down" stops it.
#>
param([switch]$Reconfigure)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$Root = Split-Path -Parent $PSScriptRoot
$Edge = Join-Path $Root "edge"
$Marker = Join-Path $Edge ".camera-configured"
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

# --- prerequisites ----------------------------------------------------------
Step "Checking Docker and Python"
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Fail "Docker Desktop is not installed. Get it from https://www.docker.com/products/docker-desktop/ and run this again."
}
Quiet { docker info } | Out-Null
if ($LASTEXITCODE -ne 0) { Fail "Docker Desktop is installed but not running. Start it, wait until it says 'Engine running', and run this again." }

$Py = $null
foreach ($candidate in @(@("py", "-3"), @("python"))) {
    if (Get-Command $candidate[0] -ErrorAction SilentlyContinue) {
        $rest = @($candidate | Select-Object -Skip 1)
        $version = Quiet { & $candidate[0] @rest -c "import sys; print('%d.%d' % sys.version_info[:2])" }
        if ($LASTEXITCODE -eq 0 -and [version]$version -ge [version]"3.10") { $Py = $candidate; break }
    }
}
if (-not $Py) { Fail "Python 3.10 or newer is not installed. Get Python 3.12 from https://www.python.org/downloads/ (tick 'Add python.exe to PATH') and run this again." }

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

# --- dashboard, API, database -----------------------------------------------
Step "Starting the dashboard and API (the first run builds them and takes several minutes)"
Push-Location $Root
docker compose up -d --build
Check "Starting the Docker services"
Pop-Location

$ready = $false
foreach ($i in 1..90) {
    try { Invoke-WebRequest -UseBasicParsing "http://localhost:8000/health" -TimeoutSec 3 | Out-Null; $ready = $true; break }
    catch { Start-Sleep -Seconds 2 }
}
if (-not $ready) { Fail "The API did not start. Run 'docker compose logs api' in $Root to see why." }

# --- agent environment ------------------------------------------------------
Step "Preparing the camera agent (the first run downloads about 300 MB)"
$VenvPython = Join-Path $Edge ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    $rest = @($Py | Select-Object -Skip 1)
    & $Py[0] @rest -m venv (Join-Path $Edge ".venv")
    Check "Creating the Python environment"
}
& $VenvPython -m pip install --quiet --disable-pip-version-check -r (Join-Path $Edge "requirements.txt") tzlocal
Check "Installing the agent's Python packages"

$Model = Join-Path $Edge "models\yolox_s.onnx"
if (-not (Test-Path $Model)) {
    New-Item -ItemType Directory -Force (Join-Path $Edge "models") | Out-Null
    Invoke-WebRequest -UseBasicParsing $ModelUrl -OutFile "$Model.part"
    Move-Item "$Model.part" $Model
}

$Timezone = ""
if ($CameraSource) {
    $Timezone = Quiet { & $VenvPython -c "import tzlocal; print(tzlocal.get_localzone_name() or '')" }
    if ($LASTEXITCODE -ne 0) { $Timezone = "" }
}

# --- account, store, camera, device token -----------------------------------
Step "Setting up your store"
Push-Location $Root
$output = docker compose exec -T -e "CAMERA_SOURCE=$CameraSource" -e "STORE_TIMEZONE=$Timezone" api python -m scripts.setup_local
Check "Setting up the store"
Pop-Location
$line = $output | Where-Object { $_ -like "RV_LOCAL *" } | Select-Object -Last 1
if (-not $line) { Fail "Setup did not return a device token. Output was: $output" }
$info = $line.Substring(9) | ConvertFrom-Json
if ($CameraSource) { Set-Content -Path $Marker -Value (Get-Date -Format o) }

# --- run --------------------------------------------------------------------
Step "Running"
Write-Host "Dashboard:  http://localhost:3000"
Write-Host "Sign in:    $($info.email)  /  $($info.password)"
Write-Host "Counts appear about a minute after someone walks through the camera's view."
Write-Host "Draw your own zones under Cameras > Camera 1; the agent picks them up within a minute."
Write-Host "Press Ctrl+C to stop the agent."
Write-Host ""
Start-Process "http://localhost:3000"
Push-Location $Edge
try {
    & $VenvPython -m agent.main --api "http://localhost:8000" --token $info.token --outbox (Join-Path $Edge "outbox.sqlite")
} finally {
    Pop-Location
}
