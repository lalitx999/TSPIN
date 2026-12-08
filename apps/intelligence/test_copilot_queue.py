"""
E3: AI Copilot (หน้า AI Physician + ปุ่มลอย) ตอบด้วยเครื่อง AI ในคลินิกผ่านคิว

ครอบคลุม: payload ไม่มีชื่อ/HN/เบอร์, คำถามแต่ละข้อเป็นงานใหม่, คำตอบไหลกลับเป็น SSE รูปแบบเดิม,
เครื่องออฟไลน์แจ้งชัดว่าไม่ได้ใช้ AI, หมดเวลายกเลิกงานที่ยังไม่เริ่ม, ฝั่ง ai_service แนบบริบท/กติกาหลักฐาน
"""

import json
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from accounts.models import User
from intelligence import ai_jobs, copilot_queue
from intelligence.models import AIConsultationSession, AIJob
from intelligence.services import ClinicalCopilotEngine
from patients.models import Patient

WORKER = 'clinic-gpu-1'


def _decode(sse: str):
    """รวม chunk และ status จากข้อความ SSE"""
    chunks, statuses, done = [], [], False
    for line in sse.splitlines():
        if line.startswith('data:'):
            data = json.loads(line[5:].strip())
            chunks.append(data.get('chunk') or '')
            if data.get('status'):
                statuses.append(data['status'])
            done = done or bool(data.get('done'))
    return ''.join(chunks), statuses, done


def _finish_job(answer='คำตอบจากเครื่อง AI: ควรตรวจ ferritin เพิ่มเติม', success=True, error=''):
    job = ai_jobs.claim_next(WORKER)
    ai_jobs.complete(job.pk, WORKER, {'success': success, 'answer': answer, 'mode': 'case_options',
                                      'model': 'medgemma2:e4b', 'error': error})
    return job


@override_settings(AI_SOAP_MODE='queue', AI_WORKER_OFFLINE_SECONDS=90, AI_JOB_STALE_MINUTES=10,
                   AI_JOB_MAX_ATTEMPTS=3, AI_COPILOT_WAIT_SECONDS=240)
