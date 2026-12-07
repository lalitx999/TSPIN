"""
รอบซักประวัติ (Intake Session) แบบเบา: ใช้ Box หนึ่งกล่องต่อหนึ่งรอบการคุย

- DRAFT  = กำลังคุย ข้อความ/รูป/เสียงใหม่ (และคำตอบของ AI ใน LINE) ต่อเข้ากล่องเดิม
- DONE   = จบรอบแล้ว (LINE: บอทปิดหรือเงียบเกินเวลา) รอบุคลากรเปิดดู
- REVIEWED = บันทึกเข้าเวชระเบียน (PatientHistory) แล้ว ล็อกไม่ให้บันทึกซ้ำ

AI สรุป SOAP ทำเมื่อบุคลากรกดปุ่มเท่านั้น (ประหยัดค่า AI และไม่สรุปกล่องที่ไม่มีใครเปิด)
"""

import logging
from datetime import timedelta
from typing import Any, Dict, Optional, Tuple

import httpx
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import AuditLog
from ai_service.sanitizer import TextDeidentifier
from clinical.models import Box
from intelligence import ai_budget
from patients.models import PatientHistory

logger = logging.getLogger('tspi.clinical.intake')

# รอบที่เงียบเกินนี้จะถูกปิดเมื่อมีข้อความใหม่เข้ามา แล้วเปิดรอบใหม่ (ไม่ต้องมีตัวจับเวลา)
SESSION_IDLE_LIMIT = timedelta(hours=24)
SOAP_FIELDS = ('subjective', 'objective', 'assessment', 'plan')
MEDIA_LABELS = {'image': 'รูปภาพ', 'audio': 'ข้อความเสียง', 'video': 'วิดีโอ', 'file': 'ไฟล์'}
SENDER_LABELS = {'patient': 'ผู้ป่วย', 'bot': 'ผู้ช่วย AI', 'staff': 'บุคลากร'}


def line_idle_limit() -> timedelta:
    return timedelta(minutes=settings.LINE_BOT_IDLE_MINUTES)


def build_anonymous_patient_context(patient) -> Dict[str, Any]:
    """
    สรุปบริบททางคลินิกแบบไม่ระบุตัวตน (Zero-PII) สำหรับให้ AI ช่วยสนทนาได้ตรงจุด
    ไม่ใส่ชื่อ นามสกุล HN เบอร์โทร หรือเลขบัตร
    """
    if not patient:
        return {}
    from patients.models import Appointment
    ctx: Dict[str, Any] = {}
    gender_map = {'M': 'ชาย', 'F': 'หญิง'}
    if getattr(patient, 'gender', None) in gender_map:
        ctx['gender'] = gender_map[patient.gender]
    if getattr(patient, 'age', None) is not None:
        ctx['age'] = patient.age
    for field, key in (('allergies', 'allergies'), ('medical_history', 'medical_history'),
                       ('current_medications', 'current_medications')):
        val = str(getattr(patient, field, '') or '').strip()
        if val:
            ctx[key] = TextDeidentifier.sanitize(val)['sanitized_text'][:400]
    appt = (
        Appointment.objects.filter(
            patient=patient,
            status__in=['scheduled', 'confirmed'],
            appointment_date__gte=timezone.localdate(),
        )
        .order_by('appointment_date', 'appointment_time')
        .first()
    )
    if appt:
        t_str = appt.appointment_time.strftime('%H:%M') if appt.appointment_time else ''
        ctx['upcoming_appointment'] = f"{appt.appointment_date:%d/%m/%Y} {t_str}".strip()
    return ctx


def open_session(patient, source: str) -> Box:
    """คืนกล่องที่ยังคุยอยู่ของผู้ป่วยในช่องทางนี้ หรือเปิดกล่องใหม่ (LINE ใช้เวลาเงียบเดียวกับที่บอทปิดเอง)"""
    idle_limit = line_idle_limit() if source == Box.Source.LINE else SESSION_IDLE_LIMIT
    box = Box.objects.filter(patient=patient, source=source, status=Box.Status.DRAFT).order_by('-created_at').first()
    if box and box.last_activity_at and timezone.now() - box.last_activity_at > idle_limit:
        close_session(box, reason='idle')
        box = None
    if box is None:
        box = Box.objects.create(
            patient=patient,
            source=source,
            status=Box.Status.DRAFT,
            contents={'messages': [], 'soap': {}, 'soap_source': 'none'},
            last_activity_at=timezone.now(),
        )
    return box


