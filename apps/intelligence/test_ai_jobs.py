"""
คิวงาน AI ให้เครื่อง AI ในคลินิก (AI_SOAP_MODE=queue) — docs/AI_WORKER_ARCHITECTURE.md

ครอบคลุม: ปุ่มสรุปสร้างงานแทนการเรียก AI ตรง, API ของ worker (รหัสลับ fail closed, หยิบงาน, ส่งผล),
ผลถูกใส่ในกล่องเป็นร่างให้บุคลากรตรวจ, งานค้างถูกปล่อยกลับคิว, ไม่ทับกล่องที่บันทึกแล้ว
"""

import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditLog, User
from clinical import services_intake
from clinical.models import Box
from intelligence import ai_jobs
from intelligence.models import AIJob
from patients.models import Patient

WORKER_TOKEN = 'worker-token-for-unit-tests-only-0123456789abcdef'
GOOD_SOAP = {'subjective': 'ปวดเข่า 2 สัปดาห์', 'objective': 'ไม่มีข้อมูล', 'assessment': 'ข้อสังเกตข้อเข่า',
             'plan': 'ตรวจเพิ่ม'}


@override_settings(AI_SOAP_MODE='queue', AI_WORKER_TOKEN=WORKER_TOKEN, AI_JOB_STALE_MINUTES=10,
                   AI_JOB_MAX_ATTEMPTS=3, AI_WORKER_OFFLINE_SECONDS=90)
