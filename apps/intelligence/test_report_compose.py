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

    def test_hyphen_and_space_variants_of_product_codes(self):
        out = report_safety.strip_products(
            "คุณควรใช้ผลิตภัณฑ์ของคลินิกตามที่แพทย์พิจารณาอย่างต่อเนื่อง, Hepa-1 และน้ำมันขมิ้นทาผิวครับ\nทาน IM-6 กับ Hepa 2")
        for name in ("Hepa", "IM-6"):
            self.assertNotIn(name, out)
        self.assertEqual(out.count(report_safety.PRODUCT_PLACEHOLDER), 2)
        self.assertIn("น้ำมันขมิ้น", out)
        self.assertIn("IL-6", report_safety.strip_products("ค่า IL-6 สูง"))
        dup = report_safety.strip_products("ให้คุณทานผลิตภัณฑ์ตามที่แพทย์พิจารณา KS, Hepa-1 รวมถึงน้ำมันขมิ้น")
        self.assertEqual(dup.count("แพทย์พิจารณา"), 1)

    def test_followup_date_must_come_from_plan(self):
        text = "- นัดติดตามครั้งถัดไปคือวันที่ 10 มิถุนายน ครับ\n- นัดตรวจ TFT วันที่ 5 ม.ค. ตามแพทย์\n- วัดความดันทุกวัน"
        out = report_safety.drop_unsupported_followup_dates(text, "TFT ซ้ำ 5 ม.ค.; ติดตาม 4 สัปดาห์").split("\n")
        self.assertEqual(out[0], "- " + report_safety.FOLLOWUP_PLACEHOLDER)
        self.assertIn("5 ม.ค.", out[1])
        self.assertEqual(out[2], "- วัดความดันทุกวัน")

    def test_product_never_framed_as_replacing_drugs(self):
        out = report_safety.strip_products("การดูแลเน้นการใช้ตำรับของคลินิกแทนการใช้ยาเดิมทั้งหมด ภายใต้การติดตาม CGM")
        self.assertNotIn("แทน", out)
        self.assertIn("ภายใต้การติดตาม CGM", out)

    def test_black_stool_not_linked_to_hypoglycemia(self):
        text = ("- หากคุณมีอุจจาระสีดำเหนียว หรือรู้สึกหน้ามืด ใจสั่น ซึ่งอาจเป็นสัญญาณของภาวะน้ำตาลในเลือดต่ำ (Hypoglycemia) ครับ\n"
                "- หากเหงื่อแตก สับสน อาจเป็นสัญญาณน้ำตาลต่ำ")
        out = report_safety.fix_redflag_mixups(text).split("\n")
        self.assertTrue(out[0].startswith("- "))
        self.assertIn("เลือดออกในทางเดินอาหาร", out[0])
        self.assertNotIn("น้ำตาล", out[0])
        self.assertIn("น้ำตาลในเลือดต่ำ", out[1])
        self.assertNotIn("อุจจาระ", out[1])
        self.assertEqual(out[2], "- หากเหงื่อแตก สับสน อาจเป็นสัญญาณน้ำตาลต่ำ")
        # ไม่มีคำว่า "สี" ก็ต้องจับได้ (บั๊กเดิม: regex จับแค่ "อุจจาระสีดำ")
        plain = report_safety.fix_redflag_mixups(
            "- หากมีอาการอุจจาระดำเหนียว, หน้ามืด, ใจสั่น ซึ่งอาจบ่งชี้ถึงภาวะน้ำตาลในเลือดต่ำ (hypoglycemia)")
        self.assertIn("เลือดออกในทางเดินอาหาร", plain.split("\n")[0])
        worded = report_safety.fix_redflag_mixups(
            "- อุจจาระสีดำเหนียว ร่วมกับหน้ามืด ใจสั่น ซึ่งอาจบ่งชี้ถึงระดับน้ำตาลที่ลดลงอย่างรวดเร็ว")
        self.assertIn("เลือดออกในทางเดินอาหาร", worded.split("\n")[0])
        once = report_safety.fix_redflag_mixups("- ถ่ายดำเหนียว อาจเป็นเลือดออกในทางเดินอาหาร")
        self.assertEqual(once, "- ถ่ายดำเหนียว อาจเป็นเลือดออกในทางเดินอาหาร")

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
    # เทสต์ส่วนใหญ่ใช้คำตอบบทเดียวต่อฉบับ: ลดจำนวนบทที่บังคับเหลือ 1 (เทสต์บทไม่ครบแยกไว้ด้านล่าง)
    ONE_CHAPTER = {"physician": 1, "patient": 1, "multiomics": 1, "multiomics_full": 1}

    def _post(self, summary, replies, fact_check=False, chapters=None):
        from starlette.testclient import TestClient
        from ai_service.config import config as ai_config
        from ai_service.main import app as fastapi_app
        api = TestClient(fastapi_app, headers={'X-Internal-Token': ai_config.INTERNAL_API_TOKEN})
        queue = list(replies)

        async def fake_chat(**kwargs):
            # ขั้นตรวจทาน (fact-check) ตอบ "ไม่พบปัญหา" เว้นแต่เทสต์ส่งคำตอบตรวจทานมาเอง
            if "ผู้ตรวจทานความถูกต้อง" in kwargs['messages'][0]['content']:
                if queue and isinstance(queue[0], dict) and queue[0].get('_fact_check'):
                    return queue.pop(0)['reply']
                return {"success": True, "content": '{"issues": []}'}
            return queue.pop(0)

        mock = AsyncMock(side_effect=fake_chat)
        with patch.object(ai_config, 'SOAP_PROVIDER', 'ollama'), \
                patch.object(type(ai_config), 'is_ollama_available', return_value=True), \
                patch('ai_service.main.gateway.call_ollama_chat', new=mock), \
                patch('ai_service.main.REPORT_FACT_CHECK', fact_check), \
                patch('ai_service.main.REPORT_EDITION_CHAPTERS', chapters or self.ONE_CHAPTER):
            resp = api.post('/api/v1/reports/compose', json={'patient_summary': summary, 'has_omics': False})
        return resp.json(), mock

    def test_one_call_per_edition_with_edition_prompts(self):
        data, mock = self._post(SUMMARY_WITH_PRODUCTS, [
            _reply([{"title": "Safety", "content": "ถ่ายดำ"}]),
            _reply([{"title": "แผน", "content": "ใช้ KS และ Kerra เพื่อลดการอักเสบ"}]),
            _reply([{"title": "Omics", "content": "[NOT_AVAILABLE]"}]),
        ])
        self.assertTrue(data['success'])
        writes = [c for c in mock.await_args_list if "ผู้ตรวจทานความถูกต้อง" not in c.kwargs['messages'][0]['content']]
        self.assertEqual(len(writes), 3)
        self.assertEqual(mock.await_count, 3)  # ขั้นตรวจทานปิดเป็นค่าเริ่มต้น
        prompts = [c.kwargs['messages'][0]['content'] for c in writes]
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
            {"success": False, "error": "timeout", "content": ""},
        ])
        self.assertTrue(data['success'])
        self.assertEqual(data['editions']['multiomics'], [])
        self.assertEqual(data['failed_editions'], {'multiomics': 'timeout'})

    def test_missing_patient_edition_fails(self):
        data, _ = self._post(SUMMARY_NO_PRODUCTS, [
            _reply([{"title": "a", "content": "b"}]),
            {"success": True, "content": "not json"},
            {"success": True, "content": "still not json"},
            _reply([{"title": "c", "content": "d"}]),
        ])
        self.assertFalse(data['success'])

    def test_failed_edition_is_retried_once(self):
        data, mock = self._post(SUMMARY_NO_PRODUCTS, [
            _reply([{"title": "a", "content": "b"}]),
            {"success": False, "error": "token repeat limit reached", "content": ""},
            _reply([{"title": "c", "content": "d"}]),
            _reply([{"title": "e", "content": "f"}]),
        ])
        self.assertTrue(data['success'])
        writes = [c for c in mock.await_args_list if "ผู้ตรวจทานความถูกต้อง" not in c.kwargs['messages'][0]['content']]
        self.assertEqual(len(writes), 4)
        self.assertEqual(data['editions']['patient'][0]['content'], "d")
        self.assertEqual([c.kwargs['temperature'] for c in writes], [0.1, 0.1, 0.3, 0.1])

    def test_fact_check_drops_wrong_sentence_in_patient_and_flags_physician(self):
        wrong = "ค่าน้ำตาลสะสมอยู่ในเกณฑ์ปกติแม้คุณจะหยุดยาเบาหวานไปแล้ว"
        check = {'_fact_check': True, 'reply': {"success": True, "content": json.dumps(
            {"issues": [{"sentence": wrong, "reason": "ตรวจก่อนหยุดยา"}]}, ensure_ascii=False)}}
        data, _ = self._post(SUMMARY_NO_PRODUCTS, [
            _reply([{"title": "แล็บ", "content": "- " + wrong}]),
            check,
            _reply([{"title": "ผลเลือด", "content": wrong + chr(10) + "ควรตรวจซ้ำ"}]),
            check,
            _reply([{"title": "Omics", "content": "x"}]),
        ], fact_check=True)
        self.assertTrue(data['success'])
        self.assertEqual(data['editions']['patient'][0]['content'], "ควรตรวจซ้ำ")
        physician = data['editions']['physician'][0]['content']
        self.assertIn(wrong, physician)
        self.assertIn("ตรวจก่อนหยุดยา", physician)
        self.assertEqual(data['fact_check_fixed'], {'physician': 1, 'patient': 1})

    def test_fact_check_failure_does_not_break_report(self):
        bad = {'_fact_check': True, 'reply': {"success": False, "error": "timeout", "content": ""}}
        data, _ = self._post(SUMMARY_NO_PRODUCTS, [
            _reply([{"title": "a", "content": "b"}]), bad,
            _reply([{"title": "c", "content": "d"}]), bad,
            _reply([{"title": "e", "content": "f"}]),
        ], fact_check=True)
        self.assertTrue(data['success'])
        self.assertEqual(data['editions']['patient'][0]['content'], "d")

    def test_incomplete_physician_edition_is_retried_then_fails(self):
        """เคส Graves 10 ธ.ค.: ฉบับแพทย์ได้บทเดียวจาก 5 (ไม่มีบทความปลอดภัย) ต้องไม่ถูกรับไปใช้"""
        need = {"physician": 5, "patient": 1, "multiomics": 1, "multiomics_full": 1}
        one = _reply([{"title": "แผน", "content": "x"}])
        data, mock = self._post(SUMMARY_NO_PRODUCTS, [one, one, one, one], chapters=need)
        self.assertFalse(data['success'])  # Django ใช้ฉบับไม่ใช้ AI แทน
        self.assertTrue(data['reason'].startswith('incomplete_1_of_5'))
        five = _reply([{"title": f"บท {i}", "content": "x"} for i in range(5)])
        data, _ = self._post(SUMMARY_NO_PRODUCTS, [one, five, one, one], chapters=need)
        self.assertTrue(data['success'])
        self.assertEqual(len(data['editions']['physician']), 5)

    def test_patient_edition_strips_english_axis_names(self):
        data, _ = self._post(SUMMARY_NO_PRODUCTS, [
            _reply([{"title": "a", "content": "b"}]),
            _reply([{"title": "ระบบ", "content": "ระบบกล้ามเนื้อ (Muscle Protein Turnover) และหัวใจ (Hemodynamics & Arterial Elasticity) ต้องดูแล"}]),
            _reply([{"title": "e", "content": "f"}]),
        ])
        self.assertEqual(data['editions']['patient'][0]['content'], "ระบบกล้ามเนื้อ และหัวใจ ต้องดูแล")

    def test_product_causal_claim_and_hyphenated_axis_name_removed(self):
        claim = ("สถานะสุขภาพของคุณดีขึ้นอย่างเห็นได้ชัด การฟื้นตัวนี้เกิดจากการปรับเปลี่ยนอาหาร "
                 "การใช้ผลิตภัณฑ์ของคลินิก และการออกกำลังกายตามแผนที่แพทย์กำหนดไว้")
        axis = "ระบบที่ต้องดูแลคือ ระบบไทรอยด์และฮอร์โมน (Thyroid-Adrenal-Growth) และหัวใจ"
        data, _ = self._post(SUMMARY_WITH_PRODUCTS, [
            _reply([{"title": "a", "content": "b"}]),
            _reply([{"title": "ภาพรวม", "content": claim}, {"title": "ระบบ", "content": axis}]),
            _reply([{"title": "e", "content": "f"}]),
        ])
        overview, systems = data['editions']['patient']
        self.assertEqual(overview['content'], "สถานะสุขภาพของคุณดีขึ้นอย่างเห็นได้ชัด")
        self.assertEqual(systems['content'], "ระบบที่ต้องดูแลคือ ระบบไทรอยด์และฮอร์โมน และหัวใจ")
        # ยาแผนปัจจุบันอธิบายหน้าที่ได้ตามจริง ไม่โดนตัด
        self.assertEqual(report_safety.drop_product_causal_claims("ยา Methimazole ช่วยลดฮอร์โมน"),
                         "ยา Methimazole ช่วยลดฮอร์โมน")

    def test_real_model_wording_from_full_case(self):
        """ถ้อยคำจริงจาก medgemma e4b (10 ธ.ค. 2569) ที่หลุดตัวกรองรุ่นก่อน"""
        stool = ("หากคุณมีอาการอุจจาระเป็นสีดำเหนียว หรือรู้สึกหน้ามืด ใจสั่น และเหงื่อแตกพร้อมกับความสับสน "
                 "ให้ถือว่าเป็นสัญญาณของภาวะน้ำตาลในเลือดต่ำ ซึ่งจำเป็นต้องได้รับการดูแลอย่างเร่งด่วน")
        visit = "คุณจะได้รับการติดตามผลครั้งถัดไปในวันที่ 5 สิงหาคม 2569 ตามกำหนดเวลาเดิม"
        data, _ = self._post(SUMMARY_NO_PRODUCTS, [
            _reply([{"title": "a", "content": "b"}]),
            _reply([{"title": "เตือน", "content": stool}, {"title": "นัด", "content": visit}]),
            _reply([{"title": "e", "content": "f"}]),
        ])
        warn, appt = data['editions']['patient']
        self.assertIn("เลือดออกในทางเดินอาหาร", warn['content'].split(chr(10))[0])
        self.assertNotIn("อุจจาระ", warn['content'].split(chr(10))[1])
        self.assertEqual(appt['content'], report_safety.FOLLOWUP_PLACEHOLDER)

    def test_parser_accepts_bare_list_and_list_content(self):
        from ai_service.main import _parse_report_chapters
        chapters = _parse_report_chapters('```json\n[{"title": "t", "content": ["ข้อ 1", "ข้อ 2"]}]\n```')
        self.assertEqual(chapters, [{"title": "t", "content": "- ข้อ 1\n- ข้อ 2"}])


