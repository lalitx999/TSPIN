# สถาปัตยกรรม AI: LINE วงนอก + เว็บบน VPS + เครื่อง AI ในคลินิก

> สถานะ: เริ่มพัฒนา 7 ธ.ค. 2026 (PoC) — ตัดสินใจร่วมกับเจ้าของระบบในวันเดียวกัน

## 1. ภาพรวม

```
              ┌──────────────────── VPS (Docker / Ubuntu) ───────────────────┐
คนไข้ ─LINE─> │ ฝั่งไลน์: webhook, กานดาคุย, ถอดเสียง/รูป/วิดีโอ  ──> Gemini API (เสียเงิน)
              │        │                                                     │
              │        ▼                                                     │
              │ PostgreSQL (EMR + แชท + คิวงาน AI)                            │
              │        ▲                                                     │
              │ เว็บ Django  <── หมอ/พยาบาลเปิดจากเครื่องไหนก็ได้              │
              │   ปุ่ม "ให้ AI สรุป SOAP" = สร้าง AIJob ในคิว                    │
              └────────┬─────────────────────────────────────────────────────┘
                       │ ▲  เครื่องคลินิกเชื่อมต่อออกมาเอง (HTTPS + AI_WORKER_TOKEN)
          หยิบงาน ──────┘ │ ส่งร่าง SOAP กลับ
                       ▼ │
              ┌─ เครื่อง AI ในคลินิก (การ์ดจอ) ─────────────────┐
              │ worker/clinic_ai_worker.py                     │
              │   → ai_service (127.0.0.1:8088) → Ollama qwen  │
              └────────────────────────────────────────────────┘
```

## 2. แบ่งงาน AI

| งาน | ทำที่ | ตั้งค่า | ป้ายกำกับในเว็บ |
|---|---|---|---|
| คุยกับคนไข้ในไลน์ (กานดา) | Gemini API | `AI_CHAT_PROVIDER=gemini` | ข้อมูลทั่วไป ไม่ใช่คำวินิจฉัย |
| ถอดเสียง / อ่านรูป / วิดีโอ | Gemini API | `AI_MEDIA_PROVIDER=gemini` (`none` = ไม่ส่งออก) | "ถอดโดย AI ยังไม่ผ่านการตรวจทางคลินิก" |
| ร่าง SOAP ตอนกดปุ่ม | เครื่อง AI ในคลินิก | `AI_SOAP_MODE=queue`, `AI_SOAP_PROVIDER=ollama` | "AI ร่าง ต้องตรวจทาน" |

รูป/วิดีโอ/เสียงจาก LINE: เมื่อเปิด `LINE_MEDIA_DESCRIBE_ENABLED` (รูป, วิดีโอ ≤ 18 MB) และ `LINE_VOICE_TRANSCRIBE_ENABLED` (เสียง)
Gemini ถอดเป็นข้อความ ลบข้อมูลระบุตัวตนอีกชั้น แล้วเก็บไว้กับข้อความนั้นในรอบแชท — ร่าง SOAP จึงได้เนื้อหาไปด้วย
พร้อมป้าย "ถอดโดย AI ยังไม่ผ่านการตรวจทางคลินิก" ทั้งในหน้าแชทและในข้อความที่ส่งให้เครื่อง AI ทั้งสองค่าปิดไว้เป็นค่าเริ่มต้น

หน้าซักประวัติที่คลินิก (ตัดสินใจ 7 ธ.ค. 2026 — คงไว้ก่อน ทบทวนเมื่อได้เครื่อง AI ใหม่ที่ VRAM มากขึ้น):
- ปุ่ม "พูด" ใช้ Web Speech API ของเบราว์เซอร์ — บน Chrome เสียงถูกส่งไปถอดที่ Google
- รูปที่ถ่ายในคลินิกให้ Gemini บรรยาย (เบลอหน้า/ลบ EXIF ก่อน) แทน vision model ในเครื่อง
- ทางเลือกในอนาคต: Whisper + vision model (เช่น qwen2.5vl) บนเครื่อง AI ผ่านคิวเดียวกัน

หลักการ: Gemini เห็นเฉพาะสิ่งที่คนไข้ส่งมาในไลน์ การวิเคราะห์ทางคลินิก (SOAP, 39 แกน) ทำในเครื่องของคลินิก
ระบบนี้ **ไม่ใช่ "Local 100%"** เพราะข้อความผ่าน LINE และเก็บบน VPS — นโยบายควรเขียนว่า
"ร่างทางคลินิกไม่ส่งให้ผู้ให้บริการ AI ภายนอก" และต้องขอความยินยอมเรื่องการส่งสื่อให้ Gemini ตอนลงทะเบียน

## 3. ลำดับงานร่าง SOAP (AI_SOAP_MODE=queue)

1. บุคลากรปลดล็อกกล่องแชท กด "ให้ AI สรุป SOAP"
   → `services_intake.request_ai_summary` สร้าง `AIJob` (payload = บทสนทนาที่ผ่าน `TextDeidentifier` แล้ว ไม่มีชื่อ/HN)
   กดซ้ำระหว่างรอ ไม่เข้าคิวซ้ำ