def append_message(box: Box, kind: str, text: str = '', media: Optional[Dict[str, Any]] = None,
                   sender: str = 'patient', external_id: str = '', red_flag: bool = False,
                   has_symptoms: bool = False) -> Box:
    """ต่อข้อความ/ไฟล์เข้ากล่อง (เก็บต้นฉบับ ไม่ sanitize เพราะเป็นข้อมูลให้บุคลากรอ่าน)"""
    contents = dict(box.contents or {})
    messages = list(contents.get('messages', []))
    if external_id and any(m.get('external_id') == external_id for m in messages):
        return box  # LINE retry ส่ง event ซ้ำ
    messages.append({
        'at': timezone.now().isoformat(),
        'sender': sender,
        'kind': kind,
        'text': text,
        'media': media,
        'external_id': external_id,
    })
    contents['messages'] = messages
    if red_flag:
        contents['red_flag'] = True
    if red_flag or has_symptoms:
        contents['has_symptoms'] = True  # ให้หมอเห็นรอบที่มีเรื่องอาการก่อนรอบที่คุยทั่วไป
    box.contents = contents
    box.last_activity_at = timezone.now()
    box.save(update_fields=['contents', 'last_activity_at', 'signature'])
    return box


def close_session(box: Box, reason: str = 'patient_done') -> Box:
    if box.status == Box.Status.DRAFT:
        contents = dict(box.contents or {})
        contents['closed_reason'] = reason
        box.contents = contents
        box.status = Box.Status.DONE
        box.processed_at = timezone.now()
        box.save(update_fields=['contents', 'status', 'processed_at', 'signature'])
    return box


def end_line_session(patient, reason: str) -> None:
    """จบรอบแชท LINE ที่ค้างอยู่ รอบที่ยังไม่มีข้อความทิ้งไป ไม่ให้รกรายการของหมอ"""
    if not patient:
        return
    for box in Box.objects.filter(patient=patient, source=Box.Source.LINE, status=Box.Status.DRAFT):
        if (box.contents or {}).get('messages'):
            close_session(box, reason=reason)
        else:
            box.delete()


CARE_TYPES = {
    'clinic': 'นัดพบแพทย์ที่คลินิก',
    'telemedicine': 'ปรึกษาแพทย์ทางไกล',
}


def mark_care_request(box: Box, care_type: str) -> bool:
    """บันทึกคำขอพบแพทย์ลงกล่อง คืน False ถ้ารับเรื่องแบบเดียวกันไว้แล้ว เพื่อไม่แจ้งทีมซ้ำ"""
    contents = dict(box.contents or {})
    if (contents.get('care_request') or {}).get('type') == care_type:
        return False
    contents['care_request'] = {'type': care_type, 'label': CARE_TYPES[care_type], 'at': timezone.now().isoformat()}
    contents['has_symptoms'] = True
    box.contents = contents
    box.last_activity_at = timezone.now()
    box.save(update_fields=['contents', 'last_activity_at', 'signature'])
    return True


def needs_doctor_q() -> Q:
    """รอบที่หมอควรอ่าน: มีเรื่องอาการหรือฉุกเฉิน (รอบ LINE ที่คุยทั่วไปแยกไว้อีกแท็บ) ช่องทางอื่นนับทุกรอบ"""
    return Q(contents__has_symptoms=True) | Q(contents__red_flag=True) | ~Q(source=Box.Source.LINE)


def close_idle_line_sessions() -> None:
    """ปิดรอบ LINE ที่เงียบเกินเวลา ก่อนแสดงรายการให้หมอ (ไม่ต้องมี cron: คนที่ไม่กลับมาคุยก็ถูกปิดตอนหมอเปิดดู)"""
    cutoff = timezone.now() - line_idle_limit()
    for box in Box.objects.filter(source=Box.Source.LINE, status=Box.Status.DRAFT, last_activity_at__lt=cutoff)[:200]:
        close_session(box, reason='idle')


# ป้ายกำกับข้อความที่ AI ภายนอก (Gemini) ถอดจากสื่อ: ยังไม่มีบุคลากรตรวจ ไม่ใช่ข้อมูลทางคลินิกที่ยืนยันแล้ว
MEDIA_TRANSCRIPT_LABEL = 'ถอดโดย AI ยังไม่ผ่านการตรวจทางคลินิก'


