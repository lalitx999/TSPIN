"""
คลังความรู้ CDSS ใน repo (แผน ธ.ค. 2026 งาน E2): ค้นข้อความไทยได้จริง และตัวตรวจชื่อแกนใช้ร่วมกัน
"""

import json
import os

from django.test import SimpleTestCase

from ai_service import cdss
from ai_service.cdss import retrieval_eval
from ai_service.cdss.retriever import (
    expand_query,
    retrieve_relevant_chunks,
    retrieve_relevant_chunks_keyword,
    tokenize,
)


def _brain():
    with open(cdss.BRAIN_CACHE_FILE, encoding='utf-8') as f:
        return json.load(f)


class CdssPackageTests(SimpleTestCase):
    def test_knowledge_lives_in_repo(self):
        self.assertIn(os.path.join('ai_service', 'cdss', 'knowledge'), cdss.DATA_FOLDER)
        self.assertEqual(len([f for f in os.listdir(cdss.DATA_FOLDER) if f.endswith('.csv')]), 4)
        brain = _brain()
        self.assertEqual(len(brain['chunks']), 41)
        domains, axes, _ = cdss.responder.parse_canonical_map(brain['domain_axis_product_map'])
        self.assertEqual((len(domains), len(axes)), (12, 39))


class ThaiRetrievalTests(SimpleTestCase):
    def test_thai_text_becomes_character_ngrams(self):
        self.assertEqual(tokenize('น้ำตาล'), ['น้ำ', '้ำต', 'ำตา', 'ตาล'])
        self.assertIn('glucose', tokenize('Axis 5: Glucose'))

    def test_thai_terms_get_english_synonyms(self):
        self.assertIn('antiviral', expand_query('แกนภูมิคุ้มกันต้านไวรัส'))

    def test_eval_set_hit_rate(self):
        chunks = _brain()['chunks']
        top3 = retrieval_eval.evaluate(retrieve_relevant_chunks, chunks, top_k=3)
        top5 = retrieval_eval.evaluate(retrieve_relevant_chunks, chunks, top_k=5)
        old3 = retrieval_eval.evaluate(retrieve_relevant_chunks_keyword, chunks, top_k=3)
        self.assertEqual(top3['total'], 30)
        self.assertGreaterEqual(top3['hit_rate'], 0.85, top3['misses'])
        self.assertGreaterEqual(top5['hit_rate'], 0.95, top5['misses'])
        self.assertGreater(top3['hit_rate'], old3['hit_rate'])

    def test_case_query_selects_relevant_axes(self):
        out = cdss.select_matching_map_entries('ผู้ป่วย น้ำตาล FBS 210 ความดัน 150/95', _brain()['domain_axis_product_map'], 3)
        self.assertIn('Axis 5:', out)
        self.assertIn('Axis 23:', out)


class GroundingTests(SimpleTestCase):
    def test_second_axis_on_same_line_is_checked(self):
        text = 'สรุป: Axis 5: Glucose–Insulin Regulation และ Axis 77: ปลอม'
        checked = cdss.validate_domain_axis_grounding(text, _brain()['domain_axis_product_map'])
        self.assertIn("พบ 'Axis 77: ปลอม'", checked)

    def test_correct_axes_pass_unchanged(self):
        text = 'Axis 5: Glucose–Insulin Regulation และ Axis 23: Hemodynamics & Arterial Elasticity'
        self.assertEqual(cdss.validate_domain_axis_grounding(text, _brain()['domain_axis_product_map']), text)

    def test_glossary_is_shared_with_guardrail(self):
        from ai_service.guardrail import ClinicalGuardrail
        self.assertIs(ClinicalGuardrail.GLOSSARY_REPLACEMENTS, cdss.responder.GLOSSARY_REPLACEMENTS)
        self.assertNotIn('มหาสมบัติ', ClinicalGuardrail.sanitize_glossary_typos('ค่ามหาสมบัติสูง'))


class SingleAxisSourceTests(SimpleTestCase):
    """E2c: ชื่อ 12 โดเมน / 39 แกน ใช้ทะเบียนที่แพทย์ยืนยัน (axis_registry) แหล่งเดียว CSV ให้แค่หมวดผลิตภัณฑ์/สถานะ"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.brain = cdss.build_knowledge_brain(cdss.load_knowledge_files(cdss.DATA_FOLDER))

    def test_map_uses_registry_names_and_keeps_csv_products(self):
        from ai_service import axis_registry as registry
        domains, axes, entries = cdss.responder.parse_canonical_map(self.brain['domain_axis_product_map'])
        self.assertEqual(domains, registry.OFFICIAL_12_DOMAINS)
        self.assertEqual(axes, registry.OFFICIAL_39_AXES)
        self.assertEqual(len(entries), 39)
        self.assertIn('ตรงขอบเขต', self.brain['domain_axis_product_map'])  # สถานะจาก CSV ยังอยู่
        self.assertIn('Detoxification Capacity', self.brain['domain_axis_product_map_csv'])  # ผัง CSV เดิมเก็บไว้อ้างอิง
        self.assertIn(registry.REGISTRY_VERSION, self.brain['domain_axis_product_map'].splitlines()[0])

    def test_csv_axis_name_is_accepted_as_alias(self):
        m = self.brain['domain_axis_product_map']
        for text in ('Axis 15: Detoxification Capacity', 'Axis 35: Visceral Organ Functional Reserve',
                     'Axis 31: Female Hormone Network', 'DOMAIN 11: Organ Resilience'):
            self.assertEqual(cdss.validate_domain_axis_grounding(text, m), text)

    def test_wrong_name_is_flagged_with_registry_name(self):
        checked = cdss.validate_domain_axis_grounding('Axis 15: Liver Booster', self.brain['domain_axis_product_map'])
        self.assertIn("('Axis 15: Detoxification & Cellular Defense')", checked)

    def test_case_axis_selection_returns_registry_names(self):
        out = cdss.select_matching_map_entries('ไต ตับ อวัยวะ creatinine สูง', self.brain['domain_axis_product_map'], 2)
        self.assertIn('Axis 35: Organ Resilience & Functional Reserve', out)
