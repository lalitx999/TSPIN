"""แชทต้องเลือกแกนจากทะเบียนและกฎ ไม่ให้คะแนน และแยกสถานะหลักฐานให้ชัด"""

import json
from unittest.mock import AsyncMock, patch

from django.test import SimpleTestCase, TestCase

from ai_service import axis_evidence as ev
from ai_service import axis_registry as registry
from ai_service import kanda
from clinical import tspi_engine


def by_code(result):
    return {item.code: item for item in result.findings}


class RegistryTests(SimpleTestCase):
    def test_registry_has_all_axes_and_engine_uses_it(self):
        self.assertEqual(sorted(registry.OFFICIAL_39_AXES), list(range(1, 40)))
        self.assertIs(tspi_engine.OFFICIAL_39_AXES, registry.OFFICIAL_39_AXES)
        self.assertEqual(registry.canonical_name(5), 'Glucose–Insulin Regulation')
        self.assertEqual(registry.canonical_name(17), 'Microbiome Ecology')

    def test_every_marker_points_to_a_registered_axis(self):
        for relations in registry.MARKER_AXIS_RELATIONS.values():
            for relation in relations:
                self.assertIn(relation['axis'], registry.OFFICIAL_39_AXES)


class FeedbackCaseTests(SimpleTestCase):
    def test_metabolic_labs_map_to_a5_and_a6(self):
        found = by_code(ev.assess('FBS 156, HbA1c 7.6%, TG 245 และ HDL 34'))
        self.assertEqual(found['A5'].status, ev.ASSESSABLE)
        self.assertEqual(found['A6'].status, ev.ASSESSABLE)
        self.assertIn('FBS 156 mg/dL (สูงกว่าเกณฑ์ 125)', found['A5'].evidence)
        self.assertTrue(any('TG/HDL 7.2' in item for item in found['A6'].evidence))
        self.assertIn('Fasting insulin', found['A5'].missing)
        self.assertNotIn('A1', found)

    def test_gi_symptoms_after_antibiotics_need_assessment_of_a16_a17(self):
        found = by_code(ev.assess('ท้องอืด ถ่ายผิดปกติหลังกินยาปฏิชีวนะ'))
        self.assertEqual(found['A16'].status, ev.NOT_ASSESSABLE)
        self.assertEqual(found['A17'].status, ev.NOT_ASSESSABLE)
        self.assertTrue(found['A17'].missing)

    def test_fatigue_alone_makes_no_assessable_axis(self):
        result = ev.assess('อ่อนเพลียมาก')
        self.assertEqual({item.status for item in result.findings}, {ev.NOT_ASSESSABLE})
        self.assertFalse(result.wants_care)
        self.assertNotIn('A5', by_code(result))

    def test_render_has_no_score_or_ranking(self):
        text = ev.assess('FBS 156 TG 245 HDL 34').render()
        self.assertTrue(text.startswith(kanda.AXIS_MARKER))
        self.assertLess(text.index('A5 '), text.index('A6 '))
        self.assertNotIn('คะแนน:', text)
        self.assertNotIn('อันดับ', text)


class ParsingTests(SimpleTestCase):
    def test_mmol_is_shown_but_not_compared_to_mg_threshold(self):
        finding = by_code(ev.assess('FBS 8.6 mmol/L'))['A5']
        self.assertEqual(finding.status, ev.SUSPECTED)
        self.assertIn('ต้องให้แพทย์แปลผล', finding.evidence[0])

    def test_impossible_value_and_ratio_text_are_ignored(self):
        self.assertFalse(ev.assess('HbA1c 76'))
        self.assertNotIn('hdl', ev._extract_labs(['TG/HDL 2.5']))

    def test_negated_symptom_is_ignored(self):
        self.assertFalse(ev.assess('ไม่มีอาการท้องอืด'))

    def test_earlier_labs_are_used_when_asking_about_axes(self):
        found = by_code(ev.assess('แล้ว A5 A6 เป็นอย่างไร', ['FBS 156 TG 245 HDL 34']))
        self.assertIn('A5', found)
        self.assertIn('A6', found)

    def test_unrelated_message_does_not_repeat_table(self):
        self.assertFalse(ev.assess('ขอบคุณค่ะ', ['FBS 156']))