class AIJobQueueTests(TestCase):
    def setUp(self):
        cache.clear()
        self.nurse = User.objects.create_user(username='nurse_q', password='NursePass2026!x', role=User.Role.NURSE)
        self.nurse.set_box_password('BoxPass2026')
        self.patient = Patient.objects.create(hn='HN-Q-1', first_name='สมหญิง', last_name='ทดสอบ')
        self.box = services_intake.open_session(self.patient, Box.Source.LINE)
        services_intake.append_message(self.box, 'text', text='ปวดเข่าเวลาเดินขึ้นบันได คุณสมหญิง 0812345678')
        services_intake.close_session(self.box)
        self.client.force_login(self.nurse)
        self.client.post(reverse('clinical:box_unlock', args=[self.box.id]), {'box_password': 'BoxPass2026'})

    # ---- helpers ----
    def _summarize(self):
        return self.client.post(reverse('clinical:intake_summarize', args=[self.box.id]))

    def _worker_post(self, url, body, token=WORKER_TOKEN):
        return self.client.post(url, data=json.dumps(body), content_type='application/json',
                                HTTP_X_WORKER_TOKEN=token)

    def _claim(self, worker_id='clinic-gpu-1', token=WORKER_TOKEN):
        return self._worker_post(reverse('ai_worker:claim'), {'worker_id': worker_id}, token=token)

    def _send_result(self, job_id, body, worker_id='clinic-gpu-1'):
        return self._worker_post(reverse('ai_worker:result', args=[job_id]), {**body, 'worker_id': worker_id})

    # ---- web side ----
    def test_summarize_button_queues_job_instead_of_calling_ai(self):
        with patch('clinical.services_intake.httpx.post') as direct_call:
            resp = self._summarize()
        direct_call.assert_not_called()
        self.assertRedirects(resp, reverse('clinical:intake_detail', args=[self.box.id]), fetch_redirect_response=False)
        job = AIJob.objects.get()
        self.assertEqual(job.status, AIJob.Status.QUEUED)
        self.assertEqual(job.box, self.box)
        # ข้อมูลที่จะส่งออกไปเครื่อง AI ต้องลบตัวตนแล้ว
        self.assertIn('ปวดเข่า', job.payload['complaint'])
        self.assertNotIn('0812345678', job.payload['complaint'])
        self.assertTrue(AuditLog.objects.filter(action='AI_JOB_QUEUED').exists())

    def test_pressing_twice_does_not_queue_twice(self):
        self._summarize()
        self._summarize()
        self.assertEqual(AIJob.objects.count(), 1)

    def test_detail_page_shows_waiting_and_worker_offline(self):
        self._summarize()
        resp = self.client.get(reverse('clinical:intake_detail', args=[self.box.id]))
        self.assertContains(resp, 'รอคิวเครื่อง AI ในคลินิก')
        self.assertContains(resp, 'ยังไม่ออนไลน์')

    def test_status_endpoint_requires_unlock(self):
        self._summarize()
        other = User.objects.create_user(username='nurse_q2', password='NursePass2026!x', role=User.Role.NURSE)
        self.client.force_login(other)
        resp = self.client.get(reverse('clinical:intake_ai_status', args=[self.box.id]))
        self.assertEqual(resp.status_code, 403)

    def test_status_endpoint_reports_queue_position(self):
        self._summarize()
        data = self.client.get(reverse('clinical:intake_ai_status', args=[self.box.id])).json()
        self.assertEqual(data['status'], 'queued')
        self.assertEqual(data['queue_position'], 1)
        self.assertFalse(data['worker_online'])
        self.assertNotIn('ปวดเข่า', json.dumps(data, ensure_ascii=False))

    @override_settings(AI_SOAP_MODE='direct')
    def test_direct_mode_still_calls_ai_service(self):
        with patch('clinical.services_intake.httpx.post') as direct_call:
            direct_call.return_value.status_code = 200
            direct_call.return_value.json.return_value = {'success': True, 'is_fallback': False, 'soap': GOOD_SOAP}
            self._summarize()
        direct_call.assert_called_once()
        self.assertFalse(AIJob.objects.exists())

    # ---- worker auth ----
    def test_worker_api_rejects_wrong_or_missing_token(self):
        self._summarize()
        self.assertEqual(self._claim(token='wrong-token-0123456789-0123456789-xx').status_code, 403)
        self.assertEqual(self._claim(token='').status_code, 403)
        self.assertEqual(AIJob.objects.get().status, AIJob.Status.QUEUED)

    @override_settings(AI_WORKER_TOKEN='short')
    def test_worker_api_fails_closed_when_server_token_too_short(self):
        self.assertEqual(self._claim(token='short').status_code, 403)

    @override_settings(AI_WORKER_TOKEN='')
    def test_worker_api_fails_closed_when_server_token_unset(self):
        self.assertEqual(self._claim(token='').status_code, 403)

    def test_worker_api_rejects_get_and_bad_worker_id(self):
        resp = self.client.get(reverse('ai_worker:claim'), HTTP_X_WORKER_TOKEN=WORKER_TOKEN)
        self.assertEqual(resp.status_code, 405)
        self.assertEqual(self._claim(worker_id='').status_code, 400)
        self.assertEqual(self._claim(worker_id='bad id; drop').status_code, 400)

    # ---- worker flow ----
    def test_claim_empty_queue_returns_204_and_marks_worker_online(self):
        self.assertFalse(ai_jobs.is_worker_online())
        self.assertEqual(self._claim().status_code, 204)
        self.assertTrue(ai_jobs.is_worker_online())

    def test_full_round_trip_puts_draft_in_box(self):
        self._summarize()
        resp = self._claim()
        self.assertEqual(resp.status_code, 200)
        job = resp.json()['job']
        self.assertEqual(job['kind'], 'intake_soap')
        self.assertNotIn('0812345678', job['payload']['complaint'])
        self.assertNotIn('HN-Q-1', json.dumps(job, ensure_ascii=False))
        self.assertEqual(AIJob.objects.get().status, AIJob.Status.RUNNING)

        resp = self._send_result(job['id'], {'success': True, 'is_fallback': False, 'soap': GOOD_SOAP,
                                             'provider': 'ollama', 'model': 'qwen2.5:14b', 'elapsed_seconds': 42.0})
        self.assertEqual(resp.status_code, 200)

        stored = AIJob.objects.get()
        self.assertEqual(stored.status, AIJob.Status.DONE)
        self.assertEqual(stored.result['model'], 'qwen2.5:14b')
        self.assertNotIn('soap', stored.result)  # ร่างอยู่ในกล่องที่ล็อกเท่านั้น
        self.box.refresh_from_db()
        self.assertEqual(self.box.contents['soap_source'], 'ai')
        self.assertEqual(self.box.contents['soap']['plan'], 'ตรวจเพิ่ม')
        self.assertEqual(self.box.contents['ai_meta']['gateway'], 'local:qwen2.5:14b')
        self.assertEqual(self.box.contents['ai_meta']['generated_by'], 'nurse_q')
        # ยังไม่เข้าเวชระเบียน: บุคลากรต้องตรวจแล้วกดบันทึกเอง
        self.assertIsNone(self.box.emr_history_id)

        page = self.client.get(reverse('clinical:intake_detail', args=[self.box.id]))
        self.assertContains(page, 'ตรวจเพิ่ม')
        self.assertContains(page, 'ต้องตรวจทาน')

    def test_fallback_result_is_not_saved_as_draft(self):
        self._summarize()
        job = self._claim().json()['job']
        self._send_result(job['id'], {'success': True, 'is_fallback': True, 'soap': GOOD_SOAP})
        self.assertEqual(AIJob.objects.get().status, AIJob.Status.FAILED)
        self.box.refresh_from_db()
        self.assertEqual(self.box.contents.get('soap'), {})

    def test_worker_error_marks_job_failed_and_button_returns(self):
        self._summarize()
        job = self._claim().json()['job']
        self._send_result(job['id'], {'success': False, 'error': 'Ollama ไม่ตอบ'})
        stored = AIJob.objects.get()
        self.assertEqual(stored.status, AIJob.Status.FAILED)
        self.assertEqual(stored.error, 'Ollama ไม่ตอบ')
        page = self.client.get(reverse('clinical:intake_detail', args=[self.box.id]))
        self.assertContains(page, 'AI ร่างไม่สำเร็จ')
        self.assertContains(page, 'ให้ AI สรุป SOAP')
        # กดใหม่ได้ เป็นงานใหม่
        self._summarize()
        self.assertEqual(AIJob.objects.filter(status=AIJob.Status.QUEUED).count(), 1)

    def test_result_from_other_worker_is_rejected(self):
        self._summarize()
        job = self._claim(worker_id='clinic-gpu-1').json()['job']
        resp = self._send_result(job['id'], {'success': True, 'soap': GOOD_SOAP}, worker_id='intruder-2')
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(AIJob.objects.get().status, AIJob.Status.RUNNING)

    def test_result_for_unknown_job_is_404(self):
        resp = self._send_result('00000000-0000-0000-0000-000000000000', {'success': True, 'soap': GOOD_SOAP})
        self.assertEqual(resp.status_code, 404)

    def test_stale_job_is_released_back_to_queue(self):
        self._summarize()
        self._claim(worker_id='clinic-gpu-1')
        AIJob.objects.update(claimed_at=timezone.now() - timedelta(minutes=30))
        resp = self._claim(worker_id='clinic-gpu-2')
        self.assertEqual(resp.status_code, 200)
        job = AIJob.objects.get()
        self.assertEqual(job.worker_id, 'clinic-gpu-2')
        self.assertEqual(job.attempts, 2)
        # ผลที่มาช้าจากเครื่องแรกถูกทิ้ง
        late = self._send_result(str(job.id), {'success': True, 'soap': GOOD_SOAP}, worker_id='clinic-gpu-1')
        self.assertEqual(late.status_code, 409)

    def test_stale_job_fails_after_max_attempts(self):
        self._summarize()
        AIJob.objects.update(status=AIJob.Status.RUNNING, attempts=3,
                             claimed_at=timezone.now() - timedelta(minutes=30), worker_id='clinic-gpu-1')
        self.assertEqual(self._claim().status_code, 204)
        self.assertEqual(AIJob.objects.get().status, AIJob.Status.FAILED)

    def test_result_does_not_overwrite_box_already_committed(self):
        self._summarize()
        job = self._claim().json()['job']
        self.client.post(reverse('clinical:intake_commit', args=[self.box.id]),
                         {'subjective': 'พยาบาลพิมพ์เอง', 'objective': '', 'assessment': '', 'plan': ''})
        self._send_result(job['id'], {'success': True, 'is_fallback': False, 'soap': GOOD_SOAP})
        self.box.refresh_from_db()
        self.assertEqual(self.box.contents['committed_soap']['subjective'], 'พยาบาลพิมพ์เอง')
        self.assertNotEqual(self.box.contents.get('soap', {}).get('plan'), 'ตรวจเพิ่ม')
        self.assertEqual(AIJob.objects.get().status, AIJob.Status.FAILED)


