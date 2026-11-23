"""กานดา: บอกโรคที่อาจเกี่ยวข้องได้แต่ไม่ฟันธง ชื่อคนไข้ไม่เข้า LLM และคำขอพบแพทย์ถึงคิวจริง"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from accounts.models import User
from ai_service import kanda
from clinical.models import Box
from clinical.test_intake import IntakeTestBase, _signed_post
from intelligence.models import AssistantMessage, AssistantThread
from patients import line_relay
from patients.line_service import LineFlexMessageBuilder
from patients.models import Patient


class WordingRuleTests(SimpleTestCase):
    def test_possible_condition_is_allowed(self):
        for text in ('ค่าน้ำตาลนี้อาจเกี่ยวข้องกับโรคเบาหวาน', 'แพทย์จะวินิจฉัยว่าเป็นโรคใดหลังตรวจ',
                     'ข้อมูลนี้ไม่ได้ยืนยันว่าคุณเป็นโรคเบาหวาน', 'หากแพทย์วินิจฉัยว่าเป็นเบาหวาน'):
            self.assertFalse(kanda.has_definite_claim(text), text)

    def test_definite_claim_is_blocked(self):
        for text in ('คุณเป็นโรคเบาหวาน', 'วินิจฉัยว่าเป็นเบาหวาน', 'ยืนยันว่าคุณเป็นมะเร็ง', 'You have diabetes'):
            self.assertTrue(kanda.has_definite_claim(text), text)

    def test_hedge_in_previous_sentence_does_not_excuse_claim(self):
        self.assertTrue(kanda.has_definite_claim('อาจมีหลายสาเหตุ.\nคุณเป็นโรคเบาหวาน'))

    def test_closing_uses_name_and_only_promises_when_request_is_possible(self):
        member = kanda.care_closing('สมชาย', can_request=True)
        self.assertIn('ไม่ทราบว่าคุณสมชายต้องการนัดหมายแพทย์', member)
        self.assertIn('จะแจ้งทีมแพทย์', member)
        guest = kanda.care_closing('', can_request=False)
        self.assertNotIn('จะแจ้งทีมแพทย์', guest)
        self.assertIn('LINE', guest)


class AiServiceTests(TestCase):
    def setUp(self):
        from starlette.testclient import TestClient
        from ai_service.config import config as ai_config
        from ai_service.main import app
        self.client_ai = TestClient(app)
        self.client_ai.__enter__()
        self.addCleanup(self.client_ai.__exit__, None, None, None)
        self.headers = {'X-Internal-Token': ai_config.INTERNAL_API_TOKEN}

    @staticmethod
    def _llm(text):
        return AsyncMock(return_value={'success': True, 'content': text, 'provider': 'groq', 'model': 'm', 'usage': {}})

    def _chat(self, llm, messages, url='/api/ai/assistant/chat', **extra):
        with patch('ai_service.main.gateway.call_chat', new=llm), \
                patch('ai_service.main.retrieve_tspi_knowledge', return_value=[]):
            return self.client_ai.post(url, headers=self.headers, json={'messages': messages, **extra}).json()

    def test_prompt_uses_kanda_and_possible_conditions(self):
        llm = self._llm('ตอบ')
        self._chat(llm, [{'role': 'user', 'content': 'ปวดหัว'}])
        prompt = llm.call_args.kwargs['messages'][0]['content']
        self.assertIn('กานดา', prompt)
        self.assertIn('อาจเกี่ยวข้องกับ', prompt)
        self.assertIn('ห้ามแนะนำยา', prompt)

    def test_care_closing_added_after_llm_without_sending_name(self):
        llm = self._llm(f'FBS 156 อาจเกี่ยวข้องกับโรคเบาหวาน {kanda.CARE_TOKEN}')
        data = self._chat(llm, [{'role': 'user', 'content': 'FBS 156'}], display_name='พัฒน์', care_can_request=True)
        self.assertTrue(data['care_options'])
        self.assertNotIn(kanda.CARE_TOKEN, data['answer'])
        self.assertIn('คุณพัฒน์', data['answer'])
        self.assertNotIn('พัฒน์', json.dumps(llm.call_args.kwargs['messages'], ensure_ascii=False))

    def test_previous_closing_with_name_is_not_resent_to_llm(self):
        llm = self._llm('เริ่มเป็นเมื่อไรคะ')
        old = f"อาจเกี่ยวข้องกับเบาหวาน\n\n{kanda.care_closing('พัฒน์')}"
        self._chat(llm, [{'role': 'user', 'content': 'FBS 156'}, {'role': 'assistant', 'content': old},
                         {'role': 'user', 'content': 'ต้องทำยังไง'}])
        self.assertNotIn('พัฒน์', json.dumps(llm.call_args.kwargs['messages'], ensure_ascii=False))

    def test_definite_diagnosis_is_replaced(self):
        data = self._chat(self._llm('คุณเป็นโรคเบาหวาน'), [{'role': 'user', 'content': 'FBS 156'}])
        self.assertEqual(data['blocked'], 'diagnosis')
        self.assertNotIn('คุณเป็นโรคเบาหวาน', data['answer'])
        self.assertTrue(data['answer'].startswith(kanda.DEFINITE_REPLY))

    def test_dose_advice_is_blocked_on_web_too(self):
        data = self._chat(self._llm('อาจเกี่ยวข้องกับเบาหวาน ให้กินยา 500 mg'), [{'role': 'user', 'content': 'FBS 156'}])
        self.assertEqual(data['blocked'], 'dosage')
        self.assertNotIn('500', data['answer'])

    def test_lab_units_are_not_mistaken_for_drug_doses(self):
        from ai_service.main import line_chat_safety
        for text in ('FBS 156 mg/dL สูงกว่าปกติ', 'TG 245 มก./ดล. สูง', 'HDL 34 mg / dL ต่ำ'):
            self.assertEqual(line_chat_safety(text)['blocked'], '', text)
        for text in ('กิน 500 mg/วัน', 'กินครั้งละ 500 มก.', 'วันละ 2 เม็ด'):
            self.assertEqual(line_chat_safety(text)['blocked'], 'dosage', text)

    def test_line_chat_adds_closing(self):
        llm = self._llm(f'อาจเกี่ยวข้องกับไมเกรน {kanda.CARE_TOKEN}')
        data = self._chat(llm, [{'role': 'user', 'content': 'ปวดหัวข้างเดียว'}], url='/api/ai/line/chat', display_name='พัฒน์')
        self.assertTrue(data['care_options'])
        self.assertIn('ไม่ทราบว่าคุณพัฒน์', data['answer'])


class PortalCareTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='pt_care', password='PatientPass2026!x', role=User.Role.PATIENT)
        self.patient = Patient.objects.create(hn='HN-CARE-1', first_name='พัฒน์', last_name='ทดสอบ', user=self.user)
        self.client.force_login(self.user)
        self.thread = AssistantThread.objects.create(user=self.user)
        AssistantMessage.objects.create(thread=self.thread, role='user', content='ปวดหัวมา 3 วัน')

    def _care(self, care_type, thread=None):
        url = reverse('portal_patient:assistant_care_api', args=[(thread or self.thread).pk])
        with patch('portal_patient.views_assistant.line_alerts.notify_care_request') as notify:
            resp = self.client.post(url, data=json.dumps({'type': care_type}), content_type='application/json')
        return resp, notify

    def test_request_reaches_staff_queue_once(self):
        resp, notify = self._care('telemedicine')
        self.assertEqual(resp.status_code, 200)
        notify.assert_called_once()
        box = Box.objects.get(patient=self.patient, source=Box.Source.WEB)
        self.assertEqual(box.status, Box.Status.DONE)
        self.assertEqual(box.contents['care_request']['type'], 'telemedicine')
        _, again = self._care('telemedicine')
        again.assert_not_called()

    def test_invalid_type_rejected(self):
        self.assertEqual(self._care('other')[0].status_code, 400)

    def test_cannot_request_on_another_users_thread(self):
        other = User.objects.create_user(username='pt_care2', password='PatientPass2026!x', role=User.Role.PATIENT)
        foreign = AssistantThread.objects.create(user=other)
        self.assertEqual(self._care('clinic', foreign)[0].status_code, 404)


class LineCareTests(IntakeTestBase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.ai_background.side_effect = lambda func, *args: func(*args)

    def _event(self, event_id='care1', data='action=care_clinic'):
        return {'type': 'postback', 'replyToken': f'rt-{event_id}', 'webhookEventId': event_id,
                'source': {'userId': 'U_INTAKE_1'}, 'postback': {'data': data}}

    def _press(self, event):
        with patch('patients.views_line.LineMessagingService.reply_message', return_value=True) as reply, \
                patch('patients.views_line.line_alerts.notify_care_request') as notify:
            _signed_post(self.client, [event])
        return reply, notify

    def test_reply_card_has_both_care_buttons(self):
        card = LineFlexMessageBuilder.build_assistant_reply(f"อาจเกี่ยวข้องกับไมเกรน\n\n{kanda.care_closing('พัฒน์')}")
        body = json.dumps(card, ensure_ascii=False)
        self.assertIn('action=care_clinic', body)
        self.assertIn('action=care_telemedicine', body)
        self.assertIn('กานดา', body)

    def test_press_creates_queue_item(self):
        reply, notify = self._press(self._event())
        notify.assert_called_once()
        box = Box.objects.get(patient=self.patient, source=Box.Source.LINE)
        self.assertEqual(box.status, Box.Status.DONE)
        self.assertEqual(box.contents['care_request']['type'], 'clinic')
        self.assertIn('กานดารับเรื่อง', self._reply_text(reply))

    def test_press_after_bot_off_still_reaches_team_and_not_sales(self):
        self.line_user.bot_enabled = False
        self.line_user.save()
        event = self._event('care2', 'action=care_telemedicine')
        self.assertEqual(line_relay.events_for_old_system([event]), [])
        _, notify = self._press(event)
        notify.assert_called_once()
        self.line_user.refresh_from_db()
        self.assertFalse(self.line_user.bot_enabled)
