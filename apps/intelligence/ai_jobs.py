"""
คิวงาน AI สำหรับเครื่อง AI ในคลินิก (worker)

ภาพรวม (docs/AI_WORKER_ARCHITECTURE.md):
- เว็บบน VPS ไม่รัน AI เอง ปุ่ม "ให้ AI สรุป SOAP" แค่สร้าง AIJob
- worker ในคลินิกเป็นฝ่ายเชื่อมต่อออกมาหยิบงาน (claim) แล้วส่งผลกลับ (complete)
  คลินิกจึงไม่ต้องเปิดพอร์ตหรือมี IP สาธารณะ
- งานที่หยิบไปแล้วเงียบเกิน AI_JOB_STALE_MINUTES จะถูกปล่อยกลับเข้าคิว (เครื่องดับกลางทาง)
- worker ติดต่อมาครั้งล่าสุดเมื่อไรเก็บใน cache เพื่อให้หน้าเว็บบอกได้ว่า "AI พร้อม/ไม่พร้อม"
"""

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from accounts.models import AuditLog
from intelligence.models import AIJob

logger = logging.getLogger('tspi.intelligence.ai_jobs')

WORKER_SEEN_CACHE_KEY = 'ai_worker:last_seen'


# ---------------------------------------------------------------------------
# ฝั่งเว็บ
# ---------------------------------------------------------------------------
def enqueue_intake_soap(box, user, payload: Dict[str, Any]) -> AIJob:
    return enqueue(AIJob.Kind.INTAKE_SOAP, box, user, payload)


def enqueue(kind: str, box, user, payload: Dict[str, Any], patient=None, analysis=None,
            dedupe: bool = True) -> AIJob:
    """
    dedupe=False: ทุกครั้งเป็นงานใหม่ (คำถาม Copilot แต่ละข้อไม่ใช่งานเดียวกัน)
    สร้างงานของกล่องนี้ ถ้ามีงานชนิดเดียวกันค้างอยู่: งานที่ยังรอคิวอัปเดตข้อมูลเป็นชุดล่าสุด
    (เช่น แก้ประวัติแล้วกดใหม่) ส่วนงานที่เครื่อง AI กำลังทำอยู่ใช้งานเดิม (กดซ้ำไม่เข้าคิวซ้ำ)
    """
    with transaction.atomic():
        if box is not None:
            target = {'box': box}
        elif analysis is not None:
            target = {'analysis': analysis}
        else:
            target = {'patient': patient, 'box__isnull': True, 'analysis__isnull': True}
        existing = (AIJob.objects.select_for_update()
                    .filter(kind=kind, status__in=AIJob.PENDING_STATUSES, **target)
                    .first()) if dedupe else None
        if existing:
            if existing.status == AIJob.Status.QUEUED and existing.payload != payload:
                existing.payload = payload
                existing.save(update_fields=['payload'])
            return existing
        job = AIJob.objects.create(kind=kind, box=box, analysis=analysis,
                                   patient=patient or getattr(box, 'patient', None) or getattr(analysis, 'patient', None),
                                   payload=payload, requested_by=user)
    AuditLog.objects.create(user=user, action='AI_JOB_QUEUED', model='AIJob', object_id=str(job.id),
                            changes={'kind': job.kind, 'box_id': str(box.id) if box else '',
                                     'patient_id': job.patient_id})
    return job


def cancel_pending(box, user) -> int:
    """ยกเลิกงานของกล่องที่ยังรอคิว/กำลังทำ (ผลที่มาทีหลังจะถูกตอบ 409 และทิ้ง)"""
    count = (AIJob.objects.filter(box=box, status__in=AIJob.PENDING_STATUSES)
             .update(status=AIJob.Status.CANCELLED, finished_at=timezone.now()))
    if count:
        AuditLog.objects.create(user=user, action='AI_JOB_CANCELLED', model='Box', object_id=str(box.id),
                                changes={'count': count})
    return count


def latest_job_for_box(box) -> Optional[AIJob]:
    return AIJob.objects.filter(box=box).order_by('-created_at').first()