class MediaTranscriptLabelTests(TestCase):
    """ข้อความเสียงที่ Gemini ถอดแล้วต้องเข้า SOAP ด้วย พร้อมป้ายว่ายังไม่ผ่านการตรวจทางคลินิก"""

    def test_voice_transcript_is_included_with_label(self):
        patient = Patient.objects.create(hn='HN-Q-2', first_name='ก', last_name='ข')
        box = services_intake.open_session(patient, Box.Source.LINE)
        services_intake.append_message(box, 'audio', text='ปวดหัวมาสามวัน', media={'media_id': 'm1'})
        services_intake.append_message(box, 'image', media={'media_id': 'm2'})
        text = services_intake.transcript_text(box)
        self.assertIn('ปวดหัวมาสามวัน', text)
        self.assertIn(services_intake.MEDIA_TRANSCRIPT_LABEL, text)
        self.assertIn('[ส่งรูปภาพ]', text)


@override_settings(AI_SOAP_MODE='queue', AI_WORKER_TOKEN=WORKER_TOKEN, AI_JOB_STALE_MINUTES=10,
                   AI_JOB_MAX_ATTEMPTS=3, AI_WORKER_OFFLINE_SECONDS=90)
class VisitQueueTests(TestCase):
    """ซักประวัติที่คลินิกแบบคิว: รูป -> Gemini บรรยายบน VPS, ข้อความ -> เครื่อง AI ในคลินิกร่าง SOAP"""

    VITALS = {'bp_systolic': '128', 'bp_diastolic': '82', 'pulse': '76', 'temperature': '36.8',
              'weight_kg': '64', 'height_cm': '160', 'spo2': '97'}

    def setUp(self):
        import shutil
        import tempfile
        cache.clear()
        self.media_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media_dir)
        override = override_settings(PRIVATE_MEDIA_ROOT=self.media_dir)
        override.enable()
        self.addCleanup(override.disable)
        self.patient = Patient.objects.create(hn='HN-VQ-1', first_name='มานี', last_name='ใจดี')
        self.nurse = User.objects.create_user(username='nurse_vq', password='NursePass2026!x', role=User.Role.NURSE)
        self.client.force_login(self.nurse)

    def url(self, name):
        return reverse(f'patients:{name}', args=[self.patient.pk])

    def _save(self, text='ปวดเข่าซ้าย 3 วัน โทร 0812345678'):
        return self.client.post(self.url('visit_save'), {'history_text': text, **self.VITALS}).json()['box_id']

    def _add_image(self, box_id):
        import io
        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image
        buf = io.BytesIO()
        Image.new('RGB', (40, 30), (200, 80, 80)).save(buf, format='PNG')
        self.client.post(self.url('visit_image_add'),
                         {'box_id': box_id, 'image': SimpleUploadedFile('a.png', buf.getvalue(), content_type='image/png')})

    def _summarize(self, box_id, text='ปวดเข่าซ้าย 3 วัน โทร 0812345678'):
        return self.client.post(self.url('visit_summarize'), {'box_id': box_id, 'history_text': text, **self.VITALS})

    def _worker(self, url, body):
        return self.client.post(url, data=json.dumps(body), content_type='application/json',
                                HTTP_X_WORKER_TOKEN=WORKER_TOKEN)

    def test_summarize_queues_text_only_job(self):
        box_id = self._save()
        with patch('clinical.services_visit.httpx.post') as call:
            resp = self._summarize(box_id)
        call.assert_not_called()  # ไม่มีรูป: ไม่ต้องเรียก Gemini เลย
        data = resp.json()
        self.assertTrue(data['ok'])
        self.assertTrue(data['queued'])
        job = AIJob.objects.get()
        self.assertEqual(job.kind, AIJob.Kind.VISIT_SOAP)
        self.assertNotIn('0812345678', job.payload['history'])
        self.assertEqual(job.payload['vitals']['pulse'], 76)

    def test_images_go_to_gemini_for_description_only(self):
        box_id = self._save()
        self._add_image(box_id)
        describe = MagicMock(status_code=200)
        describe.json.return_value = {'success': True, 'observations': 'รูปที่ 1: ผื่นแดงขนาดประมาณ 2 ซม. ที่หัวเข่า',
                                      'images_sent': 1, 'provider': 'gemini', 'model': 'gemini-2.5-flash',
                                      'usage': {'prompt_tokens': 300, 'completion_tokens': 40}}
        with patch('clinical.services_visit.httpx.post', return_value=describe) as call:
            data = self._summarize(box_id).json()
        self.assertTrue(call.call_args.args[0].endswith('/api/ai/visit/describe-images'))
        self.assertIn('ผื่นแดง', data['image_notes'])
        job = AIJob.objects.get()
        self.assertIn('ผื่นแดง', job.payload['image_notes'])
        self.assertEqual(job.payload['images_total'], 1)
        # ตัวรูปไม่อยู่ใน payload ที่ส่งไปเครื่อง AI
        self.assertNotIn('media', json.dumps(job.payload))

    def test_image_description_failure_still_queues_when_history_exists(self):
        box_id = self._save()
        self._add_image(box_id)
        with patch('clinical.services_visit.httpx.post', return_value=MagicMock(status_code=500)):
            data = self._summarize(box_id).json()
        self.assertTrue(data['queued'])
        self.assertEqual(AIJob.objects.get().payload['image_notes'], '')

    def test_worker_result_fills_visit_draft_and_status_returns_soap(self):
        box_id = self._save()
        self._summarize(box_id)
        status = self.client.get(self.url('visit_ai_status') + f'?box_id={box_id}').json()
        self.assertEqual(status['status'], 'queued')
        self.assertNotIn('soap', status)

        job = self._worker(reverse('ai_worker:claim'), {'worker_id': 'clinic-gpu-1'}).json()['job']
        self.assertEqual(job['kind'], 'visit_soap')
        self._worker(reverse('ai_worker:result', args=[job['id']]),
                     {'worker_id': 'clinic-gpu-1', 'success': True, 'soap': GOOD_SOAP, 'model': 'qwen2.5:14b'})

        status = self.client.get(self.url('visit_ai_status') + f'?box_id={box_id}').json()
        self.assertEqual(status['status'], 'done')
        self.assertEqual(status['soap']['plan'], 'ตรวจเพิ่ม')
        self.assertEqual(status['gateway'], 'local:qwen2.5:14b')
        box = Box.objects.get(pk=box_id)
        self.assertEqual(box.contents['soap_source'], 'ai')
        self.assertEqual(box.contents['vitals']['pulse'], 76)

    def test_manual_soap_cancels_pending_job_and_late_result_is_dropped(self):
        box_id = self._save()
        self._summarize(box_id)
        job = self._worker(reverse('ai_worker:claim'), {'worker_id': 'clinic-gpu-1'}).json()['job']
        self.client.post(self.url('visit_manual'), {'box_id': box_id})
        self.assertEqual(AIJob.objects.get().status, AIJob.Status.CANCELLED)
        late = self._worker(reverse('ai_worker:result', args=[job['id']]),
                            {'worker_id': 'clinic-gpu-1', 'success': True, 'soap': GOOD_SOAP})
        self.assertEqual(late.status_code, 409)
        self.assertEqual(Box.objects.get(pk=box_id).contents['soap_source'], 'manual')

    def test_status_is_only_for_own_draft(self):
        box_id = self._save()
        self._summarize(box_id)
        other = User.objects.create_user(username='doc_vq', password='DocPass2026!x', role=User.Role.DOCTOR)
        self.client.force_login(other)
        self.assertEqual(self.client.get(self.url('visit_ai_status') + f'?box_id={box_id}').status_code, 404)


