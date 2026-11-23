"""Red flag: ต้องจับอาการฉุกเฉิน บอกให้โทร 1669 ก่อน และทำงานได้แม้ AI หรือโควตาใช้ไม่ได้"""

import json
from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from ai_service import red_flags
from clinical.models import Box
from clinical.test_intake import IntakeTestBase, _signed_post, _text_event
from core.views import GUEST_DAILY_LIMIT_PER_IP
from intelligence.models import AssistantThread
from patients import line_relay
from patients.models import Patient


class DetectorTests(SimpleTestCase):
    def assertRule(self, text, rule_id, recent=()):
        hit = red_flags.detect(text, recent)
        self.assertIsNotNone(hit, text)
        self.assertEqual(hit.rule_id, rule_id, text)

    def test_each_emergency_group(self):
        cases = {
            'พ่อหมดสติ ปลุกไม่ตื่น': 'unresponsive',
            'แน่นหน้าอกร้าวแขน เหงื่อแตก': 'cardiac',
            'เจ็บอกมาก': 'cardiac',
            'ปากเบี้ยว พูดไม่ชัด': 'stroke',
            'แม่กำลังชักเกร็ง': 'seizure',
            'หายใจลำบากมาก': 'breathing',
            'กินยาแล้วลิ้นบวม': 'anaphylaxis',
            'อาเจียนเป็นเลือด': 'bleeding',
            'ไม่อยากมีชีวิตอยู่แล้ว': 'self_harm',
            'เด็กกินยาเกินขนาด': 'poisoning',
        }
        for text, rule_id in cases.items():
            self.assertRule(text, rule_id)

    def test_negated_symptoms_do_not_alarm(self):
        for text in ('ไม่แน่นหน้าอก', 'ไม่มีอาการเจ็บหน้าอก', 'ปฏิเสธหายใจลำบาก', 'หายเจ็บหน้าอกแล้ว',
                     'ไม่มีการแพ้ยาและไม่มีโรคประจำตัว'):
            self.assertIsNone(red_flags.detect(text), text)

    def test_negation_elsewhere_does_not_hide_emergency(self):
        for text in ('นอนไม่หลับ แน่นหน้าอก', 'นอนไม่หลับแน่นหน้าอก', 'กินไม่ได้เจ็บหน้าอก', 'ไม่หายแน่นหน้าอกเลย',
                     'ไม่มีไข้ แต่หายใจลำบาก'):
            self.assertIsNotNone(red_flags.detect(text), text)

    def test_ordinary_words_do_not_alarm(self):
        for text in ('แน่นอนครับ', 'ชักช้าจัง', 'ชักชวนเพื่อนมาตรวจ', 'ปวดหลังมา 3 วัน', 'ขอดูผลแล็บ'):
            self.assertIsNone(red_flags.detect(text), text)

    def test_spaced_term_is_detected(self):
        self.assertRule('แน่น หน้าอก', 'cardiac')

    def test_symptoms_told_across_messages(self):
        self.assertIsNone(red_flags.detect('ปวดร้าวแขนซ้าย'))
        self.assertRule('ตอนนี้เหงื่อแตก', 'cardiac', recent=['ปวดร้าวแขนซ้าย'])

    def test_old_combo_does_not_keep_alarming_on_unrelated_message(self):
        recent = ['ปวดร้าวแขนซ้าย', 'เหงื่อแตก']
        self.assertIsNone(red_flags.detect('ขอบคุณค่ะ', recent))

    def test_message_starts_with_1669_and_names_condition_and_risk(self):
        text = red_flags.message(red_flags.detect('แน่นหน้าอกร้าวแขน เหงื่อแตก'))
        self.assertTrue(text.startswith('โทร 1669 ทันที'))
        self.assertIn('กล้ามเนื้อหัวใจขาดเลือดเฉียบพลัน', text)
        self.assertIn('หัวใจหยุดเต้น', text)
        self.assertNotIn('ทีมแพทย์', text)

    def test_self_harm_message_gives_support_lines(self):
        text = red_flags.message(red_flags.detect('อยากฆ่าตัวตาย'))
        self.assertIn('1669', text.split('\n')[0])
        self.assertIn('1323', text)