def job_status_payload(job: Optional[AIJob]) -> Dict[str, Any]:
    """สถานะที่หน้าเว็บใช้แสดง/ถามซ้ำ (ไม่มีเนื้อหาทางคลินิก)"""
    if job is None:
        return {'status': 'none', 'worker_online': is_worker_online()}
    return {
        'status': job.status,
        'status_label': job.get_status_display(),
        'error': job.error,
        'created_at': job.created_at.isoformat(),
        'finished_at': job.finished_at.isoformat() if job.finished_at else None,
        'queue_position': _queue_position(job),
        'worker_online': is_worker_online(),
    }


def _queue_position(job: AIJob) -> Optional[int]:
    if job.status != AIJob.Status.QUEUED:
        return None
    return AIJob.objects.filter(status=AIJob.Status.QUEUED, created_at__lt=job.created_at).count() + 1


def is_worker_online() -> bool:
    seen = cache.get(WORKER_SEEN_CACHE_KEY)
    if not seen:
        return False
    try:
        last = datetime.fromisoformat(seen['at'])
    except (KeyError, TypeError, ValueError):
        return False
    return (timezone.now() - last).total_seconds() <= settings.AI_WORKER_OFFLINE_SECONDS


# ---------------------------------------------------------------------------
# ฝั่ง worker
# ---------------------------------------------------------------------------
def mark_worker_seen(worker_id: str) -> None:
    cache.set(WORKER_SEEN_CACHE_KEY, {'worker_id': worker_id, 'at': timezone.now().isoformat()},
              timeout=max(settings.AI_WORKER_OFFLINE_SECONDS * 10, 3600))


def release_stale_jobs() -> int:
    """คืนงานที่ worker หยิบไปแล้วเงียบหายเข้าคิว หรือปิดเป็น failed เมื่อพยายามครบจำนวน"""
    cutoff = timezone.now() - timedelta(minutes=settings.AI_JOB_STALE_MINUTES)
    stale = AIJob.objects.filter(status=AIJob.Status.RUNNING, claimed_at__lt=cutoff)
    count = 0
    for job in stale:
        if job.attempts >= settings.AI_JOB_MAX_ATTEMPTS:
            job.status = AIJob.Status.FAILED
            job.error = 'เครื่อง AI ไม่ส่งผลกลับภายในเวลาที่กำหนด'
            job.finished_at = timezone.now()
        else:
            job.status = AIJob.Status.QUEUED
            job.worker_id = ''
        job.save(update_fields=['status', 'error', 'finished_at', 'worker_id'])
        count += 1
    return count


def claim_next(worker_id: str) -> Optional[AIJob]:
    """หยิบงานที่เก่าที่สุดในคิว (คนละ worker จะไม่ได้งานเดียวกันบน PostgreSQL ด้วย SKIP LOCKED)"""
    mark_worker_seen(worker_id)
    release_stale_jobs()
    with transaction.atomic():
        job = (AIJob.objects.select_for_update(skip_locked=True)
               .filter(status=AIJob.Status.QUEUED)
               .order_by('created_at')
               .first())
        if job is None:
            return None
        job.status = AIJob.Status.RUNNING
        job.worker_id = worker_id[:64]
        job.claimed_at = timezone.now()
        job.attempts += 1
        job.save(update_fields=['status', 'worker_id', 'claimed_at', 'attempts'])
    return job