class VisitSoapLocalEndpointTests(TestCase):
    """ai_service ในเครื่อง AI: ทาง Ollama รับคำบรรยายรูปเป็นข้อความ และ endpoint บรรยายรูปเคารพ AI_MEDIA_PROVIDER"""

    def setUp(self):
        from starlette.testclient import TestClient
        from ai_service.config import config as ai_config
        from ai_service.main import app as fastapi_app
        self.ai_config = ai_config
        self.api = TestClient(fastapi_app, headers={'X-Internal-Token': ai_config.INTERNAL_API_TOKEN})

    def test_ollama_path_uses_image_notes_text(self):
        from unittest.mock import AsyncMock
        reply = {'success': True, 'content': json.dumps(GOOD_SOAP, ensure_ascii=False), 'provider': 'ollama',
                 'model': 'qwen2.5:14b', 'usage': {}}
        with patch.object(self.ai_config, 'SOAP_PROVIDER', 'ollama'), \
                patch('ai_service.main.gateway.call_ollama_chat', new=AsyncMock(return_value=reply)) as ollama:
            resp = self.api.post('/api/ai/visit/soap', data={'history': 'ปวดเข่า', 'vitals': '{}',
                                                             'image_notes': 'รูปที่ 1: ผื่นแดง'})
        self.assertTrue(resp.json()['success'])
        sent = ollama.call_args.kwargs['messages'][1]['content']
        self.assertIn('รูปที่ 1: ผื่นแดง', sent)
        self.assertIn('ยังไม่ผ่านการตรวจทางคลินิก', sent)

    def test_describe_images_blocked_when_media_provider_none(self):
        from ai_service.config import BotanyConfig
        # is_media_cloud_enabled เป็น classmethod อ่านค่าจากคลาส จึงต้อง patch ที่คลาส
        with patch.object(BotanyConfig, 'MEDIA_PROVIDER', 'none'), \
                patch('ai_service.main.gateway.call_gemini_json') as gem:
            resp = self.api.post('/api/ai/visit/describe-images', files=[('images', ('a.png', b'x', 'image/png'))])
        self.assertFalse(resp.json()['success'])
        gem.assert_not_called()


