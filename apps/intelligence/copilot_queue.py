"""
AI Copilot ผ่านคิวเครื่อง AI ในคลินิก (E3)

ทั้งสองทางเข้า (หน้า AI Physician Copilot และปุ่มลอย "AI Copilot") ใช้ตัวนี้เมื่อ AI_SOAP_MODE=queue:
- ลบตัวตนของคนไข้ออกจากคำถามและบริบท EMR ก่อนใส่คิว (ชื่อ/นามสกุล/HN/เบอร์ + TextDeidentifier)
- สร้าง AIJob ชนิด copilot_answer ให้เครื่อง AI ในคลินิกหยิบไปตอบด้วย /api/ai/cdss/query
- ระหว่างรอ ส่ง SSE comment (": keepalive") กันการเชื่อมต่อหลุด แล้วส่งคำตอบเป็น chunk ตามรูปแบบเดิม
  {"chunk": ..., "done": ...} หน้าเว็บเดิมจึงไม่ต้องเปลี่ยน
- ข้อความสถานะส่งในฟิลด์ "status" (หน้าเว็บแสดงแทนตัวหมุน ไม่ปนกับคำตอบ)
"""

import json
import re
import time
from typing import Any, Dict, Generator, Optional

from django.conf import settings

from intelligence import ai_jobs
from intelligence.models import AIJob

POLL_SECONDS = 2.0
KEEPALIVE_SECONDS = 10.0
CHUNK_CHARS = 80

# บรรทัดหัวบริบทจาก CopilotContextBuilder ("HN: ... | ชื่อ-สกุล: ...") ไม่มีประโยชน์ทางคลินิก ตัดทิ้งทั้งบรรทัด
_IDENTITY_LINE = re.compile(r"^.*(?:\bHN\s*[:：]|ชื่อ\s*-?\s*สกุล|ชื่อผู้ป่วย|เบอร์โทร|โทรศัพท์).*$", re.MULTILINE)


def queue_mode() -> bool:
    return getattr(settings, 'AI_SOAP_MODE', 'direct') == 'queue'


def wait_seconds() -> int:
    return int(getattr(settings, 'AI_COPILOT_WAIT_SECONDS', 240) or 240)


def deidentify(text: str, patient) -> str:
    from clinical.services.report_ai import PrecisionReportAIWriter
    cleaned = _IDENTITY_LINE.sub('', text or '')
    return PrecisionReportAIWriter.deidentify_for_ai(cleaned, patient).strip()


VITAL_LABELS = (('bp_systolic', 'SBP'), ('bp_diastolic', 'DBP'), ('pulse', 'ชีพจร'), ('temperature', 'อุณหภูมิ'),
                 ('spo2', 'SpO2'), ('weight', 'น้ำหนัก'), ('bmi', 'BMI'))


def latest_soap_text(patient) -> str:
    """SOAP + สัญญาณชีพครั้งล่าสุด (บริบทจาก CopilotContextBuilder ไม่มีส่วนนี้ AI จึงตอบไม่ตรงเคส)"""
    if patient is None:
        return ''
    history = patient.histories.filter(is_deleted=False).order_by('-visit_date', '-id').first()
    if history is None:
        return ''
    parts = [f"{label}: {value.strip()[:600]}" for label, value in (
        ('S', history.subjective), ('O', history.objective), ('A', history.assessment), ('P', history.plan))
        if (value or '').strip()]
    vitals = history.vitals if isinstance(history.vitals, dict) else {}
    vital_text = ', '.join(f"{label} {vitals[key]}" for key, label in VITAL_LABELS if vitals.get(key) not in (None, ''))
    if vital_text:
        parts.append(f"สัญญาณชีพ: {vital_text}")
    if not parts:
        return ''
    return f"=== SOAP ล่าสุด ({history.visit_date:%Y-%m-%d}) ===\n" + '\n'.join(parts)