2. หน้าเว็บแสดง "รอคิว / กำลังร่าง" และถาม `/clinical/intake/<id>/ai-status/` ทุก 4 วินาที
3. worker ถาม `POST /ai-worker/claim/` ทุก 5 วินาที (ได้ 204 = ไม่มีงาน) — การถามนี้คือการรายงานตัวว่าออนไลน์
4. worker ส่ง payload ให้ `ai_service` ในเครื่อง (`/api/ai/soap`) ซึ่งใช้ Ollama + จับคู่ 39 แกน + guardrail เดิม
5. worker ส่งผล `POST /ai-worker/jobs/<id>/result/`
   → `services_intake.apply_soap_result` ใส่ร่างลงกล่อง (ไม่ใส่ถ้าเป็น fallback หรือกล่องบันทึกเข้าเวชระเบียนไปแล้ว)
6. หน้าเว็บโหลดใหม่เอง (ถ้ายังไม่ได้พิมพ์ SOAP เอง) บุคลากรตรวจ/แก้ แล้วกด "บันทึกเข้าเวชระเบียน" → PostgreSQL บน VPS
   ร่างจาก AI **ไม่ถูกบันทึกเข้าเวชระเบียนอัตโนมัติ**

`AI_SOAP_MODE=direct` (ค่าเริ่มต้น) ยังทำงานแบบเดิม: เว็บเรียก `ai_service` ตรงและรอผล

### ซักประวัติที่คลินิก (หน้าแฟ้มคนไข้) — งานชนิด `visit_soap`

1. กด "ให้ AI สรุป SOAP" → ถ้ามีรูป: Django ส่งรูปให้ `ai_service` บน VPS (`/api/ai/visit/describe-images`)
   ให้ Gemini บรรยายเป็นข้อความ (เบลอหน้า/ลบ EXIF ก่อน) แสดงในฟอร์มพร้อมป้าย "ถอดโดย AI ยังไม่ผ่านการตรวจทางคลินิก"
2. ข้อความซักประวัติ (ลบตัวตนแล้ว) + สัญญาณชีพ + คำบรรยายรูป เข้าคิว — **ไฟล์รูปไม่ถูกส่งไปเครื่อง AI**
3. worker ส่งให้ `ai_service` ในเครื่อง (`/api/ai/visit/soap` ช่อง `image_notes`) → Ollama ร่าง SOAP
4. ฟอร์มถาม `/doctor/patients/<id>/visit/ai-status/` ทุก 3 วินาที เสร็จแล้วเติม SOAP ให้ตรวจทาน
5. กด "กรอก SOAP เอง" ระหว่างรอ = ยกเลิกงานในคิว ร่างที่มาทีหลังถูกทิ้ง ไม่ทับที่พิมพ์ไว้

### ร่างคะแนน 39 แกน (หน้า 39 แกน `?auto_ai=1`) — งานชนิด `axes_suggest`

1. เปิดหน้า 39 แกนด้วย `auto_ai=1` → `copilot.request_axes_suggestion` สร้างงาน (ผูกกับคนไข้ ไม่ผูกกล่อง)
   payload = SOAP ล่าสุด + สัญญาณชีพ + ยา/แพ้ยา/โรคประจำตัว + ผลแล็บ (ลบตัวตนแล้ว ไม่มีชื่อ/HN)
2. หน้าแสดง "รอคิว" และถาม `/clinical/axes/ai-status/?patient_id=` ทุก 4 วินาที
3. worker ส่งให้ `ai_service` ในเครื่อง (`/api/ai/clinical/suggest-axes`) → Ollama
4. VPS ตรวจรูปแบบผล (คะแนน 0–100 เฉพาะแกน 1–39, เหตุผลสั้น) เก็บใน `AIJob.result['axes']`
5. หน้าโหลดใหม่เป็น `?ai_job=<id>` เติมคะแนนในฟอร์มให้แพทย์ตรวจ แล้วกด "บันทึกคะแนน" เอง
   (โหลดได้เฉพาะงานของคนไข้คนเดียวกัน ที่เสร็จแล้ว และไม่เก่ากว่า 24 ชั่วโมง)

### AI Copilot (หน้า AI Physician + ปุ่มลอย) — งานชนิด `copilot_answer`

1. แพทย์ส่งคำถาม → `intelligence/copilot_queue.stream_answer` ตัดบรรทัด HN/ชื่อ-สกุลออกจากบริบท EMR
   แล้วลบชื่อ/นามสกุล/HN/เบอร์ของคนไข้คนนี้ + `TextDeidentifier` ทั้งคำถาม บริบท และเอกสารคลังความรู้
   payload = `{query, context, knowledge}` ไม่มี patient_id (คำถามแต่ละข้อเป็นงานใหม่ ไม่รวมงานซ้ำ)