def complete(job_id, worker_id: str, data: Dict[str, Any]) -> Tuple[bool, str]:
    """รับผลจาก worker: ใส่ร่างลงกล่อง แล้วปิดงาน คืน (รับผลแล้ว, เหตุผลถ้าไม่รับ)"""
    mark_worker_seen(worker_id)
    with transaction.atomic():
        job = AIJob.objects.select_for_update().filter(pk=job_id).first()
        if job is None:
            return False, 'not_found'
        if job.status != AIJob.Status.RUNNING or job.worker_id != worker_id[:64]:
            # งานถูกปล่อยกลับคิวหรือ worker อื่นหยิบไปแล้ว: ทิ้งผลที่มาช้า
            return False, 'not_owner'
        job.status = AIJob.Status.DONE  # จองสถานะไว้ก่อน ค่อยแก้เป็น failed ถ้าใช้ผลไม่ได้
        job.finished_at = timezone.now()
        job.save(update_fields=['status', 'finished_at'])

    result = _safe_result(data)
    ok, error = False, (str(data.get('error') or '')[:255] or 'เครื่อง AI ร่างไม่สำเร็จ')
    model = str(data.get('model') or '')[:60]
    gateway_label = f"local:{model}" if model else 'local'
    if job.kind == AIJob.Kind.INTAKE_SOAP and job.box_id and data.get('success'):
        from clinical import services_intake
        ok, error = services_intake.apply_soap_result(job.box, data, job.requested_by, gateway_label=gateway_label)
    elif job.kind == AIJob.Kind.VISIT_SOAP and job.box_id and data.get('success'):
        from clinical import services_visit
        soap = services_visit.apply_soap_result(job.box, data, job.requested_by, job.payload.get('vitals') or {},
                                                gateway_label=gateway_label)
        ok = soap is not None
        error = '' if ok else 'ร่างใช้ไม่ได้ หรือร่างซักประวัติถูกบันทึก/ทิ้งไปแล้ว'
    elif job.kind == AIJob.Kind.REPORT_COMPOSE and job.analysis_id and data.get('success'):
        ok, error = _apply_report(job, data, gateway_label)
    elif job.kind == AIJob.Kind.AXES_SUGGEST and data.get('success'):
        axes = clean_axes_result(data)
        if axes:
            result['axes'] = axes  # คะแนน/เหตุผลรายแกน ไม่มีข้อมูลระบุตัวตน หน้าเว็บโหลดไปเติมฟอร์ม
            ok, error = True, ''
        else:
            error = 'ร่างคะแนน 39 แกนอ่านไม่ได้'
    elif job.kind == AIJob.Kind.COPILOT_ANSWER and data.get('success'):
        answer = str(data.get('answer') or '').strip()
        if answer:
            # คำตอบเก็บไว้ให้หน้าแชตดึงไปแสดง (เกิดจาก payload ที่ลบชื่อ/HN แล้ว)
            result['answer'] = answer[:COPILOT_ANSWER_MAX_CHARS]
            result['mode'] = str(data.get('mode') or '')[:30]
            ok, error = True, ''
        else:
            error = 'เครื่อง AI ตอบกลับว่างเปล่า'

    job.result = result
    if ok:
        job.error = ''
    else:
        job.status = AIJob.Status.FAILED
        job.error = error[:255]
    job.save(update_fields=['result', 'status', 'error'])
    AuditLog.objects.create(user=job.requested_by, action='AI_JOB_DONE' if ok else 'AI_JOB_FAILED', model='AIJob',
                            object_id=str(job.id), changes={'worker_id': worker_id[:64], 'error': job.error})
    return True, ''


