"""
โมเดลในเครื่อง (MedGemma / qwen): ตาข่ายนิรภัยเคสฉุกเฉินใน SOAP และการลองใหม่เมื่อโมเดลตอบว่าง/JSON เสีย
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

from django.test import SimpleTestCase

from ai_service import main as ai_main
from ai_service.config import BotanyConfig
from ai_service.gateway import ExternalAIGateway, extract_json_text

CHEST_PAIN = "ผู้ป่วย: เจ็บแน่นหน้าอกร้าวไปแขนซ้าย เหงื่อออก เป็นมา 30 นาที\nผู้ป่วย: มีความดันสูง สูบบุหรี่"
SOAP_NO_URGENT = {"subjective": "เจ็บแน่นหน้าอก", "objective": "ไม่มีข้อมูล",
                  "assessment": "พบลักษณะระบบไหลเวียนบกพร่อง", "plan": "ตรวจเพิ่ม"}


class UrgentSafetyNetTests(SimpleTestCase):
    def test_patient_lines_with_chest_pain_are_flagged(self):
        self.assertIsNotNone(ai_main._patient_red_flag(CHEST_PAIN))

    def test_assistant_question_alone_is_not_flagged(self):
        text = "ผู้ช่วย AI: มีเจ็บแน่นหน้าอกหรือหายใจลำบากไหมคะ\nผู้ป่วย: ไม่มีค่ะ แค่ไอแห้ง 3 วัน"
        self.assertIsNone(ai_main._patient_red_flag(text))

    def test_notice_is_added_once(self):
        hit = ai_main._patient_red_flag(CHEST_PAIN)
        once = ai_main._with_urgent_notice("ข้อสังเกต", hit)
        self.assertTrue(once.startswith(ai_main.URGENT_PREFIX))
        self.assertEqual(ai_main._with_urgent_notice(once, hit), once)

    def test_soap_endpoint_adds_urgent_notice_when_model_misses_it(self):
        from starlette.testclient import TestClient
        reply = {"success": True, "provider": "ollama", "model": "medgemma2:e4b", "usage": {},
                 "content": json.dumps(SOAP_NO_URGENT, ensure_ascii=False)}
        api = TestClient(ai_main.app, headers={"X-Internal-Token": ai_main.config.INTERNAL_API_TOKEN})
        with patch("ai_service.soap.gateway.call_chat", new=AsyncMock(return_value=reply)):
            data = api.post("/api/ai/soap", json={"complaint": CHEST_PAIN}).json()
        self.assertTrue(data["soap"]["assessment"].startswith(ai_main.URGENT_PREFIX))
        self.assertTrue(data["red_flag"])

    def test_soap_prompt_has_urgent_rule(self):
        from ai_service.soap import SOAPStructurer
        self.assertIn("ควรประเมินด่วน", SOAPStructurer.SYSTEM_PROMPT)


def _ollama_response(content, done_reason="stop"):
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"message": {"content": content}, "done_reason": done_reason,
                              "prompt_eval_count": 10, "eval_count": 20}
    return resp


class OllamaRetryTests(SimpleTestCase):
    def setUp(self):
        for name, value in (("OLLAMA_CHAT_URL", "http://127.0.0.1:11434/api/chat"), ("OLLAMA_MODEL", "medgemma2:e4b"),
                            ("OLLAMA_THINK", ""), ("OLLAMA_THINK_EXTRA_TOKENS", "")):
            p = patch.object(BotanyConfig, name, value)
            p.start()
            self.addCleanup(p.stop)

    def _run(self, responses, json_mode=True):
        client = MagicMock()
        client.post = AsyncMock(side_effect=responses)
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)
        with patch("ai_service.gateway.httpx.AsyncClient", return_value=client):
            res = asyncio.run(ExternalAIGateway().call_ollama_chat([{"role": "user", "content": "x"}],
                                                                   max_tokens=1000, json_mode=json_mode))
        return res, client.post.call_args_list

    def test_thinking_model_gets_extra_token_budget(self):
        res, calls = self._run([_ollama_response('{"a": 1}')])
        self.assertTrue(res["success"])
        self.assertEqual(calls[0].kwargs["json"]["options"]["num_predict"], 1000 + 2048)

    def test_empty_json_mode_output_is_retried_without_format(self):
        res, calls = self._run([_ollama_response("", "length"), _ollama_response('```json\n{"a": 1}\n```')])
        self.assertTrue(res["success"])
        self.assertEqual(res["content"], '{"a": 1}')
        self.assertEqual(res["attempts"], 2)
        self.assertIn("format", calls[0].kwargs["json"])
        self.assertNotIn("format", calls[1].kwargs["json"])
        self.assertEqual(calls[1].kwargs["json"]["options"]["num_predict"], 2 * (1000 + 2048))
        self.assertEqual(res["usage"]["completion_tokens"], 40)

    def test_twice_unusable_reports_failure_not_empty_success(self):
        res, _ = self._run([_ollama_response(""), _ollama_response("ไม่ใช่ JSON")])
        self.assertFalse(res["success"])
        self.assertEqual(res["error"], "EMPTY_OR_INVALID_OUTPUT")

    def test_think_setting_is_sent_when_configured(self):
        with patch.object(BotanyConfig, "OLLAMA_THINK", "false"):
            res, calls = self._run([_ollama_response("ok")], json_mode=False)
        self.assertIs(calls[0].kwargs["json"]["think"], False)
        self.assertEqual(calls[0].kwargs["json"]["options"]["num_predict"], 1000)

    def test_extract_json_text(self):
        self.assertEqual(extract_json_text('คำตอบ: {"x": [1]} จบ'), '{"x": [1]}')
        self.assertEqual(extract_json_text("ไม่มี"), "")