2. การเชื่อมต่อ SSE เดิมเปิดค้าง: ส่ง `status` ทุก ~10 วินาที / `: keepalive` ระหว่างรอคิว และเช็กฐานข้อมูลทุก 2 วินาที
3. worker ส่งให้ `ai_service` ในเครื่อง (`/api/ai/cdss/query`) → Ollama (คลังความรู้ TSPI + ตัวตรวจชื่อแกน/โดเมน)
4. คำตอบเก็บใน `AIJob.result['answer']` แล้วส่งกลับหน้าเว็บเป็น chunk รูปแบบเดิม
5. รอเกิน `AI_COPILOT_WAIT_SECONDS` (240) = แจ้งหมดเวลา และยกเลิกงานที่ยังไม่เริ่ม
6. เครื่อง AI ออฟไลน์ = ใช้คำตอบแม่แบบเดิม พร้อมขึ้นต้นว่า "ไม่ได้ใช้ AI วิเคราะห์"

## 4. ความทนทาน

| เหตุการณ์ | ผล |
|---|---|
| เครื่อง AI ดับ / เน็ตคลินิกหลุด | งานรอในคิว หน้าเว็บขึ้น "เครื่อง AI ในคลินิกไม่พร้อม" พิมพ์ SOAP เองได้ |
| Ollama/ai_service ในเครื่องไม่พร้อม | worker ไม่หยิบงาน (ตรวจ `/health` และ Ollama `/api/tags` ก่อน) |
| เครื่องดับกลางงาน | งาน `running` เกิน `AI_JOB_STALE_MINUTES` ถูกปล่อยกลับคิว ครบ `AI_JOB_MAX_ATTEMPTS` แล้วเป็น `failed` |
| ผลมาช้าหลังงานถูกปล่อยกลับคิว | VPS ตอบ 409 ทิ้งผลนั้น (ตรวจ `worker_id` ทุกครั้ง) |
| บุคลากรบันทึกเองก่อนร่างมาถึง | ร่างถูกทิ้ง ไม่เขียนทับ งานเป็น `failed` |
| มี worker หลายเครื่อง | PostgreSQL `SELECT … FOR UPDATE SKIP LOCKED` กันไม่ให้หยิบงานเดียวกัน |

## 5. ความปลอดภัย

- worker เชื่อมต่อออกอย่างเดียว: คลินิกไม่เปิดพอร์ต ไม่ต้องมี IP สาธารณะ
- `AI_WORKER_TOKEN` ≥ 32 ตัวอักษร เทียบแบบ constant-time; ไม่ตั้ง/สั้น = ปฏิเสธทุกคำขอ (fail closed)
- worker ไม่แตะ PostgreSQL โดยตรง (พอร์ต 5432 ไม่เปิดออกอินเทอร์เน็ต) คุยผ่าน API 2 เส้นเท่านั้น
- payload ไม่มีชื่อ/HN/เบอร์ (ผ่าน `TextDeidentifier`); `AIJob.result` เก็บแค่ข้อมูลประกอบการตรวจสอบ ไม่เก็บร่าง SOAP ซ้ำ
- worker บังคับ `https://` ยกเว้น localhost
- ทุกขั้นมี AuditLog: `AI_JOB_QUEUED`, `AI_JOB_DONE`, `AI_JOB_FAILED`, `INTAKE_AI_SUMMARY_CREATED`
- แนะนำเพิ่ม (ยังไม่ทำ): จำกัด IP ของ `/ai-worker/` ใน nginx หรือให้วิ่งผ่าน Tailscale

## 6. ไฟล์ที่เกี่ยวข้อง

| ไฟล์ | หน้าที่ |
|---|---|
| `apps/intelligence/models.py` (`AIJob`) + `migrations/0006_ai_job.py` | ตารางคิว |
| `apps/intelligence/ai_jobs.py` | สร้าง/หยิบ/ปิดงาน, ปล่อยงานค้าง, สถานะ worker |
| `apps/intelligence/views_worker.py`, `urls_worker.py` | API `/ai-worker/` |
| `apps/clinical/services_intake.py` | `request_ai_summary`, `build_soap_payload`, `apply_soap_result`, ป้ายข้อความถอดจากสื่อ |
| `apps/clinical/views_intake.py`, `templates/clinical/intake/detail.html` | ปุ่ม/สถานะ/ถามซ้ำ |
| `ai_service/config.py` (`AI_MEDIA_PROVIDER`) | แยกการถอดสื่อออกจาก SOAP_PROVIDER |
| `worker/clinic_ai_worker.py`, `worker/README.md` | โปรแกรมบนเครื่อง AI ในคลินิก |
| `apps/intelligence/test_ai_jobs.py` | เทสต์ |

## 7. ยังไม่ได้ทำ (ขั้นต่อไป)

- เปิด `LINE_VOICE_TRANSCRIBE_ENABLED` และ `LINE_MEDIA_DESCRIBE_ENABLED` บน VPS หลังคลินิกอนุมัติและเพิ่มข้อความยินยอมตอนลงทะเบียน
- งาน CDSS / จับคู่ 39 แกนแบบเต็ม (`/api/ai/cdss/query`) ยังไม่ได้ย้ายเข้าคิว
- ตั้ง worker เป็น Windows service / Task Scheduler
- วัดเวลาและคุณภาพร่าง SOAP บน RTX 3060 กับเคสจริง ก่อนตัดสินใจสเปกเครื่องใหม่