def build_payload(question: str, patient=None, context_text: str = '', knowledge_text: str = '') -> Dict[str, Any]:
    """payload ที่ไปเครื่อง AI: ไม่มีชื่อ/HN/เบอร์ และไม่มี patient_id"""
    soap = latest_soap_text(patient)
    if soap:
        # SOAP ไว้หน้าบริบท: ถ้าบริบทยาวเกินจะโดนตัดท้าย ไม่ใช่ตัด SOAP
        context_text = f"{soap}\n\n{context_text or ''}"
    return {
        'query': deidentify(question, patient)[:2000],
        'context': deidentify(context_text, patient)[:3500],
        'knowledge': deidentify(knowledge_text, patient)[:3000],
    }


def _sse(data: Dict[str, Any]) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def _answer_chunks(text: str) -> Generator[str, None, None]:
    for i in range(0, len(text), CHUNK_CHARS):
        yield _sse({'chunk': text[i:i + CHUNK_CHARS], 'done': False})
    yield _sse({'chunk': '', 'done': True})


def stream_answer(user, question: str, patient=None, context_text: str = '',
                  knowledge_text: str = '', sleep=time.sleep, clock=time.monotonic) -> Optional[Generator[str, None, None]]:
    """
    คืน generator ของ SSE เมื่ออยู่โหมดคิวและเครื่อง AI ออนไลน์ คืน None ถ้าไม่ใช่ (ให้ผู้เรียกใช้ทางเดิม)
    งานสร้างทันทีตอนเรียก (ไม่ใช่ตอนเริ่ม stream) เพื่อให้ปิดหน้าไปแล้วก็ยังมีบันทึกว่าถามอะไร
    """
    if not queue_mode() or not ai_jobs.is_worker_online():
        return None
    payload = build_payload(question, patient, context_text, knowledge_text)
    job = ai_jobs.enqueue(AIJob.Kind.COPILOT_ANSWER, None, user, payload, patient=patient, dedupe=False)
    return _poll(job.pk, sleep, clock)


def _poll(job_id, sleep, clock) -> Generator[str, None, None]:
    yield _sse({'status': 'ส่งคำถามให้เครื่อง AI ในคลินิกแล้ว กำลังคิด… (ประมาณ 30–120 วินาที)', 'done': False})
    started = last_ping = clock()
    deadline = started + wait_seconds()
    while clock() < deadline:
        job = AIJob.objects.filter(pk=job_id).only('status', 'result', 'error').first()
        if job is None or job.status == AIJob.Status.CANCELLED:
            yield from _answer_chunks('⚠️ งานถูกยกเลิก กรุณาส่งคำถามใหม่')
            return
        if job.status == AIJob.Status.DONE:
            yield from _answer_chunks((job.result or {}).get('answer') or '⚠️ เครื่อง AI ตอบกลับว่างเปล่า')
            return
        if job.status == AIJob.Status.FAILED:
            yield from _answer_chunks(f"⚠️ เครื่อง AI ในคลินิกตอบไม่สำเร็จ: {job.error or 'ไม่ทราบสาเหตุ'} กรุณาลองใหม่")
            return
        if clock() - last_ping >= KEEPALIVE_SECONDS:
            last_ping = clock()
            if job.status == AIJob.Status.RUNNING:
                yield _sse({'status': f'เครื่อง AI กำลังคิด… ({int(last_ping - started)} วินาที)', 'done': False})
            else:
                yield ": keepalive\n\n"
        sleep(POLL_SECONDS)
    # หมดเวลา: ยกเลิกงานที่ยังไม่เริ่ม เพื่อไม่ให้เครื่อง AI เสียเวลาตอบคำถามที่ไม่มีใครรอแล้ว
    AIJob.objects.filter(pk=job_id, status=AIJob.Status.QUEUED).update(status=AIJob.Status.CANCELLED)
    yield from _answer_chunks('⚠️ รอเครื่อง AI ในคลินิกนานเกินกำหนด (คิวอาจยาว) กรุณาลองใหม่อีกครั้ง')


OFFLINE_NOTICE = ('⚠️ เครื่อง AI ในคลินิกออฟไลน์ คำตอบด้านล่างเป็นข้อมูลอัตโนมัติจากผัง 39 แกน '
                  '(ไม่ได้ใช้ AI วิเคราะห์) ใช้ประกอบเท่านั้น\n\n')
