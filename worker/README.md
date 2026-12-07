# เครื่อง AI ในคลินิก (Clinic AI Worker)

เครื่องที่มีการ์ดจอ (ตอนทดลองคือ RTX 3060 12GB) เปิดทิ้งไว้ในคลินิก ทำหน้าที่ "ครัว" อย่างเดียว:
หยิบงานร่าง SOAP จากเว็บบน VPS → ให้ qwen ใน Ollama ร่าง → ส่งร่างกลับ ไม่มีใครต้องนั่งใช้เครื่องนี้

ภาพรวมทั้งระบบ: [docs/AI_WORKER_ARCHITECTURE.md](../docs/AI_WORKER_ARCHITECTURE.md)

## บนเครื่อง AI ต้องมี 3 อย่างรันอยู่

| โปรแกรม | หน้าที่ | พอร์ต (ในเครื่องเท่านั้น) |
|---|---|---|
| Ollama + `qwen2.5:14b` | ตัว AI | 11434 |
| `ai_service` (FastAPI ของโปรเจคนี้) | prompt SOAP, จับคู่ 39 แกน, guardrail | 8088 |
| `worker/clinic_ai_worker.py` | หยิบงานจาก VPS / ส่งผลกลับ | — (เชื่อมต่อออกอย่างเดียว) |

## ติดตั้งครั้งแรก (Windows)

1. ติดตั้ง Ollama แล้วโหลดโมเดล

   ```powershell
   ollama pull qwen2.5:14b
   ```

2. ติดตั้งโค้ดโปรเจคและ Python venv (ใช้ไฟล์เดียวกับ VPS)

   ```powershell
   python -m venv .venv
   .venv\Scripts\pip install -r requirements.txt
   ```

3. สร้าง `.env` ที่ราก โปรเจค สำหรับ `ai_service` ในเครื่องนี้ อย่างน้อย:

   ```
   INTERNAL_API_TOKEN=<สุ่มใหม่ ≥ 32 ตัวอักษร>
   AI_SOAP_PROVIDER=ollama
   AI_MEDIA_PROVIDER=none
   OLLAMA_CHAT_URL=http://127.0.0.1:11434/api/chat
   OLLAMA_MODEL=qwen2.5:14b
   ```

   เครื่องนี้ไม่ต้องมี key ของ Gemini/LINE เพราะไม่ได้คุยกับคนไข้

4. คัดลอก `worker/worker.env.example` เป็น `worker/.env` แล้วกรอก `VPS_URL`, `AI_WORKER_TOKEN` (ค่าเดียวกับบน VPS)
   และ `LOCAL_AI_TOKEN` (ค่าเดียวกับ `INTERNAL_API_TOKEN` ข้อ 3)

5. รัน `ai_service`

   ```powershell
   .venv\Scripts\uvicorn ai_service.main:app --host 127.0.0.1 --port 8088
   ```

6. ตรวจการเชื่อมต่อทั้งสองฝั่ง แล้วเริ่ม worker

   ```powershell
   .venv\Scripts\python worker\clinic_ai_worker.py --check
   ```

   ```powershell
   .venv\Scripts\python worker\clinic_ai_worker.py
   ```

## ฝั่ง VPS

ใน `.env` ของ VPS ตั้ง

```
AI_SOAP_MODE=queue
AI_WORKER_TOKEN=<ค่าเดียวกับ worker/.env>
```

สร้างรหัสด้วย `python -c "import secrets; print(secrets.token_urlsafe(48))"`

## เพราะเปิดเครื่องทิ้งไว้ตลอด

- ต่อสายแลน (เสถียรกว่า Wi-Fi) และต่อ UPS
- BIOS: ตั้ง "Restore on AC Power Loss" = Power On
- ปิด Sleep/Hibernate ของ Windows
- ตั้ง Windows ให้ล็อกอินอัตโนมัติ (งานเปิดเองหลังล็อกอิน)

## ตั้งให้เปิดเองทุกครั้งที่ล็อกอิน

Ollama เปิดเองอยู่แล้วจาก Startup ของตัวติดตั้ง Ollama ส่วน ai_service + worker ตั้งด้วยคำสั่งเดียว (ไม่ต้องใช้สิทธิ์ admin):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File worker\install_autostart.ps1
```

- สร้างงานชื่อ `TSPI Clinic AI` ใน Task Scheduler รัน `worker\start_clinic_ai.ps1` ตอนล็อกอิน
- `start_clinic_ai.ps1` โหลดค่าจาก `worker\.env` (ทั้งของ worker และของ ai_service ในเครื่อง เช่น `INTERNAL_API_TOKEN`,
  `AI_SOAP_PROVIDER=ollama`) รอ Ollama แล้วเปิด ai_service กับ worker แบบซ่อนหน้าต่าง และเปิดใหม่ถ้าตัวใดดับ (ตรวจทุก 30 วินาที)
- log: `logs\clinic_ai\` (launcher.log, ai_service.*.log, worker.*.log)
- เปิดทันทีโดยไม่ต้องล็อกอินใหม่: `Start-ScheduledTask -TaskName 'TSPI Clinic AI'`
- เอาออก: `Unregister-ScheduledTask -TaskName 'TSPI Clinic AI' -Confirm:$false`

ถ้าเครื่องดับ: งานรอในคิวบน VPS หน้าเว็บขึ้น "เครื่อง AI ในคลินิกไม่พร้อม" และพิมพ์ SOAP เองได้ตามปกติ