@override_settings(AI_SOAP_MODE='queue', AI_WORKER_TOKEN=WORKER_TOKEN, AI_JOB_STALE_MINUTES=10,
                   AI_JOB_MAX_ATTEMPTS=3, AI_WORKER_OFFLINE_SECONDS=90)
class AxesQueueTests(TestCase):
    """ร่างคะแนน 39 แกนแบบคิว: หน้า 39 แกนสร้างงาน, worker ร่าง, หน้าโหลดร่างมาเติมฟอร์ม"""

    def setUp(self):
        from patients.models import PatientHistory
        cache.clear()
        self.doctor = User.objects.create_user(username='doc_ax', password='DocPass2026!x', role=User.Role.DOCTOR)
        self.patient = Patient.objects.create(hn='HN-AX-1', first_name='วิชัย', last_name='มั่นคง',
                                              medical_history='เบาหวาน โทร 0898887777')
        PatientHistory.objects.create(patient=self.patient, doctor=self.doctor, subjective='ปัสสาวะบ่อย หิวน้ำ',
                                      objective='FBS 210', assessment='สมดุลกลูโคสบกพร่อง', plan='ตรวจ HbA1c')
        self.client.force_login(self.doctor)

    def _open_with_ai(self):
        return self.client.get(reverse('clinical:axes_explorer') + f'?patient_id={self.patient.pk}&auto_ai=1')

    def _worker(self, url, body):
        return self.client.post(url, data=json.dumps(body), content_type='application/json',
                                HTTP_X_WORKER_TOKEN=WORKER_TOKEN)

    def test_auto_ai_queues_job_instead_of_calling_ai(self):
        with patch('httpx.post') as direct:
            page = self._open_with_ai()
        direct.assert_not_called()
        self.assertContains(page, 'รอคิวเครื่อง AI ในคลินิก')
        job = AIJob.objects.get()
        self.assertEqual(job.kind, AIJob.Kind.AXES_SUGGEST)
        self.assertEqual(job.patient, self.patient)
        self.assertIsNone(job.box)
        self.assertEqual(job.payload['soap']['objective'], 'FBS 210')
        self.assertNotIn('0898887777', json.dumps(job.payload, ensure_ascii=False))
        self.assertNotIn('HN-AX-1', json.dumps(job.payload, ensure_ascii=False))

    def test_reopening_page_does_not_queue_twice(self):
        self._open_with_ai()
        self._open_with_ai()
        self.assertEqual(AIJob.objects.count(), 1)

    def test_round_trip_fills_form_with_validated_scores(self):
        self._open_with_ai()
        job = self._worker(reverse('ai_worker:claim'), {'worker_id': 'clinic-gpu-1'}).json()['job']
        self.assertEqual(job['kind'], 'axes_suggest')
        scores = {str(i): 50 for i in range(1, 40)}
        scores.update({'5': 82, '27': 140, '99': 70})  # 140 ต้องถูกตัดเป็น 100, แกน 99 ต้องถูกทิ้ง
        self._worker(reverse('ai_worker:result', args=[job['id']]),
                     {'worker_id': 'clinic-gpu-1', 'success': True, 'suggested_scores': scores,
                      'rationales': {'5': 'FBS 210 สูง'}, 'summary_insight': 'เน้นแกนกลูโคส', 'model': 'qwen2.5:14b'})
        stored = AIJob.objects.get()
        self.assertEqual(stored.status, AIJob.Status.DONE)
        self.assertEqual(stored.result['axes']['suggested_scores']['27'], 100)
        self.assertNotIn('99', stored.result['axes']['suggested_scores'])

        status = self.client.get(reverse('clinical:axes_ai_status') + f'?patient_id={self.patient.pk}').json()
        self.assertEqual(status['status'], 'done')
        page = self.client.get(reverse('clinical:axes_explorer') + f'?patient_id={self.patient.pk}&ai_job={stored.id}')
        self.assertContains(page, 'เครื่อง AI ในคลินิกร่างคะแนน 39 แกน')
        self.assertContains(page, 'value="82"')

    def test_unscored_axes_stay_empty_not_50(self):
        from intelligence.ai_jobs import clean_axes_result
        cleaned = clean_axes_result({'suggested_scores': {'1': 85, '5': 75}})
        self.assertEqual(cleaned['suggested_scores'], {'1': 85, '5': 75})

    def test_job_of_other_patient_is_not_loaded(self):
        self._open_with_ai()
        job = AIJob.objects.get()
        AIJob.objects.filter(pk=job.pk).update(status=AIJob.Status.DONE,
                                                result={'axes': {'suggested_scores': {'5': 91}, 'rationales': {}}})
        other = Patient.objects.create(hn='HN-AX-2', first_name='อื่น', last_name='อื่น')
        page = self.client.get(reverse('clinical:axes_explorer') + f'?patient_id={other.pk}&ai_job={job.id}')
        self.assertNotContains(page, 'value="91"')

    def test_unreadable_result_marks_failed(self):
        self._open_with_ai()
        job = self._worker(reverse('ai_worker:claim'), {'worker_id': 'clinic-gpu-1'}).json()['job']
        self._worker(reverse('ai_worker:result', args=[job['id']]),
                     {'worker_id': 'clinic-gpu-1', 'success': True, 'suggested_scores': 'garbage'})
        self.assertEqual(AIJob.objects.get().status, AIJob.Status.FAILED)

    def test_bad_patient_id_on_status_is_404(self):
        self.assertEqual(self.client.get(reverse('clinical:axes_ai_status') + '?patient_id=abc').status_code, 404)

    @override_settings(AI_SOAP_MODE='direct')
    def test_direct_mode_calls_ai_service(self):
        fake = MagicMock(status_code=200)
        fake.json.return_value = {'success': True, 'suggested_scores': {'5': 77}, 'rationales': {}}
        with patch('httpx.post', return_value=fake) as direct:
            self._open_with_ai()
        direct.assert_called_once()
        self.assertFalse(AIJob.objects.exists())