class GuestChatTests(TestCase):
    def setUp(self):
        cache.clear()
        self.url = reverse('core:guest_assistant_api')

    def _ask(self, text):
        return self.client.post(self.url, data=json.dumps({'messages': [{'role': 'user', 'content': text}]}),
                                content_type='application/json')

    def test_emergency_works_after_quota_without_calling_ai(self):
        today = timezone.localdate().strftime('%Y%m%d')
        cache.set(f'guest_asst_127.0.0.1_{today}', GUEST_DAILY_LIMIT_PER_IP)
        self.assertEqual(self._ask('ถามทั่วไป').status_code, 429)  # ยืนยันว่าโควตาหมดจริง
        with patch('httpx.post') as post:
            data = self._ask('แน่นหน้าอก เหงื่อแตก').json()
        post.assert_not_called()
        self.assertEqual(data['kind'], 'emergency')
        self.assertTrue(data['answer'].startswith('โทร 1669'))
        self.assertNotIn('ทีมแพทย์', data['answer'])


class PortalChatTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='pt_flag', password='PatientPass2026!x', role=User.Role.PATIENT)
        self.patient = Patient.objects.create(hn='HN-FLAG-1', first_name='ผู้ป่วย', last_name='ทดสอบ', user=self.user)
        self.client.force_login(self.user)
        self.thread = AssistantThread.objects.create(user=self.user)

    def test_emergency_skips_ai_and_flags_case_for_staff(self):
        url = reverse('portal_patient:assistant_send_api', args=[self.thread.pk])
        with patch('portal_patient.views_assistant.httpx.post') as post, \
                patch('portal_patient.views_assistant.line_alerts.notify_emergency') as notify:
            resp = self.client.post(url, data={'text': 'ปากเบี้ยว พูดไม่ชัด'})
        self.assertEqual(resp.status_code, 200, resp.content)
        post.assert_not_called()
        notify.assert_called_once()
        reply = resp.json()['messages'][-1]
        self.assertEqual(reply['kind'], 'emergency')
        self.assertIn('เข้าคิวด่วนของทีมแพทย์', reply['content'])
        self.assertTrue(Box.objects.get(patient=self.patient, source=Box.Source.WEB).contents.get('red_flag'))


class LineRedFlagTests(IntakeTestBase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.ai_background.side_effect = lambda func, *args: func(*args)

    def _ask(self, text, event_id):
        fake = MagicMock(status_code=200)
        fake.json.return_value = {'answer': 'เริ่มเป็นเมื่อไรคะ', 'kind': 'answer', 'sources': [], 'usage': {}}
        with patch('patients.line_ai.httpx.post', return_value=fake) as post, \
                patch('patients.views_line.LineMessagingService.reply_message', return_value=True) as reply, \
                patch('patients.views_line.line_alerts.notify_emergency') as notify:
            _signed_post(self.client, [_text_event('U_INTAKE_1', event_id, text)])
        return post, reply, notify

    def test_emergency_beats_appointment_command(self):
        post, reply, notify = self._ask('นัดหมอหน่อย เจ็บหน้าอกมาก', 'rf1')
        post.assert_not_called()
        notify.assert_called_once()
        body = self._reply_text(reply)
        self.assertIn('tel:1669', body)
        self.assertIn('กล้ามเนื้อหัวใจขาดเลือดเฉียบพลัน', body)

    def test_symptoms_across_line_messages_trigger_alert(self):
        post, _, notify = self._ask('ปวดร้าวแขนซ้าย', 'rf2')
        post.assert_called_once()
        notify.assert_not_called()
        post, reply, notify = self._ask('ตอนนี้เหงื่อแตก', 'rf3')
        post.assert_not_called()
        notify.assert_called_once()
        self.assertIn('tel:1669', self._reply_text(reply))

    def test_lab_word_while_bot_off_goes_to_sales_not_1669(self):
        self.line_user.bot_enabled = False
        self.line_user.save()
        event = _text_event('U_INTAKE_1', 'rf4', 'ขอผลแล็บ')
        self.assertEqual(line_relay.events_for_old_system([event]), [event])
        _, reply, notify = self._ask('ขอผลแล็บ', 'rf4')
        reply.assert_not_called()
        notify.assert_not_called()