class NumberGroundingTests(SimpleTestCase):
    SOURCE = "Creatinine 0.46 mg/dL, WBC 16.2, CGM mean 111, BP 139/71, HbA1c 5.8%"

    def test_patient_line_with_invented_number_is_dropped(self):
        lines = ["ค่าครีเอตินิน 0.46 ต่ำเล็กน้อย", "เม็ดเลือดขาวตอนนี้ 9.2 กลับมาปกติแล้ว",
                 "HbA1c 7.9% สูง", "ตรวจซ้ำใน 2 สัปดาห์"]
        out, n = report_safety.ground_numbers(chr(10).join(lines), self.SOURCE, drop=True)
        self.assertEqual(n, 2)
        self.assertEqual(out.split(chr(10)), [lines[0], lines[3]])

    def test_large_invented_values_flagged(self):
        text = "- CGM เฉลี่ย 111 mg/dL\n- LDL 145 mg/dL สูง\n- ใช้เกณฑ์ TIR 70–180"
        out, n = report_safety.ground_numbers(text, self.SOURCE, drop=False)
        self.assertEqual(n, 1)
        self.assertIn(report_safety.UNGROUNDED_MARK.strip(), out.split("\n")[1])
        self.assertNotIn("แพทย์ตรวจสอบ", out.split("\n")[0])
        dropped, _ = report_safety.ground_numbers(text, self.SOURCE, drop=True)
        self.assertNotIn("LDL 145", dropped)

    def test_marker_names_and_axis_codes_ignored(self):
        _, n = report_safety.ground_numbers("- ตรวจ IL-17 และ AXIS_28 คะแนน", self.SOURCE, drop=False)
        self.assertEqual(n, 0)