class CopilotQueueTests(TestCase):
    def setUp(self):
        cache.clear()
        self.doctor = User.objects.create_user(username='doc_cq', password='DocPass2026!x', role=User.Role.DOCTOR)
        self.patient = Patient.objects.create(hn='HN-CQ-77', first_name='สมศรี', last_name='ใจดีมาก',
                                              phone='0891234567')

    def _online(self):
        ai_jobs.mark_worker_seen(WORKER)

    def test_direct_mode_does_not_queue(self):
        self._online()
        with override_settings(AI_SOAP_MODE='direct'):
            self.assertIsNone(copilot_queue.stream_answer(self.doctor, 'คำถาม', self.patient))
        self.assertFalse(AIJob.objects.exists())

    def test_worker_offline_does_not_queue(self):
        self.assertIsNone(copilot_queue.stream_answer(self.doctor, 'คำถาม', self.patient))
        self.assertFalse(AIJob.objects.exists())

    def test_payload_has_no_identity(self):
        self._online()
        context = ('HN: HN-CQ-77 | ชื่อ-สกุล: สมศรี ใจดีมาก | อายุ 52\n'
                   'อาการ: อ่อนเพลีย คุณสมศรีโทรมาจาก 0891234567\nAxis 15: 72/100')
        copilot_queue.stream_answer(self.doctor, 'สมศรี ใจดีมาก HN-CQ-77 ควรตรวจอะไรเพิ่ม', self.patient,
                                    context, '- งานวิจัย A (ในหลอดทดลอง)')
        job = AIJob.objects.get()
        self.assertEqual(job.kind, AIJob.Kind.COPILOT_ANSWER)
        self.assertEqual(job.patient, self.patient)  # ผูกคนไข้ไว้ฝั่งเซิร์ฟเวอร์เท่านั้น
        blob = json.dumps(job.payload, ensure_ascii=False)
        for secret in ('สมศรี', 'ใจดีมาก', 'HN-CQ-77', '0891234567'):
            self.assertNotIn(secret, blob)
        self.assertNotIn('patient_id', job.payload)
        self.assertIn('ควรตรวจอะไรเพิ่ม', job.payload['query'])
        self.assertIn('อ่อนเพลีย', job.payload['context'])
        self.assertIn('Axis 15', job.payload['context'])
        self.assertIn('ในหลอดทดลอง', job.payload['knowledge'])

    def test_latest_soap_is_added_and_deidentified(self):
        from patients.models import PatientHistory
        self._online()
        PatientHistory.objects.create(patient=self.patient, subjective='คุณสมศรีเหนื่อยง่าย FBS 130',
                                      assessment='สงสัยภาวะก่อนเบาหวาน', vitals={'bp_systolic': 128, 'bp_diastolic': 82})
        copilot_queue.stream_answer(self.doctor, 'ควรตรวจอะไร', self.patient, 'Axis 1 (X): คะแนน 75.0')
        context = AIJob.objects.get().payload['context']
        self.assertTrue(context.startswith('=== SOAP ล่าสุด'))
        self.assertIn('FBS 130', context)
        self.assertIn('ก่อนเบาหวาน', context)
        self.assertIn('SBP 128', context)
        self.assertIn('Axis 1', context)
        self.assertNotIn('สมศรี', context)

    def test_no_soap_keeps_context(self):
        self._online()
        copilot_queue.stream_answer(self.doctor, 'q', self.patient, 'Axis 1 (X): คะแนน 75.0')
        self.assertEqual(AIJob.objects.get().payload['context'], 'Axis 1 (X): คะแนน 75.0')

    def test_each_question_is_a_new_job(self):
        self._online()
        copilot_queue.stream_answer(self.doctor, 'ข้อหนึ่ง', self.patient)
        copilot_queue.stream_answer(self.doctor, 'ข้อสอง', self.patient)
        self.assertEqual(AIJob.objects.filter(kind=AIJob.Kind.COPILOT_ANSWER).count(), 2)

    def test_answer_streams_back_as_chunks(self):
        self._online()
        long_answer = 'ผลวิเคราะห์ ' * 40
        gen = copilot_queue.stream_answer(self.doctor, 'ควรตรวจอะไร', self.patient,
                                          sleep=lambda s: _finish_job(long_answer))
        text, statuses, done = _decode(''.join(gen))
        self.assertEqual(text, long_answer.strip())
        self.assertTrue(statuses)  # มีสถานะ "กำลังคิด" แยกจากคำตอบ
        self.assertTrue(done)
        job = AIJob.objects.get()
        self.assertEqual(job.status, AIJob.Status.DONE)
        self.assertEqual(job.result['answer'], long_answer.strip())

    def test_failed_job_reports_error(self):
        self._online()
        gen = copilot_queue.stream_answer(self.doctor, 'คำถาม', self.patient,
                                          sleep=lambda s: _finish_job(answer='', success=False, error='CUDA error'))
        text, _, done = _decode(''.join(gen))
        self.assertIn('ตอบไม่สำเร็จ', text)
        self.assertIn('CUDA error', text)
        self.assertTrue(done)

    def test_empty_answer_marks_failed(self):
        self._online()
        AIJob.objects.all().delete()
        copilot_queue.stream_answer(self.doctor, 'คำถาม', self.patient)
        job = _finish_job(answer='   ')
        job.refresh_from_db()
        self.assertEqual(job.status, AIJob.Status.FAILED)

    def test_timeout_cancels_queued_job(self):
        self._online()
        ticks = iter(range(0, 100000, 100))
        gen = copilot_queue.stream_answer(self.doctor, 'คำถาม', self.patient,
                                          sleep=lambda s: None, clock=lambda: next(ticks))
        text, _, done = _decode(''.join(gen))
        self.assertIn('นานเกินกำหนด', text)
        self.assertTrue(done)
        self.assertEqual(AIJob.objects.get().status, AIJob.Status.CANCELLED)

    def test_keepalive_while_waiting_in_queue(self):
        self._online()
        ticks = iter([0, 0, 0, 11, 11, 11, 11, 11, 11])
        calls = {'n': 0}

        def sleep(_):
            calls['n'] += 1
            if calls['n'] == 2:
                _finish_job('ok')

        gen = copilot_queue.stream_answer(self.doctor, 'คำถาม', self.patient, sleep=sleep, clock=lambda: next(ticks))
        raw = ''.join(gen)
        self.assertIn(': keepalive', raw)
        self.assertEqual(_decode(raw)[0], 'ok')

    def test_ai_physician_offline_shows_not_ai_notice(self):
        with patch('httpx.Client') as client:
            client.side_effect = OSError('no ai_service')
            raw = ''.join(ClinicalCopilotEngine.generate_streaming_consultation(
                query='วิเคราะห์อาการ', patient=self.patient, user=self.doctor))
        text, _, _ = _decode(raw)
        self.assertTrue(text.startswith('⚠️ เครื่อง AI ในคลินิกออฟไลน์'))
        self.assertFalse(AIJob.objects.exists())

    def test_ai_physician_view_uses_queue(self):
        self._online()
        session = AIConsultationSession.objects.create(patient=self.patient, doctor=self.doctor)
        self.client.force_login(self.doctor)
        resp = self.client.get(reverse('intelligence:ai_stream'), {'session_id': session.pk, 'q': 'ควรตรวจอะไร'})
        self.assertEqual(resp.status_code, 200)
        gen = iter(resp.streaming_content)
        first = next(gen)  # generator ของหน้านี้สร้างงานตอนเริ่ม stream แล้วส่งสถานะแรก
        _finish_job('คำตอบหน้า AI Physician')
        raw = (first + b''.join(gen)).decode()
        self.assertEqual(_decode(raw)[0], 'คำตอบหน้า AI Physician')
        self.assertEqual(AIJob.objects.get().requested_by, self.doctor)

    def test_floating_copilot_uses_queue(self):
        self._online()
        self.client.force_login(self.doctor)
        resp = self.client.post(reverse('clinical:copilot_stream'),
                                data=json.dumps({'message': 'สรุปเคสนี้', 'patient_id': self.patient.pk}),
                                content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        job = AIJob.objects.get()  # งานสร้างตั้งแต่ตอนเรียก view
        blob = json.dumps(job.payload, ensure_ascii=False)
        self.assertNotIn('HN-CQ-77', blob)
        self.assertNotIn('สมศรี', blob)
        _finish_job('คำตอบปุ่มลอย')
        raw = b''.join(resp.streaming_content).decode()
        self.assertEqual(_decode(raw)[0], 'คำตอบปุ่มลอย')


class CdssCopilotContextTests(SimpleTestCase):
    def test_context_and_rules_are_attached_and_resanitized(self):
        from ai_service import main as ai_main
        req = ai_main.CDSSQueryRequest(query='ควรเลือกอะไร', context='โทร 0891234567 อ่อนเพลีย',
                                       knowledge='- Kerra (ในหลอดทดลอง)')
        prompt = ai_main._with_copilot_context('PROMPT', req)
        self.assertIn('อ่อนเพลีย', prompt)
        self.assertNotIn('0891234567', prompt)
        self.assertIn('Kerra', prompt)
        self.assertIn("ห้ามเขียนว่า 'ยืนยันแล้ว'", prompt)
        self.assertTrue(prompt.index('PROMPT') < prompt.index('กติกาเพิ่มเติม'))

    def test_axis_numbers_in_context_get_official_names(self):
        from ai_service import axis_registry, main as ai_main
        req = ai_main.CDSSQueryRequest(query='q', context='แกนผิดปกติ: Axis 8 (68/100), axis 15 (72/100), Axis 99')
        prompt = ai_main._with_copilot_context('PROMPT', req)
        self.assertIn(f"Axis 8: {axis_registry.OFFICIAL_39_AXES[8]}", prompt)
        self.assertIn(f"Axis 15: {axis_registry.OFFICIAL_39_AXES[15]}", prompt)
        self.assertNotIn('Axis 99:', prompt)

    def test_without_context_only_rules_added(self):
        from ai_service import main as ai_main
        prompt = ai_main._with_copilot_context('PROMPT', ai_main.CDSSQueryRequest(query='q'))
        self.assertTrue(prompt.startswith('PROMPT'))
        self.assertNotIn('บริบทผู้ป่วย', prompt)


class PriorityAxesTests(SimpleTestCase):
    CONTEXT = ('- Axis 1 (Systemic Inflammatory Load): คะแนน 75.0 [เสื่อมหน้าที่ (Functional)] | D1: Immune\n'
               '- Axis 5 (Glucose–Insulin Regulation): คะแนน 50.0 [ควรดูแล] | D2: Metabolic\n'
               'แกนผิดปกติ: Axis 15 (72/100), Axis 8 (68/100)\n'
               '- Axis 2 (Immune Homeostasis): คะแนน 70.0 | D1')

    def test_abnormal_axes_ranked_by_score(self):
        from ai_service import main as ai_main
        self.assertEqual(ai_main._priority_axes_from_context(self.CONTEXT), [1, 15, 2, 8])
        self.assertEqual(ai_main._priority_axes_from_context(''), [])

    def test_prompt_requires_covering_abnormal_axes(self):
        from ai_service import main as ai_main
        prompt = ai_main._with_copilot_context('PROMPT', ai_main.CDSSQueryRequest(query='q', context=self.CONTEXT))
        self.assertIn('Axis 1: Systemic Inflammatory Load (คะแนน 75)', prompt)
        self.assertIn('ต้องอธิบายทุกแกนในรายการนี้ก่อนแกนอื่น', prompt)
        self.assertNotIn('คะแนน 50', prompt.split('กติกาเพิ่มเติม')[1])

    def test_selection_puts_patient_axes_first(self):
        from ai_service import cdss
        from intelligence.test_cdss_retrieval import _brain
        out = cdss.select_matching_map_entries('ข้อเข่า เอ็น กระดูก', _brain()['domain_axis_product_map'], 4,
                                               priority_axes=[15, 8])
        first_two = [line.split('->')[1].strip().split(':')[0] for line in out.splitlines()[:2]]
        self.assertEqual(first_two, ['Axis 15', 'Axis 8'])


class EfficacyNoticeTests(SimpleTestCase):
    def test_claim_gets_notice_once(self):
        from ai_service import main as ai_main
        out = ai_main._with_efficacy_notice('ผลิตภัณฑ์ KS อาจช่วยลดภาวะน้ำตาลในเลือดสูง')
        self.assertIn('ไม่ใช่หลักฐานประสิทธิผล', out)
        self.assertEqual(ai_main._with_efficacy_notice(out), out)

    def test_plain_answer_untouched(self):
        from ai_service import main as ai_main
        text = 'หมวดที่จับคู่ในตาราง: 5. Blood Glucose & Insulin Balance [สถานะ: ตรงขอบเขต]'
        self.assertEqual(ai_main._with_efficacy_notice(text), text)


class GuardrailItemListTests(SimpleTestCase):
    def _check(self, text):
        from ai_service import axis_registry
        from ai_service.guardrail import ClinicalGuardrail
        return ClinicalGuardrail.validate_domain_axis_grounding(
            text, axis_registry.OFFICIAL_12_DOMAINS, axis_registry.OFFICIAL_39_AXES)

    def test_product_list_after_axis_is_not_flagged(self):
        self.assertTrue(self._check('Axis 15: Kerra, NAC, Vitamin C')['is_grounded'])
        self.assertTrue(self._check('Axis 15: - Kerra')['is_grounded'])

    def test_score_after_axis_is_not_flagged(self):
        self.assertTrue(self._check('Axis 15 (72/100), Axis 8: คะแนน 68')['is_grounded'])

    def test_wrong_axis_name_still_flagged(self):
        self.assertFalse(self._check('Axis 15: Bone Density Regulation')['is_grounded'])