class SoapNormalizeTests(TestCase):
    """โมเดลในเครื่องบางครั้งตอบช่อง SOAP เป็นรายการ/อ็อบเจกต์ (เคยทำให้ ai_service ตอบ 500 บนเว็บจริง)"""

    def test_list_and_dict_fields_become_text(self):
        from ai_service.soap import normalize_soap
        soap = normalize_soap({'Subjective': 'ปวดหัว', 'objective': None,
                               'assessment': ['สมดุลกลูโคสบกพร่อง', 'มีสัญญาณอักเสบ'],
                               'plan': {'1': 'ตรวจ HbA1c', '2': 'ซักประวัติยา'}})
        self.assertEqual(soap['subjective'], 'ปวดหัว')
        self.assertEqual(soap['objective'], '')
        self.assertEqual(soap['assessment'], '- สมดุลกลูโคสบกพร่อง\n- มีสัญญาณอักเสบ')
        self.assertIn('ตรวจ HbA1c', soap['plan'])
        self.assertTrue(all(isinstance(v, str) for v in soap.values()))

    def test_intake_soap_endpoint_handles_list_assessment(self):
        from unittest.mock import AsyncMock
        from starlette.testclient import TestClient
        from ai_service.config import config as ai_config
        from ai_service.main import app as fastapi_app
        api = TestClient(fastapi_app, headers={'X-Internal-Token': ai_config.INTERNAL_API_TOKEN})
        reply = {'success': True, 'provider': 'ollama', 'model': 'qwen2.5:14b', 'usage': {},
                 'content': json.dumps({'subjective': 'เจ็บหน้าอก', 'objective': 'FBS 130',
                                        'assessment': ['สมดุลกลูโคสบกพร่อง', 'ควรประเมินด่วน'],
                                        'plan': ['ตรวจ HbA1c']}, ensure_ascii=False)}
        with patch('ai_service.soap.gateway.call_chat', new=AsyncMock(return_value=reply)):
            resp = api.post('/api/ai/soap', json={'complaint': 'เจ็บหน้าอก'})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['success'])
        self.assertFalse(data['is_fallback'])
        self.assertIn('สมดุลกลูโคสบกพร่อง', data['soap']['assessment'])
        self.assertEqual(data['soap']['plan'], 'ตรวจ HbA1c')