def transcript_text(box: Box) -> str:
    lines = []
    for m in (box.contents or {}).get('messages', []):
        who = SENDER_LABELS.get(m.get('sender'), 'ผู้ป่วย')
        if m.get('kind') == 'text' and m.get('text'):
            lines.append(f"{who}: {m['text']}")
        elif m.get('kind') != 'text':
            label = MEDIA_LABELS.get(m.get('kind'), 'ไฟล์')
            if (m.get('text') or '').strip():
                # เช่น ข้อความเสียงที่ถอดแล้ว: ส่งเนื้อหาให้ AI ร่าง SOAP ด้วย พร้อมป้ายว่ายังไม่ตรวจทาน
                lines.append(f"{who}: [{label} — {MEDIA_TRANSCRIPT_LABEL}] {m['text'].strip()}")
            else:
                lines.append(f"{who}: [ส่ง{label}]")
    return "\n".join(lines)


def sanitize_media_text(text: str, limit: int = 4000) -> str:
    """คำบรรยายสื่อจาก AI ภายนอก: ลบข้อมูลระบุตัวตนที่อาจอ่านได้จากรูป (เช่น ชื่อบนใบแล็บ) และจำกัดความยาว"""
    cleaned = TextDeidentifier.sanitize((text or '').strip())['sanitized_text'].strip()
    return cleaned[:limit]


def build_soap_payload(box: Box) -> Optional[Dict[str, Any]]:
    """ข้อมูลที่ส่งให้ AI ร่าง SOAP: บทสนทนาที่ลบข้อมูลระบุตัวตนแล้วเท่านั้น (None = ยังไม่มีข้อความ)"""
    raw = transcript_text(box)
    if not raw.strip():
        return None
    return {'complaint': TextDeidentifier.sanitize(raw)['sanitized_text']}


def request_ai_summary(box: Box, user) -> Tuple[bool, str, bool]:
    """
    จุดเดียวที่ปุ่ม "ให้ AI สรุป SOAP" เรียก คืน (สำเร็จ, ข้อความ error, เข้าคิวหรือไม่)
    AI_SOAP_MODE=queue: สร้างงานให้เครื่อง AI ในคลินิกมาหยิบ (ผลมาทีหลัง)
    AI_SOAP_MODE=direct: เรียก ai_service ตรงแบบเดิม (ผลมาทันที)
    """
    if getattr(settings, 'AI_SOAP_MODE', 'direct') == 'queue':
        from intelligence import ai_jobs
        payload = build_soap_payload(box)
        if payload is None:
            return False, 'ยังไม่มีข้อความในกล่องนี้', False
        ai_jobs.enqueue_intake_soap(box, user, payload)
        return True, '', True
    ok, error = summarize_with_ai(box, user)
    return ok, error, False


def apply_soap_result(box: Box, data: Dict[str, Any], user, gateway_label: str = '') -> Tuple[bool, str]:
    """
    นำร่าง SOAP จาก AI (direct หรือจาก worker) ใส่กล่อง ใช้ร่วมกันทั้งสองทาง
    ถ้า AI ไม่ตอบจริง (fallback) จะไม่บันทึกร่าง เพื่อไม่ให้แม่แบบถูกมองว่าเป็นผล AI
    """
    if not data.get('success') or data.get('is_fallback') or not isinstance(data.get('soap'), dict):
        AuditLog.objects.create(user=user, action='INTAKE_AI_SUMMARY_FAILED', model='Box', object_id=str(box.id),
                                changes={'gateway': data.get('gateway', ''), 'is_fallback': data.get('is_fallback')})
        return False, 'AI สรุปไม่สำเร็จในขณะนี้ กรุณาอ่านจากบทสนทนาต้นฉบับ หรือลองใหม่ภายหลัง'

    with transaction.atomic():
        locked = Box.objects.select_for_update().get(pk=box.pk)
        if locked.emr_history_id:
            # บุคลากรบันทึกเข้าเวชระเบียนไปก่อนที่ร่างจะมาถึง: ไม่เขียนทับ
            return False, 'กล่องนี้บันทึกเข้าเวชระเบียนแล้ว'
        gateway = gateway_label or data.get('gateway', '')
        contents = dict(locked.contents or {})
        contents['soap'] = {k: str(data['soap'].get(k, '')) for k in SOAP_FIELDS}
        contents['soap_source'] = 'ai'
        contents['ai_meta'] = {
            'gateway': gateway,
            'guardrail': data.get('guardrail', {}),
            'generated_at': timezone.now().isoformat(),
            'generated_by': getattr(user, 'username', ''),
        }
        contents['relevant_axes'] = data.get('relevant_axes', [])
        locked.contents = contents
        locked.save(update_fields=['contents', 'signature'])
    box.contents = locked.contents
    AuditLog.objects.create(user=user, action='INTAKE_AI_SUMMARY_CREATED', model='Box', object_id=str(box.id),
                            changes={'gateway': gateway})
    return True, ''