class ChatTests(TestCase):
    def setUp(self):
        from starlette.testclient import TestClient
        from ai_service.config import config as ai_config
        from ai_service.main import app
        self.client_ai = TestClient(app)
        self.client_ai.__enter__()
        self.addCleanup(self.client_ai.__exit__, None, None, None)
        self.headers = {'X-Internal-Token': ai_config.INTERNAL_API_TOKEN}

    def _chat(self, answer, messages, url='/api/ai/assistant/chat'):
        llm = AsyncMock(return_value={'success': True, 'content': answer, 'provider': 'groq', 'model': 'm', 'usage': {}})
        with patch('ai_service.main.gateway.call_chat', new=llm), \
                patch('ai_service.main.retrieve_tspi_knowledge', return_value=[]):
            data = self.client_ai.post(url, headers=self.headers, json={'messages': messages}).json()
        return data, llm

    def test_rule_block_replaces_llm_axis_guess(self):
        data, llm = self._chat('ค่าน้ำตาลสูง\nแกน A1 ผิดปกติ', [{'role': 'user', 'content': 'FBS 156 HbA1c 7.6'}])
        self.assertIn('<หลักฐานแกน>', llm.call_args.kwargs['messages'][-1]['content'])
        self.assertNotIn('แกน A1', data['answer'])
        self.assertIn('A5 Glucose–Insulin Regulation: มีข้อมูลให้ประเมิน', data['answer'])
        self.assertTrue(data['care_options'])
        self.assertLess(data['answer'].index(kanda.AXIS_MARKER), data['answer'].index(kanda.CARE_MARKER))

    def test_axis_codes_are_not_sent_to_llm(self):
        _, llm = self._chat('ตอบ', [{'role': 'user', 'content': 'FBS 156'}])
        block = llm.call_args.kwargs['messages'][-1]['content'].split('</หลักฐานแกน>')[0]
        self.assertIn('FBS 156', block)
        self.assertNotIn('A5', block)

    def test_unmeasured_insulin_resistance_is_removed(self):
        answer = 'อาจเกี่ยวข้องกับไขมันผิดปกติ และภาวะดื้ออินซูลิน (Insulin Resistance) ซึ่งเพิ่มความเสี่ยง'
        data, _ = self._chat(answer, [{'role': 'user', 'content': 'FBS 156 TG 245 HDL 34'}])
        self.assertNotIn('ดื้ออินซูลิน', data['answer'])
        self.assertIn('อาจเกี่ยวข้องกับไขมันผิดปกติ ซึ่งเพิ่มความเสี่ยง', data['answer'])
        kept, _ = self._chat(answer, [{'role': 'user', 'content': 'FBS 156 HOMA-IR 3.5'}])
        self.assertIn('ดื้ออินซูลิน', kept['answer'])

    def test_citation_without_source_is_removed(self):
        data, _ = self._chat('ค่าสูงกว่าเกณฑ์ค่ะ [4]', [{'role': 'user', 'content': 'FBS 156'}])
        self.assertNotIn('[4]', data['answer'])

    def test_fatigue_only_asks_more_without_mechanism_or_care_offer(self):
        data, llm = self._chat('อาจเกี่ยวข้องกับ Mitochondrial Network\nเริ่มเป็นตั้งแต่เมื่อไรคะ',
                               [{'role': 'user', 'content': 'อ่อนเพลียมาก'}])
        self.assertIn('ห้ามระบุโรคหรือกลไก', llm.call_args.kwargs['messages'][-1]['content'])
        self.assertTrue(data['answer'].startswith('เริ่มเป็นตั้งแต่เมื่อไรคะ'))
        self.assertFalse(data['care_options'])
        self.assertNotIn(kanda.CARE_MARKER, data['answer'])

    def test_keyword_axis_docs_are_not_sent_when_rules_found_evidence(self):
        docs = [{'title': 'แกนที่ 8: Mitochondrial Network', 'text': 'x'}, {'title': 'ข้อมูลคลินิก: นัดหมาย', 'text': 'y'}]
        llm = AsyncMock(return_value={'success': True, 'content': 'ตอบ', 'provider': 'groq', 'model': 'm', 'usage': {}})
        with patch('ai_service.main.gateway.call_chat', new=llm), \
                patch('ai_service.main.retrieve_tspi_knowledge', return_value=docs):
            self.client_ai.post('/api/ai/assistant/chat', headers=self.headers,
                                json={'messages': [{'role': 'user', 'content': 'อ่อนเพลีย'}]})
        prompt = llm.call_args.kwargs['messages'][-1]['content']
        self.assertNotIn('แกนที่ 8', prompt)
        self.assertIn('ข้อมูลคลินิก: นัดหมาย', prompt)

    def test_old_axis_block_is_not_resent_to_llm(self):
        old = f"ตอบ\n\n{ev.assess('FBS 156').render()}"
        _, llm = self._chat('ได้ค่ะ', [{'role': 'user', 'content': 'FBS 156'}, {'role': 'assistant', 'content': old},
                                        {'role': 'user', 'content': 'ขอบคุณ'}])
        self.assertNotIn(kanda.AXIS_MARKER, json.dumps(llm.call_args.kwargs['messages'], ensure_ascii=False))

    def test_line_gets_same_rule_block(self):
        data, _ = self._chat('ค่าไขมันผิดปกติ', [{'role': 'user', 'content': 'TG 245 HDL 34'}], url='/api/ai/line/chat')
        self.assertIn('A6 Lipid–Lipotoxicity: มีข้อมูลให้ประเมิน', data['answer'])
