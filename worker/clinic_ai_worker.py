"""
เครื่อง AI ในคลินิก (worker): หยิบงานจากเว็บบน VPS มาให้ AI ในเครื่องทำ แล้วส่งผลกลับ

    เว็บ VPS  <──(1) ขอหยิบงาน /ai-worker/claim/ ──  worker (เครื่องนี้)
              ──(2) งาน + บทสนทนาที่ลบตัวตนแล้ว ──>
                                                     (3) ai_service ในเครื่อง (127.0.0.1:8088) -> Ollama
              <──(4) ร่าง SOAP /ai-worker/jobs/<id>/result/ ──

- เครื่องนี้เป็นฝ่ายเชื่อมต่อออกไปเท่านั้น ไม่ต้องเปิดพอร์ต/ตั้งค่าเราเตอร์
- ใช้แค่ไลบรารีมาตรฐานของ Python (ไม่ต้อง pip install)
- ถ้า ai_service/Ollama ในเครื่องไม่พร้อม จะไม่หยิบงาน งานรออยู่ในคิวบน VPS และหน้าเว็บขึ้นว่า "AI ไม่พร้อม"

ตั้งค่าผ่านตัวแปรแวดล้อม หรือไฟล์ worker/.env (ดู worker/README.md):
    VPS_URL            https://clinic.example.com  (ที่อยู่เว็บบน VPS)
    AI_WORKER_TOKEN    รหัสลับเดียวกับบน VPS (อย่างน้อย 32 ตัวอักษร)
    LOCAL_AI_URL       http://127.0.0.1:8088       (ai_service ที่รันในเครื่องนี้)
    LOCAL_AI_TOKEN     INTERNAL_API_TOKEN ของ ai_service ในเครื่องนี้
    OLLAMA_URL         http://127.0.0.1:11434      (ใช้ตรวจว่า Ollama เปิดอยู่)
    WORKER_ID          ชื่อเครื่อง (ค่าเริ่มต้น = ชื่อคอม)
    POLL_SECONDS       ถามหางานทุกกี่วินาที (ค่าเริ่มต้น 5)
    JOB_TIMEOUT        ให้เวลา AI ร่างงานละกี่วินาที (ค่าเริ่มต้น 600)

รัน:  python worker/clinic_ai_worker.py          (วนทำงานตลอด)
      python worker/clinic_ai_worker.py --once   (หยิบงานเดียวแล้วจบ ใช้ทดสอบ)
      python worker/clinic_ai_worker.py --check  (ตรวจการเชื่อมต่อทั้งสองฝั่งแล้วจบ)
"""

import argparse
import json
import logging
import os
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

log = logging.getLogger('clinic_ai_worker')


def load_env_file(path: Path) -> None:
    """อ่าน KEY=VALUE จาก worker/.env (ไม่ทับค่าที่ตั้งในระบบไว้แล้ว)"""
    if not path.exists():
        return
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, _, value = line.partition('=')
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


class Config:
    def __init__(self):
        self.vps_url = os.environ.get('VPS_URL', '').rstrip('/')
        self.token = os.environ.get('AI_WORKER_TOKEN', '').strip()
        self.local_ai_url = os.environ.get('LOCAL_AI_URL', 'http://127.0.0.1:8088').rstrip('/')
        self.local_ai_token = os.environ.get('LOCAL_AI_TOKEN', '').strip()
        self.ollama_url = os.environ.get('OLLAMA_URL', 'http://127.0.0.1:11434').rstrip('/')
        default_id = ''.join(c if c.isalnum() or c in '._-' else '-' for c in socket.gethostname())[:64] or 'clinic-worker'
        self.worker_id = os.environ.get('WORKER_ID', default_id)
        self.poll_seconds = float(os.environ.get('POLL_SECONDS', '5') or 5)
        self.job_timeout = float(os.environ.get('JOB_TIMEOUT', '600') or 600)

    def problems(self) -> list:
        out = []
        if not self.vps_url.startswith(('https://', 'http://')):
            out.append('VPS_URL ต้องขึ้นต้นด้วย https://')
        elif self.vps_url.startswith('http://') and not self.vps_url.startswith(('http://127.0.0.1', 'http://localhost')):
            out.append('VPS_URL ต้องเป็น https:// (ข้อมูลผู้ป่วยห้ามวิ่งแบบไม่เข้ารหัส)')
        if len(self.token) < 32:
            out.append('AI_WORKER_TOKEN ต้องยาวอย่างน้อย 32 ตัวอักษร และตรงกับบน VPS')
        if not self.local_ai_token:
            out.append('LOCAL_AI_TOKEN ยังไม่ได้ตั้ง (INTERNAL_API_TOKEN ของ ai_service ในเครื่องนี้)')
        return out