def summarize_with_ai(box: Box, user) -> Tuple[bool, str]:
    """ส่งบทสนทนา (ลบข้อมูลระบุตัวตนแล้ว) ให้ FastAPI ร่าง SOAP ทันที (AI_SOAP_MODE=direct)"""
    payload = build_soap_payload(box)
    if payload is None:
        return False, 'ยังไม่มีข้อความในกล่องนี้'

    provider = settings.AI_SOAP_PROVIDER
    allowed, budget_msg = ai_budget.check_budget(provider)
    if not allowed:
        return False, budget_msg

    sanitized = payload['complaint']
    try:
        resp = httpx.post(
            f"{settings.AI_SERVICE_URL}/api/ai/soap",
            json={'complaint': sanitized},
            headers={'X-Internal-Token': settings.INTERNAL_API_TOKEN},
            timeout=120.0,
        )
        data = resp.json() if resp.status_code == 200 else {}
    except (httpx.HTTPError, ValueError) as exc:
        logger.error(f"[Intake AI] SOAP request failed for box {box.id}: {exc}")
        data = {}

    # บันทึกการใช้ทุกครั้งที่มี token ถูกใช้จริง (รวมกรณี AI ตอบแต่ parse ไม่ได้)
    if any((data.get('usage') or {}).values()):
        ai_budget.record_usage(data.get('provider') or provider, data.get('model', ''), data['usage'], 'intake_soap', user)

    return apply_soap_result(box, data, user)


def commit_to_emr(box: Box, user, soap: Dict[str, str], vitals: Optional[Dict[str, Any]] = None) -> PatientHistory:
    """
    บันทึก SOAP ที่บุคลากรตรวจ/แก้แล้วเข้าเวชระเบียน ในชื่อผู้กดบันทึก
    เก็บร่าง AI เดิมไว้ในกล่องเพื่อเทียบได้ว่าแก้อะไรไป
    """
    with transaction.atomic():
        locked = Box.objects.select_for_update().get(pk=box.pk)
        if locked.emr_history_id:
            raise ValueError('กล่องนี้บันทึกเข้าเวชระเบียนแล้ว')
        if not locked.patient_id:
            raise ValueError('กล่องนี้ยังไม่ผูกกับเวชระเบียนผู้ป่วย')

        final_soap = {k: (soap.get(k) or '').strip() for k in SOAP_FIELDS}
        if not any(final_soap.values()):
            raise ValueError('กรุณากรอก SOAP อย่างน้อยหนึ่งช่อง')

        history = PatientHistory.objects.create(
            patient=locked.patient,
            doctor=user,
            vitals=vitals or {},
            **final_soap,
        )
        ai_soap = (locked.contents or {}).get('soap', {})
        contents = dict(locked.contents or {})
        contents['committed_soap'] = final_soap
        contents['committed_by'] = user.username
        contents['committed_at'] = timezone.now().isoformat()
        locked.contents = contents
        locked.emr_history = history
        locked.status = Box.Status.REVIEWED
        locked.decision = Box.Decision.MODIFY if ai_soap and ai_soap != final_soap else Box.Decision.APPROVE
        locked.save(update_fields=['contents', 'emr_history', 'status', 'decision', 'signature'])

        AuditLog.objects.create(
            user=user, action='INTAKE_COMMITTED_TO_EMR', model='PatientHistory', object_id=str(history.pk),
            changes={'box_id': str(locked.id), 'source': locked.source, 'role': user.role,
                     'edited_from_ai_draft': bool(ai_soap) and ai_soap != final_soap},
        )
    return history