@override_settings(AI_SOAP_MODE='queue', AI_WORKER_TOKEN=WORKER_TOKEN, AI_JOB_STALE_MINUTES=10,
                   AI_JOB_MAX_ATTEMPTS=3, AI_WORKER_OFFLINE_SECONDS=90)
class ReportQueueTests(TestCase):
    """Precision Report แบบคิว (E1): สร้างฉบับไม่ใช้ AI ทันที แล้วเครื่อง AI ในคลินิกเขียนทับเมื่อเสร็จ"""

    def setUp(self):
        from clinical.models import BiologicalRecord
        from patients.models import PatientHistory
        cache.clear()
        self.doctor = User.objects.create_user(username='doc_rq', password='DocPass2026!x', role=User.Role.DOCTOR)
        self.patient = Patient.objects.create(hn='HN-RQ-7', first_name='มานพ', last_name='ศรีสุข', phone='0861234567')
        PatientHistory.objects.create(patient=self.patient, doctor=self.doctor, subjective='คุณมานพ ปวดเข่า',
                                      objective='FBS 130', assessment='กลูโคสบกพร่อง', plan='ตรวจ HbA1c')
        BiologicalRecord.objects.create(patient=self.patient, doctor=self.doctor, axis_5=82, axis_27=70)
        self.client.force_login(self.doctor)

    def _create_report(self, status='draft'):
        with patch('clinical.services.report_ai.httpx.post') as direct:
            resp = self.client.post(reverse('clinical:report_create', args=[self.patient.pk]),
                                    {'doctor_summary': 'นัดคุณมานพติดตาม', 'status': status, 'use_ai': '1'})
        direct.assert_not_called()  # โหมดคิว: ไม่เรียก AI ตรงจาก VPS
        from clinical.models import AnalysisRecord
        return resp, AnalysisRecord.objects.get(patient=self.patient)

    def _worker(self, url, body):
        return self.client.post(url, data=json.dumps(body), content_type='application/json',
                                HTTP_X_WORKER_TOKEN=WORKER_TOKEN)

    def _editions(self):
        return {'physician': [{'title': 'บทที่ 1', 'content': ['[MEASURED] FBS 130', '[DERIVED] AXIS_5 82/100']}],
                'patient': [{'title': 'สรุปสำหรับคุณ', 'content': 'ระดับน้ำตาลค่อนข้างสูง AXIS_5 ได้ 82/100'}],
                'multiomics': []}

    def test_create_uses_grounded_report_then_queues_deidentified_job(self):
        resp, analysis = self._create_report()
        self.assertEqual(analysis.ai_editions_json['generated_by'], 'grounded_deterministic')
        self.assertTrue(analysis.ai_editions_json['physician'])
        job = AIJob.objects.get()
        self.assertEqual(job.kind, AIJob.Kind.REPORT_COMPOSE)
        self.assertEqual(job.analysis, analysis)
        sent = json.dumps(job.payload, ensure_ascii=False)
        for secret in ('มานพ', 'ศรีสุข', 'HN-RQ-7', '0861234567'):
            self.assertNotIn(secret, sent)
        self.assertIn('FBS 130', sent)
        page = self.client.get(reverse('clinical:report_preview', args=[analysis.pk]))
        self.assertContains(page, 'รอคิวเครื่อง AI ในคลินิก')

    def test_new_report_is_always_draft_even_if_form_says_approved(self):
        _, analysis = self._create_report(status='approved')
        self.assertEqual(analysis.status, 'draft')
        self.assertTrue(AIJob.objects.exists())  # แพทย์ต้องรอ AI เขียนเสร็จแล้วอ่านก่อนอนุมัติ

    def test_worker_result_replaces_editions_and_sanitizes_patient_edition(self):
        _, analysis = self._create_report()
        job = self._worker(reverse('ai_worker:claim'), {'worker_id': 'clinic-gpu-1'}).json()['job']
        self.assertEqual(job['kind'], 'report_compose')
        self._worker(reverse('ai_worker:result', args=[job['id']]),
                     {'worker_id': 'clinic-gpu-1', 'success': True, 'editions': self._editions(),
                      'model': 'qwen2.5:14b'})
        analysis.refresh_from_db()
        eds = analysis.ai_editions_json
        self.assertEqual(eds['generated_by'], 'ai_local')
        self.assertEqual(eds['gateway'], 'local:qwen2.5:14b')
        self.assertIn('- [MEASURED] FBS 130', eds['physician'][0]['content'])  # รายการ -> ข้อความ
        self.assertNotIn('AXIS_5', eds['patient'][0]['content'])  # ฉบับคนไข้ถูก sanitize
        self.assertTrue(eds['multiomics'])  # AI ไม่เขียน Omics -> คงฉบับเดิม
        self.assertEqual(AIJob.objects.get().status, AIJob.Status.DONE)

    def test_result_does_not_overwrite_approved_report(self):
        _, analysis = self._create_report()
        job = self._worker(reverse('ai_worker:claim'), {'worker_id': 'clinic-gpu-1'}).json()['job']
        type(analysis).objects.filter(pk=analysis.pk).update(status='approved')
        self._worker(reverse('ai_worker:result', args=[job['id']]),
                     {'worker_id': 'clinic-gpu-1', 'success': True, 'editions': self._editions()})
        analysis.refresh_from_db()
        self.assertEqual(analysis.ai_editions_json['generated_by'], 'grounded_deterministic')
        self.assertEqual(AIJob.objects.get().status, AIJob.Status.FAILED)

    def test_result_without_patient_edition_is_rejected(self):
        _, analysis = self._create_report()
        job = self._worker(reverse('ai_worker:claim'), {'worker_id': 'clinic-gpu-1'}).json()['job']
        self._worker(reverse('ai_worker:result', args=[job['id']]),
                     {'worker_id': 'clinic-gpu-1', 'success': True, 'editions': {'physician': [{'title': 'x', 'content': 'y'}]}})
        self.assertEqual(AIJob.objects.get().status, AIJob.Status.FAILED)

    def test_regenerate_queues_again_and_status_endpoint(self):
        _, analysis = self._create_report()
        AIJob.objects.update(status=AIJob.Status.DONE)
        self.client.post(reverse('clinical:report_ai_generate', args=[analysis.pk]), {'action': 'regenerate'})
        self.assertEqual(AIJob.objects.filter(status=AIJob.Status.QUEUED).count(), 1)
        data = self.client.get(reverse('clinical:report_ai_status', args=[analysis.pk])).json()
        self.assertEqual(data['status'], 'queued')

    def test_compose_endpoint_never_falls_back_to_cloud(self):
        from starlette.testclient import TestClient
        from ai_service.config import config as ai_config
        from ai_service.main import app as fastapi_app
        api = TestClient(fastapi_app, headers={'X-Internal-Token': ai_config.INTERNAL_API_TOKEN})
        with patch.object(ai_config, 'SOAP_PROVIDER', 'groq'), \
                patch('ai_service.main.gateway.call_gemini_json') as gem, \
                patch('ai_service.main.gateway.call_chat') as chat:
            resp = api.post('/api/v1/reports/compose', json={'patient_summary': 'x', 'has_omics': False})
        self.assertFalse(resp.json()['success'])
        gem.assert_not_called()
        chat.assert_not_called()