def clean_axes_result(data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """ตรวจรูปแบบร่าง 39 แกนจาก worker: คะแนน 0–100 ครบ 1–39, เหตุผลเป็นข้อความสั้น"""
    raw_scores = data.get('suggested_scores')
    if not isinstance(raw_scores, dict):
        return None
    scores = {}
    for key, value in raw_scores.items():
        try:
            axis, score = int(key), int(value)
        except (TypeError, ValueError):
            continue
        if 1 <= axis <= 39:
            scores[str(axis)] = max(0, min(100, score))
    if not scores:
        return None
    # แกนที่ไม่ได้คะแนน = ยังไม่ประเมิน ห้ามเติม 50 (รายงานจะแสดงเป็นค่าที่วัดจริง)
    rationales = {}
    if isinstance(data.get('rationales'), dict):
        for key, text in data['rationales'].items():
            if not (str(key).isdigit() and 1 <= int(key) <= 39):
                continue
            if isinstance(text, (list, tuple)):  # โมเดลในเครื่องบางทีตอบเหตุผลเป็นรายการ
                text = ' '.join(str(t) for t in text if t)
            if isinstance(text, str) and text.strip():
                rationales[str(int(key))] = text.strip()[:600]
    return {'suggested_scores': scores, 'rationales': rationales,
            'summary_insight': str(data.get('summary_insight') or '')[:1500]}


REPORT_KEYS = ('physician', 'patient', 'multiomics')
COPILOT_ANSWER_MAX_CHARS = 12000


def clean_report_result(data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """ตรวจรูปแบบรายงานจาก worker: ต้องมีฉบับแพทย์และฉบับคนไข้เป็นรายการบท ({title, content})"""
    editions = data.get('editions')
    if not isinstance(editions, dict):
        return None
    cleaned = {}
    for key in REPORT_KEYS:
        chapters = editions.get(key)
        cleaned[key] = [ch for ch in chapters if isinstance(ch, dict)] if isinstance(chapters, list) else []
    if not cleaned['physician'] or not cleaned['patient']:
        return None
    return cleaned


def _apply_report(job: AIJob, data: Dict[str, Any], gateway_label: str):
    """ใส่รายงานจากเครื่อง AI แทนฉบับไม่ใช้ AI — ไม่แตะรายงานที่อนุมัติ/ส่งมอบแล้ว (ห้ามแก้ย้อนหลัง)"""
    from clinical.models import AnalysisRecord
    from clinical.services.report_ai import PrecisionReportAIWriter
    editions = clean_report_result(data)
    if editions is None:
        return False, 'รายงานจากเครื่อง AI อ่านไม่ได้ (ไม่มีฉบับแพทย์/คนไข้) ยังใช้ฉบับไม่ใช้ AI'
    with transaction.atomic():
        analysis = AnalysisRecord.objects.select_for_update().filter(pk=job.analysis_id).first()
        if analysis is None:
            return False, 'ไม่พบรายงาน'
        if analysis.status in ('approved', 'released'):
            return False, 'รายงานอนุมัติแล้วระหว่างรอ AI ไม่เขียนทับ'
        final = PrecisionReportAIWriter.finalize_editions(
            editions, bool(job.payload.get('has_omics')), 'ai_local')
        if not final['multiomics']:
            final['multiomics'] = (analysis.ai_editions_json or {}).get('multiomics', [])  # ใช้ฉบับเดิมถ้า AI ไม่เขียน
        final['gateway'] = gateway_label
        analysis.ai_editions_json = final
        analysis.save(update_fields=['ai_editions_json'])
    AuditLog.objects.create(user=job.requested_by, action='REPORT_AI_EDITIONS_APPLIED', model='AnalysisRecord',
                            object_id=str(job.analysis_id), changes={'gateway': gateway_label})
    return True, ''


def latest_report_job(analysis) -> Optional[AIJob]:
    return AIJob.objects.filter(analysis=analysis, kind=AIJob.Kind.REPORT_COMPOSE).order_by('-created_at').first()


def latest_axes_job(patient) -> Optional[AIJob]:
    return AIJob.objects.filter(patient=patient, kind=AIJob.Kind.AXES_SUGGEST).order_by('-created_at').first()


def _safe_result(data: Dict[str, Any]) -> Dict[str, Any]:
    """เก็บเฉพาะข้อมูลประกอบการตรวจสอบ ไม่เก็บร่าง SOAP ซ้ำ (ร่างอยู่ในกล่องที่ล็อกด้วยรหัสอยู่แล้ว)"""
    return {
        'success': bool(data.get('success')),
        'is_fallback': bool(data.get('is_fallback')),
        'provider': str(data.get('provider') or '')[:30],
        'model': str(data.get('model') or '')[:60],
        'usage': data.get('usage') if isinstance(data.get('usage'), dict) else {},
        'elapsed_seconds': data.get('elapsed_seconds'),
        'guardrail': data.get('guardrail') if isinstance(data.get('guardrail'), dict) else {},
    }
