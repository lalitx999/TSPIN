# ==============================================================================
# ตั้งให้เครื่อง AI ในคลินิกเปิดเองทุกครั้งที่ผู้ใช้นี้ล็อกอิน (ไม่ต้องใช้สิทธิ์ admin)
#   powershell -ExecutionPolicy Bypass -File worker\install_autostart.ps1
# เอาออก: Unregister-ScheduledTask -TaskName 'TSPI Clinic AI' -Confirm:$false
# หมายเหตุ: ทำงานหลังล็อกอิน ถ้าอยากให้ทำงานหลังไฟดับโดยไม่มีคนมาล็อกอิน ให้ตั้ง Windows ให้ล็อกอินอัตโนมัติ
# ==============================================================================
$taskName = 'TSPI Clinic AI'
$script = Join-Path $PSScriptRoot 'start_clinic_ai.ps1'
$user = "$env:USERDOMAIN\$env:USERNAME"

$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew -StartWhenAvailable
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
    -Description 'TSPI: ai_service + worker ของเครื่อง AI ในคลินิก (worker\README.md)' -Force | Out-Null
Write-Output "ตั้ง '$taskName' แล้ว: จะเปิดเองทุกครั้งที่ $user ล็อกอิน"
