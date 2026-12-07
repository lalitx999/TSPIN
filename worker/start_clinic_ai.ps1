# ==============================================================================
# เปิดเครื่อง AI ในคลินิก: ai_service (127.0.0.1:8088) + worker และคอยเปิดใหม่ถ้าตัวใดดับ
# ตั้งให้รันเองตอนล็อกอินด้วย worker\install_autostart.ps1 (Ollama เปิดเองจาก Startup ของ Ollama อยู่แล้ว)
# ค่าตั้งทั้งหมดอ่านจาก worker\.env (ห้าม commit) ดู worker\README.md
# log อยู่ที่ logs\clinic_ai\
# ==============================================================================
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$envFile = Join-Path $PSScriptRoot '.env'
$logDir = Join-Path $root 'logs\clinic_ai'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$launcherLog = Join-Path $logDir 'launcher.log'

function Write-LauncherLog([string]$message) {
    "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $message" | Out-File -FilePath $launcherLog -Append -Encoding utf8
}

# เปิดได้ทีละชุดเดียว (กันล็อกอินซ้ำหรือกดรันซ้ำแล้วแย่งพอร์ต 8088)
$mutex = New-Object System.Threading.Mutex($false, 'Local\TSPI-Clinic-AI-Launcher')
if (-not $mutex.WaitOne(0)) {
    Write-LauncherLog 'มีตัวเปิดทำงานอยู่แล้ว ออก'
    exit 0
}

if (-not (Test-Path $envFile)) {
    Write-LauncherLog "ไม่พบ $envFile — สร้างจาก worker\worker.env.example ก่อน"
    exit 1
}
foreach ($line in Get-Content -Path $envFile -Encoding UTF8) {
    if ($line -match '^\s*#' -or $line -notmatch '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$') { continue }
    $value = $Matches[2].Trim().Trim('"').Trim("'")
    [Environment]::SetEnvironmentVariable($Matches[1], $value, 'Process')
}

$python = Join-Path $root '.venv\Scripts\python.exe'
$ollamaUrl = if ($env:OLLAMA_URL) { $env:OLLAMA_URL.TrimEnd('/') } else { 'http://127.0.0.1:11434' }

function Test-Ollama {
    try { Invoke-RestMethod -Uri "$ollamaUrl/api/tags" -TimeoutSec 5 | Out-Null; return $true } catch { return $false }
}

# รอ Ollama (เปิดเองจาก Startup) สูงสุด 3 นาที ถ้ายังไม่ขึ้นลองสั่ง ollama serve เอง
for ($i = 0; $i -lt 36 -and -not (Test-Ollama); $i++) { Start-Sleep -Seconds 5 }
if (-not (Test-Ollama)) {
    $ollamaExe = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
    if (Test-Path $ollamaExe) {
        Write-LauncherLog 'Ollama ยังไม่ขึ้น สั่ง ollama serve'
        Start-Process -FilePath $ollamaExe -ArgumentList 'serve' -WindowStyle Hidden
    }
}

function Start-Component([string]$name, [string[]]$arguments) {
    Write-LauncherLog "เปิด $name"
    return Start-Process -FilePath $python -ArgumentList $arguments -WorkingDirectory $root -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $logDir "$name.out.log") -RedirectStandardError (Join-Path $logDir "$name.err.log")
}

$components = [ordered]@{
    'ai_service' = @('-m', 'uvicorn', 'ai_service.main:app', '--host', '127.0.0.1', '--port', '8088')
    'worker'     = @('-u', 'worker\clinic_ai_worker.py')
}
$processes = @{}
Write-LauncherLog 'เริ่มเครื่อง AI ในคลินิก'

# คอยดูทุก 30 วินาที ตัวไหนดับเปิดใหม่ (worker ตรวจเองว่า ai_service/Ollama พร้อมก่อนหยิบงาน)
while ($true) {
    foreach ($name in $components.Keys) {
        $proc = $processes[$name]
        if ($null -eq $proc -or $proc.HasExited) {
            if ($null -ne $proc) { Write-LauncherLog "$name ดับ (exit $($proc.ExitCode))" }
            $processes[$name] = Start-Component $name $components[$name]
            if ($name -eq 'ai_service') { Start-Sleep -Seconds 10 }  # ให้ ai_service โหลดคลังความรู้ก่อน worker เริ่ม
        }
    }
    Start-Sleep -Seconds 30
}
