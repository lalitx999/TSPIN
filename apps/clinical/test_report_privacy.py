"""
Precision Report: ข้อความที่ส่งให้ AI เขียนรายงานต้องไม่มีชื่อ/HN/เบอร์ของคนไข้ (แผน ธ.ค. 2026 งาน E0)
"""

from unittest.mock import MagicMock, patch

from django.test import TestCase

from accounts.models import User
from clinical.services.report_ai import PrecisionReportAIWriter
from patients.models import Patient, PatientHistory


class ReportPromptPrivacyTests(TestCase):
    def setUp(self):
        self.doctor = User.objects.create_user(username='doc_rp', password='DocPass2026!x', role=User.Role.DOCTOR)
        self.patient = Patient.objects.create(hn='HN-RP-0042', first_name='สมหญิง', last_name='ใจงาม',
                                              phone='0891112222', allergies='เพนิซิลลิน')
        PatientHistory.objects.create(
            patient=self.patient, doctor=self.doctor,
            subjective='คุณสมหญิง ใจงาม ปวดเข่าขวา 2 สัปดาห์ โทร 0891112222',
            objective='FBS 130 mg/dL', assessment='สมดุลกลูโคสบกพร่อง (HN-RP-0042)', plan='ตรวจ HbA1c')
        self.scores = {5: 82, 27: 70}

    def _compose(self, notes='นัดคุณสมหญิงติดตามผล โทร 089-111-2222'):
        with patch('clinical.services.report_ai.httpx.post', return_value=MagicMock(status_code=500)) as post:
            result = PrecisionReportAIWriter.compose_three_editions(self.patient, self.scores, doctor_summary=notes,
                                                                    use_ai=True)
        return post.call_args.kwargs['json'], result

    def test_prompt_sent_to_ai_has_no_name_hn_or_phone(self):
        sent, _ = self._compose()
        blob = f"{sent['patient_summary']}\n{sent['doctor_notes']}"
        for secret in ('สมหญิง', 'ใจงาม', 'HN-RP-0042', '0891112222', '089-111-2222'):
            self.assertNotIn(secret, blob, secret)
        # เนื้อหาทางคลินิกยังอยู่ครบ
        self.assertIn('ปวดเข่าขวา', sent['patient_summary'])
        self.assertIn('FBS 130', sent['patient_summary'])
        self.assertIn('เพนิซิลลิน', sent['patient_summary'])
        self.assertIn('AXIS_5', sent['patient_summary'])
        self.assertIn('ติดตามผล', sent['doctor_notes'])

    def test_report_falls_back_to_grounded_when_ai_unavailable(self):
        _, result = self._compose()
        self.assertTrue(result)

    def test_deidentify_handles_missing_patient_fields(self):
        bare = Patient.objects.create(hn='X1', first_name='ก', last_name='')
        text = PrecisionReportAIWriter.deidentify_for_ai('ปวดหัว X1', bare)
        self.assertNotIn('X1', text)
        self.assertIn('ปวดหัว', text)