def http_json(url: str, *, data=None, form=None, headers=None, timeout: float = 30.0):
    """เรียก HTTP แล้วคืน (status, dict|None) — data = ส่งเป็น JSON, form = ส่งเป็นฟอร์ม (Form fields ของ FastAPI)"""
    if form is not None:
        body = urllib.parse.urlencode(form).encode('utf-8')
        content_type = 'application/x-www-form-urlencoded'
    else:
        body = json.dumps(data, ensure_ascii=False).encode('utf-8') if data is not None else None
        content_type = 'application/json'
    req = urllib.request.Request(url, data=body, method='POST' if body is not None else 'GET',
                                 headers={'Content-Type': content_type, 'User-Agent': 'tspi-clinic-worker/1',
                                          **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw.decode('utf-8')) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw.decode('utf-8')) if raw else None
        except ValueError:
            return e.code, None


class Worker:
    def __init__(self, cfg: Config):
        self.cfg = cfg

    # ---- ฝั่งเครื่องนี้ ----
    def local_ai_ready(self) -> bool:
        try:
            status, data = http_json(f"{self.cfg.local_ai_url}/health", timeout=5)
        except (urllib.error.URLError, OSError) as e:
            log.warning("ai_service ในเครื่องไม่ตอบ (%s): %s", self.cfg.local_ai_url, e)
            return False
        if status != 200:
            log.warning("ai_service ในเครื่องตอบ %s", status)
            return False
        try:
            status, _ = http_json(f"{self.cfg.ollama_url}/api/tags", timeout=5)
        except (urllib.error.URLError, OSError) as e:
            log.warning("Ollama ในเครื่องไม่ตอบ (%s): %s", self.cfg.ollama_url, e)
            return False
        if status != 200:
            log.warning("Ollama ในเครื่องตอบ %s", status)
            return False
        return True

    def run_intake_soap(self, payload: dict) -> dict:
        started = time.monotonic()
        status, data = http_json(
            f"{self.cfg.local_ai_url}/api/ai/soap",
            data={'complaint': payload.get('complaint', '')},
            headers={'X-Internal-Token': self.cfg.local_ai_token},
            timeout=self.cfg.job_timeout,
        )
        elapsed = round(time.monotonic() - started, 1)
        if status != 200 or not isinstance(data, dict):
            return {'success': False, 'error': f'ai_service ในเครื่องตอบ {status}', 'elapsed_seconds': elapsed}
        data['elapsed_seconds'] = elapsed
        return data

    def run_visit_soap(self, payload: dict) -> dict:
        """ซักประวัติที่คลินิก: ข้อความ + สัญญาณชีพ + คำบรรยายรูปที่ Gemini ถอดไว้ (ไม่มีไฟล์รูปมาถึงเครื่องนี้)"""
        started = time.monotonic()
        status, data = http_json(
            f"{self.cfg.local_ai_url}/api/ai/visit/soap",
            form={'history': payload.get('history', ''),
                  'vitals': json.dumps(payload.get('vitals') or {}, ensure_ascii=False),
                  'image_notes': payload.get('image_notes', '')},
            headers={'X-Internal-Token': self.cfg.local_ai_token},
            timeout=self.cfg.job_timeout,
        )
        elapsed = round(time.monotonic() - started, 1)
        if status != 200 or not isinstance(data, dict):
            return {'success': False, 'error': f'ai_service ในเครื่องตอบ {status}', 'elapsed_seconds': elapsed}
        data['elapsed_seconds'] = elapsed
        data['images_sent'] = payload.get('images_total', 0) if payload.get('image_notes') else 0
        return data

    def run_axes_suggest(self, payload: dict) -> dict:
        """ร่างคะแนน 39 แกนจาก SOAP/สัญญาณชีพ/ผลแล็บล่าสุด (payload ลบตัวตนมาแล้วจาก VPS)"""
        return self._post_local_json('/api/ai/clinical/suggest-axes', payload)

    def run_report_compose(self, payload: dict) -> dict:
        """เขียน Precision Report 3 ฉบับ (แพทย์/คนไข้/Omics) จากสรุปเวชระเบียนที่ลบตัวตนแล้ว ใช้เวลานาน 1–3 นาที"""
        return self._post_local_json('/api/v1/reports/compose', payload)

    def run_copilot_answer(self, payload: dict) -> dict:
        """ตอบคำถามแพทย์ใน AI Copilot (คำถาม/บริบท EMR ถูกลบชื่อ/HN มาแล้วจาก VPS) ใช้เวลา 30–120 วินาที"""
        return self._post_local_json('/api/ai/cdss/query', payload)

    def _post_local_json(self, path: str, payload: dict) -> dict:
        started = time.monotonic()
        status, data = http_json(
            f"{self.cfg.local_ai_url}{path}",
            data=payload,
            headers={'X-Internal-Token': self.cfg.local_ai_token},
            timeout=self.cfg.job_timeout,
        )
        elapsed = round(time.monotonic() - started, 1)
        if status != 200 or not isinstance(data, dict):
            return {'success': False, 'error': f'ai_service ในเครื่องตอบ {status}', 'elapsed_seconds': elapsed}
        data['elapsed_seconds'] = elapsed
        return data

    # ---- ฝั่ง VPS ----
    def _vps_headers(self) -> dict:
        return {'X-Worker-Token': self.cfg.token}

    def claim(self):
        status, data = http_json(f"{self.cfg.vps_url}/ai-worker/claim/", data={'worker_id': self.cfg.worker_id},
                                 headers=self._vps_headers(), timeout=30)
        if status == 204:
            return None
        if status == 403:
            raise PermissionError('VPS ปฏิเสธรหัส AI_WORKER_TOKEN (ตรวจว่าตรงกับบน VPS และยาว ≥ 32 ตัวอักษร)')
        if status != 200 or not data or not data.get('job'):
            raise RuntimeError(f'หยิบงานไม่สำเร็จ: HTTP {status}')
        return data['job']

    def send_result(self, job_id: str, result: dict) -> None:
        body = {**result, 'worker_id': self.cfg.worker_id}
        status, data = http_json(f"{self.cfg.vps_url}/ai-worker/jobs/{job_id}/result/", data=body,
                                 headers=self._vps_headers(), timeout=60)
        if status == 409:
            log.warning("งาน %s ถูกปล่อยกลับคิวหรือมีเครื่องอื่นทำแล้ว ผลนี้ถูกทิ้ง", job_id)
        elif status != 200:
            raise RuntimeError(f'ส่งผลงาน {job_id} ไม่สำเร็จ: HTTP {status} {data}')

    # ---- วนทำงาน ----
    def process(self, job: dict) -> None:
        job_id, kind = job['id'], job.get('kind')
        log.info("ได้งาน %s (%s) ครั้งที่ %s", job_id, kind, job.get('attempt'))
        try:
            if kind == 'intake_soap':
                result = self.run_intake_soap(job.get('payload') or {})
            elif kind == 'visit_soap':
                result = self.run_visit_soap(job.get('payload') or {})
            elif kind == 'axes_suggest':
                result = self.run_axes_suggest(job.get('payload') or {})
            elif kind == 'report_compose':
                result = self.run_report_compose(job.get('payload') or {})
            elif kind == 'copilot_answer':
                result = self.run_copilot_answer(job.get('payload') or {})
            else:
                result = {'success': False, 'error': f'worker ไม่รู้จักงานชนิด {kind}'}
        except (urllib.error.URLError, OSError, ValueError) as e:
            result = {'success': False, 'error': f'AI ในเครื่องผิดพลาด: {e}'[:250]}
        log.info("งาน %s เสร็จ: success=%s ใช้เวลา %ss", job_id, result.get('success'), result.get('elapsed_seconds'))
        self.send_result(job_id, result)

    def step(self) -> bool:
        """ทำหนึ่งรอบ คืน True ถ้าได้ทำงาน"""
        if not self.local_ai_ready():
            return False
        job = self.claim()
        if job is None:
            return False
        self.process(job)
        return True

    def forever(self) -> None:
        log.info("เริ่ม worker '%s' -> %s (AI ในเครื่อง: %s)", self.cfg.worker_id, self.cfg.vps_url, self.cfg.local_ai_url)
        backoff = self.cfg.poll_seconds
        while True:
            try:
                worked = self.step()
                backoff = self.cfg.poll_seconds
                if worked:
                    continue  # มีงานต่อ ถามทันที
            except PermissionError as e:
                log.error("%s", e)
                backoff = 60
            except (urllib.error.URLError, OSError, RuntimeError, ValueError) as e:
                log.warning("ติดต่อ VPS ไม่ได้: %s (ลองใหม่ใน %.0f วินาที)", e, backoff)
                backoff = min(backoff * 2, 120)
            time.sleep(backoff)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='เครื่อง AI ในคลินิก: หยิบงานจาก VPS มาให้ AI ในเครื่องทำ')
    parser.add_argument('--once', action='store_true', help='หยิบงานเดียวแล้วจบ')
    parser.add_argument('--check', action='store_true', help='ตรวจการเชื่อมต่อแล้วจบ')
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    load_env_file(Path(__file__).with_name('.env'))
    cfg = Config()
    problems = cfg.problems()
    if problems:
        for p in problems:
            log.error("ตั้งค่าไม่ครบ: %s", p)
        return 2

    worker = Worker(cfg)
    if args.check:
        local_ok = worker.local_ai_ready()
        log.info("AI ในเครื่อง: %s", 'พร้อม' if local_ok else 'ไม่พร้อม')
        try:
            # ไม่หยิบงานจริง: เรียกด้วย worker_id ผิดรูปแบบ ได้ 400 = รหัสผ่าน, 403 = รหัสผิด
            status, _ = http_json(f"{cfg.vps_url}/ai-worker/claim/", data={'worker_id': ''},
                                  headers=worker._vps_headers(), timeout=15)
            vps_ok = status == 400
            log.info("VPS: %s (HTTP %s)", 'รหัสถูกต้อง' if vps_ok else 'รหัสผิดหรือเข้าไม่ถึง', status)
        except (urllib.error.URLError, OSError) as e:
            vps_ok = False
            log.error("VPS เข้าไม่ถึง: %s", e)
        return 0 if (local_ok and vps_ok) else 1
    if args.once:
        try:
            worked = worker.step()
        except (PermissionError, urllib.error.URLError, OSError, RuntimeError) as e:
            log.error("%s", e)
            return 1
        log.info("ได้ทำงาน" if worked else "ไม่มีงานในคิว (หรือ AI ในเครื่องไม่พร้อม)")
        return 0
    try:
        worker.forever()
    except KeyboardInterrupt:
        log.info("หยุด worker")
    return 0


if __name__ == '__main__':
    sys.exit(main())
