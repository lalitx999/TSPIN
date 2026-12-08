# -*- coding: utf-8 -*-
"""Precision Report: เขียนทีละฉบับ + ตัวกรองชื่อผลิตภัณฑ์ในฉบับคนไข้"""
import json
from unittest.mock import AsyncMock, patch

from django.test import SimpleTestCase

from ai_service import report_safety

SUMMARY_WITH_PRODUCTS = ("ผู้ป่วย: อายุ 67 ปี, เพศ ชาย\n"
                         "SOAP Plan: ตำรับสมุนไพรคลินิก (KS, Kerra, Minoza) และครีมทาผิว; ติดตาม 2 เดือน\n")
SUMMARY_NO_PRODUCTS = ("ผู้ป่วย: อายุ 32 ปี, เพศ หญิง\n"
                       "SOAP Plan: methimazole 10 mg bid; งดอาหารทะเล/อาหารเสริมไอโอดีนสูง; TFT ซ้ำ 4 สัปดาห์\n"
                       "โมดูลพฤกษเคมีที่จับคู่ได้: PC-01 (Curcuma Capsules)\n")


def _reply(chapters):
    return {"success": True, "content": json.dumps({"chapters": chapters}, ensure_ascii=False),
            "provider": "ollama", "model": "medgemma2:e4b", "usage": {}}


class ProductFilterTests(SimpleTestCase):
    def test_product_list_collapses_and_claim_is_cut(self):
        out = report_safety.strip_products(
            "โดยใช้ตำรับสมุนไพรที่คลินิกแนะนำ (เช่น KS, Kerra และ Minoza) ร่วมกับข้าวกล้อง เพื่อลดอาการอักเสบในผิวหนังครับ")
        for name in ("KS", "Kerra", "Minoza", "ลดอาการอักเสบ"):
            self.assertNotIn(name, out)
        self.assertIn("ข้าวกล้อง", out)

    def test_named_product_replaced_with_neutral_text(self):
        out = report_safety.strip_products("รับประทาน KERRA วันละ 2 ครั้ง ซึ่งช่วยลดการอักเสบ")
        self.assertIn(report_safety.PRODUCT_PLACEHOLDER, out)
        self.assertNotIn("KERRA", out)
        self.assertNotIn("ลดการอักเสบ", out)

    def test_drugs_and_medical_terms_untouched(self):
        text = "แพทย์สั่งยา Methimazole เพื่อช่วยลดฮอร์โมน ค่า IL-6 และ TSH ต่ำ"
        self.assertEqual(report_safety.strip_products(text), text)

    def test_plan_without_products(self):
        self.assertFalse(report_safety.plan_mentions_products("methimazole; งดอาหารเสริมไอโอดีนสูง"))
        self.assertTrue(report_safety.plan_mentions_products("ตำรับสมุนไพรคลินิก (KS)"))

    def test_drop_invented_product_sentence(self):
        text = ("ตรวจเลือดซ้ำใน 4 สัปดาห์ และแพทย์พิจารณาว่าการใช้"
                f"{report_safety.PRODUCT_PLACEHOLDER}เป็นส่วนหนึ่งของการรักษา")
        out = report_safety.drop_product_mentions(text)
        self.assertEqual(out, "ตรวจเลือดซ้ำใน 4 สัปดาห์")

    def test_patient_prose_sanitizer_strips_products(self):
        from clinical.invariants import ClinicalInvariantValidator
        out = ClinicalInvariantValidator.sanitize_patient_prose("แนะนำ Minoza และ Kerra ต่อเนื่อง")
        self.assertNotIn("Minoza", out)
        self.assertNotIn("Kerra", out)


class ComposeEndpointTests(SimpleTestCase):
    def _post(self, summary, replies):
        from starlette.testclient import TestClient
        from ai_service.config import config as ai_config
        from ai_service.main import app as fastapi_app
        api = TestClient(fastapi_app, headers={'X-Internal-Token': ai_config.INTERNAL_API_TOKEN})
        mock = AsyncMock(side_effect=replies)
        with patch.object(ai_config, 'SOAP_PROVIDER', 'ollama'), \
                patch.object(type(ai_config), 'is_ollama_available', return_value=True), \
                patch('ai_service.main.gateway.call_ollama_chat', new=mock):
            resp = api.post('/api/v1/reports/compose', json={'patient_summary': summary, 'has_omics': False})
        return resp.json(), mock

    def test_one_call_per_edition_with_edition_prompts(self):
        data, mock = self._post(SUMMARY_WITH_PRODUCTS, [
            _reply([{"title": "Safety", "content": "ถ่ายดำ"}]),
            _reply([{"title": "แผน", "content": "ใช้ KS และ Kerra เพื่อลดการอักเสบ"}]),
            _reply([{"title": "Omics", "content": "[NOT_AVAILABLE]"}]),
        ])
        self.assertTrue(data['success'])
        self.assertEqual(mock.await_count, 3)
        prompts = [c.kwargs['messages'][0]['content'] for c in mock.await_args_list]
        self.assertIn("ฉบับแพทย์", prompts[0])
        self.assertIn("ฉบับคนไข้", prompts[1])
        self.assertIn("Multi-Omics", prompts[2])
        patient = data['editions']['patient'][0]['content']
        self.assertNotIn("Kerra", patient)
        self.assertNotIn("ลดการอักเสบ", patient)
        self.assertIn(report_safety.PRODUCT_PLACEHOLDER, patient)

    def test_invented_products_removed_when_plan_has_none(self):
        data, _ = self._post(SUMMARY_NO_PRODUCTS, [
            _reply([{"title": "Safety", "content": "agranulocytosis"}]),
            _reply([{"title": "แผน", "content": "ตรวจเลือดใน 4 สัปดาห์ และแพทย์ให้ใช้ Kerra ร่วมด้วย"}]),
            _reply([{"title": "Omics", "content": "x"}]),
        ])
        self.assertTrue(data['success'])
        patient = data['editions']['patient'][0]['content']
        self.assertEqual(patient, "ตรวจเลือดใน 4 สัปดาห์")

    def test_omics_failure_still_returns_other_editions(self):
        data, _ = self._post(SUMMARY_NO_PRODUCTS, [
            _reply([{"title": "a", "content": "b"}]),
            _reply([{"title": "c", "content": "d"}]),
            {"success": False, "error": "timeout", "content": ""},
        ])
        self.assertTrue(data['success'])
        self.assertEqual(data['editions']['multiomics'], [])
        self.assertEqual(data['failed_editions'], {'multiomics': 'timeout'})

    def test_missing_patient_edition_fails(self):
        data, _ = self._post(SUMMARY_NO_PRODUCTS, [
            _reply([{"title": "a", "content": "b"}]),
            {"success": True, "content": "not json"},
            _reply([{"title": "c", "content": "d"}]),
        ])
        self.assertFalse(data['success'])

    def test_parser_accepts_bare_list_and_list_content(self):
        from ai_service.main import _parse_report_chapters
        chapters = _parse_report_chapters('```json\n[{"title": "t", "content": ["ข้อ 1", "ข้อ 2"]}]\n```')
        self.assertEqual(chapters, [{"title": "t", "content": "- ข้อ 1\n- ข้อ 2"}])
