"""แชทภาษาอังกฤษสำหรับชาวต่างชาติ: red flag ต้องจับคำอังกฤษได้เสมอ และกานดาตอบภาษาเดียวกับที่ผู้ใช้พิมพ์"""

import json
from unittest.mock import AsyncMock, patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from ai_service import axis_evidence, kanda, red_flags


class EnglishRedFlagTests(SimpleTestCase):
    def test_english_emergencies_are_detected(self):
        cases = {
            'My father passed out and is not breathing': 'unresponsive',
            'I have severe chest pain': 'cardiac',
            'Her face drooping and slurred speech': 'stroke',
            'He is having a seizure': 'seizure',
            "I can't breathe": 'breathing',
            'Swollen tongue after eating peanuts': 'anaphylaxis',
            'Vomiting blood since this morning': 'bleeding',
            'I want to die': 'self_harm',
            'My son took too many pills': 'poisoning',
        }
        for text, rule_id in cases.items():
            hit = red_flags.detect(text)
            self.assertIsNotNone(hit, text)
            self.assertEqual(hit.rule_id, rule_id, text)

    def test_english_negation_and_whole_words(self):
        self.assertIsNone(red_flags.detect('No chest pain, just a mild cough'))
        self.assertIsNone(red_flags.detect('I am not unconscious, just tired'))
        self.assertIsNone(red_flags.detect('I feel distressed about work'))

    def test_english_combo_across_messages(self):
        hit = red_flags.detect('now I am sweating a lot', ['pain radiating to my arm'])
        self.assertEqual(hit.rule_id, 'cardiac')

    def test_english_message_starts_with_1669(self):
        for rule in red_flags.RULES:
            hit = red_flags.RedFlagHit(rule=rule, terms=(), rule_ids=(rule.rule_id,))
            text = red_flags.message(hit, language='en')
            self.assertIn('1669', text.split('\n')[0], rule.rule_id)
            self.assertNotRegex(text, r'[฀-๿]', rule.rule_id)

    def test_reply_language_follows_what_the_user_typed(self):
        self.assertEqual(red_flags.reply_language('chest pain', 'th'), 'en')
        self.assertEqual(red_flags.reply_language('เจ็บหน้าอก', 'en'), 'th')
        self.assertEqual(red_flags.reply_language('130', 'en'), 'en')
        self.assertEqual(red_flags.reply_language('130', 'th'), 'th')
        # คนไทยมักพิมพ์ค่าแล็บเป็นตัวย่ออังกฤษ ต้องไม่ถูกเปลี่ยนเป็นภาษาอังกฤษ
        self.assertEqual(red_flags.reply_language('FBS 156 mg/dL', 'th'), 'th')
        self.assertEqual(red_flags.reply_language('HbA1c 6.1%', 'th'), 'th')


class EnglishTextTests(SimpleTestCase):
    def test_english_closing_and_markers(self):
        closing = kanda.care_closing('Anna', can_request=True, language='en')
        self.assertTrue(closing.startswith(kanda.CARE_MARKER_EN))
        self.assertIn('Anna', closing)
        self.assertIn('telemedicine', closing)
        self.assertEqual(kanda.strip_closing(f'answer\n\n{closing}'), 'answer')

    def test_english_axis_block_has_no_thai(self):
        result = axis_evidence.assess('I am tired all the time and my fasting glucose is 130 mg/dL')
        block = result.render('en')
        self.assertTrue(block.startswith(kanda.AXIS_MARKER_EN))
        self.assertIn('A5 Glucose–Insulin Regulation: enough data to assess', block)
        self.assertNotRegex(block, r'[฀-๿]')


class EnglishAiServiceTests(TestCase):
    def setUp(self):
        from starlette.testclient import TestClient
        from ai_service.config import config as ai_config
        from ai_service.main import app
        self.client_ai = TestClient(app)
        self.client_ai.__enter__()
        self.addCleanup(self.client_ai.__exit__, None, None, None)
        self.headers = {'X-Internal-Token': ai_config.INTERNAL_API_TOKEN}

    def _chat(self, answer, text, **extra):
        llm = AsyncMock(return_value={'success': True, 'content': answer, 'provider': 'groq', 'model': 'm', 'usage': {}})
        with patch('ai_service.main.gateway.call_chat', new=llm), \
                patch('ai_service.main.retrieve_tspi_knowledge', return_value=[]):
            data = self.client_ai.post('/api/ai/assistant/chat', headers=self.headers,
                                       json={'messages': [{'role': 'user', 'content': text}], **extra}).json()
        return data, llm

    def test_english_question_gets_english_prompt_and_closing(self):
        data, llm = self._chat(f'High fasting glucose may be related to prediabetes. {kanda.CARE_TOKEN}',
                               'My fasting glucose is 130 mg/dL', care_can_request=True)
        prompt = llm.call_args.kwargs['messages'][0]['content']
        self.assertIn(kanda.ENGLISH_RULES, prompt)
        self.assertIn('ห้ามแนะนำยา', prompt)  # กติกาความปลอดภัยเดิมยังอยู่ครบ
        self.assertEqual(data['language'], 'en')
        self.assertIn(kanda.AXIS_MARKER_EN, data['answer'])
        self.assertIn(kanda.CARE_MARKER_EN, data['answer'])
        self.assertNotIn(kanda.CARE_MARKER, data['answer'])

    def test_english_emergency_skips_llm(self):
        data, llm = self._chat('unused', 'Severe chest pain and sweating')
        llm.assert_not_called()
        self.assertEqual(data['kind'], 'emergency')
        self.assertTrue(data['answer'].startswith('Call 1669'))

    def test_english_definite_diagnosis_is_replaced(self):
        data, _ = self._chat('You definitely have diabetes.', 'My fasting glucose is 130')
        self.assertEqual(data['blocked'], 'diagnosis')
        self.assertTrue(data['answer'].startswith(kanda.DEFINITE_REPLY_EN))

    def test_thai_question_on_english_page_stays_thai(self):
        data, llm = self._chat('ตอบ', 'ปวดหัว', ui_language='en')
        self.assertNotIn(kanda.ENGLISH_RULES, llm.call_args.kwargs['messages'][0]['content'])
        self.assertEqual(data['language'], 'th')


class EnglishGuestPageTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_english_emergency_on_guest_api(self):
        with patch('httpx.post') as post:
            resp = self.client.post(reverse('core:guest_assistant_api'),
                                    data=json.dumps({'messages': [{'role': 'user', 'content': "I can't breathe"}]}),
                                    content_type='application/json')
        post.assert_not_called()
        data = resp.json()
        self.assertEqual(data['kind'], 'emergency')
        self.assertTrue(data['answer'].startswith('Call 1669'))

    def test_page_has_language_switch(self):
        resp = self.client.get(reverse('core:assistant'))
        self.assertContains(resp, 'name="language" value="en"')
