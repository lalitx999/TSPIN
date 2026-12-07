"""
API สำหรับเครื่อง AI ในคลินิก (worker) — /ai-worker/

worker เชื่อมต่อออกมาเองผ่าน HTTPS ใช้รหัสลับ AI_WORKER_TOKEN ในหัว X-Worker-Token
ไม่ได้ตั้งรหัส (หรือสั้นกว่า 32 ตัวอักษร) = ปฏิเสธทุกคำขอ (fail closed)
ไม่ใช้ session/CSRF เพราะไม่ใช่ผู้ใช้บนเบราว์เซอร์
"""

import hmac
import json
import logging
import re
from functools import wraps

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from intelligence import ai_jobs

logger = logging.getLogger('tspi.intelligence.worker_api')

MIN_TOKEN_LENGTH = 32
MAX_BODY_BYTES = 256 * 1024
WORKER_ID_RE = re.compile(r'^[A-Za-z0-9._-]{1,64}$')


def _token_ok(request: HttpRequest) -> bool:
    expected = getattr(settings, 'AI_WORKER_TOKEN', '') or ''
    provided = request.headers.get('X-Worker-Token', '') or ''
    if len(expected) < MIN_TOKEN_LENGTH or not provided:
        return False
    return hmac.compare_digest(provided.strip(), expected)


def worker_api(view):
    """ตรวจรหัส worker, จำกัดขนาด body, อ่าน JSON และ worker_id ให้ view"""
    @csrf_exempt
    @require_POST
    @wraps(view)
    def wrapper(request: HttpRequest, *args, **kwargs):
        if not _token_ok(request):
            return JsonResponse({'ok': False, 'error': 'unauthorized'}, status=403)
        if len(request.body) > MAX_BODY_BYTES:
            return JsonResponse({'ok': False, 'error': 'too_large'}, status=413)
        try:
            body = json.loads(request.body or b'{}')
        except (ValueError, UnicodeDecodeError):
            return JsonResponse({'ok': False, 'error': 'bad_json'}, status=400)
        if not isinstance(body, dict):
            return JsonResponse({'ok': False, 'error': 'bad_json'}, status=400)
        worker_id = str(body.get('worker_id') or '')
        if not WORKER_ID_RE.match(worker_id):
            return JsonResponse({'ok': False, 'error': 'bad_worker_id'}, status=400)
        return view(request, body, worker_id, *args, **kwargs)
    return wrapper


@worker_api
def claim_view(request: HttpRequest, body: dict, worker_id: str) -> HttpResponse:
    """หยิบงานถัดไป: 200 + งาน หรือ 204 ถ้าคิวว่าง (ถือเป็นการรายงานตัวว่าออนไลน์ด้วย)"""
    job = ai_jobs.claim_next(worker_id)
    if job is None:
        return HttpResponse(status=204)
    return JsonResponse({'ok': True, 'job': {'id': str(job.id), 'kind': job.kind, 'payload': job.payload,
                                             'attempt': job.attempts}})


@worker_api
def result_view(request: HttpRequest, body: dict, worker_id: str, job_id) -> HttpResponse:
    accepted, reason = ai_jobs.complete(job_id, worker_id, body)
    if not accepted:
        status = 404 if reason == 'not_found' else 409
        return JsonResponse({'ok': False, 'error': reason}, status=status)
    return JsonResponse({'ok': True})
