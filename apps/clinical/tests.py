"""
Unit & Security Tests for TSPI 39 Biological Axes Framework & Visualizer (EP 4).
Validates Ontologies, Deterministic Domain Scoring, RBAC 403, and AuditLog Trail (Pillars 2, 8).
"""

from unittest.mock import patch
from django.test import TestCase, Client
from django.urls import reverse
from accounts.models import User, AuditLog
from patients.models import Patient
from clinical.models import BiologicalRecord, AnalysisRecord, Box
from clinical.engine import TspiClinicalEngine
from clinical.reports import PrecisionReportGenerator


class ClinicalAxesEngineTests(TestCase):
    def setUp(self):
        # Create Doctor user
        self.doctor = User.objects.create_user(
            username='dr_axes',
            email='dr_axes@tspi.com',
            password='Password12345!',
            role='doctor',
            first_name='หมอวิชาญ',
            last_name='ชำนาญการ'
        )

        # Create Patient user (non-clinical)
        self.patient_user = User.objects.create_user(
            username='pt_axes',
            email='pt_axes@tspi.com',
            password='Password12345!',
            role='patient',
            first_name='คนไข้ทดสอบ',
            last_name='ระบบ'
        )

        # Create Patient Record
        self.patient = Patient.objects.create(
            hn='HN-AXES-001',
            first_name='วีระ',
            last_name='กล้าหาญ',
            gender='M',
            phone='0899999999'
        )

        self.client = Client()

    def test_engine_loads_all_39_axes_and_12_domains(self):
        """ทดสอบ Engine โหลดข้อมูลครบ 39 แกน 12 โดเมน และนิยามแกน 11, 12 ถูกต้องตามหลังบ้าน"""
        all_axes = TspiClinicalEngine.get_all_axes()
        self.assertEqual(len(all_axes), 39)

        domains = TspiClinicalEngine.get_domains_with_axes()
        self.assertEqual(len(domains), 12)

        # ตรวจสอบ Single Source of Truth: Axis 11 และ Axis 12
        axis_11 = TspiClinicalEngine.get_axis_by_id(11)
        self.assertIsNotNone(axis_11)
        self.assertIn("DNA Repair", axis_11['name'])

        axis_12 = TspiClinicalEngine.get_axis_by_id(12)
        self.assertIsNotNone(axis_12)
        self.assertIn("Epigenetic", axis_12['name'])

    def test_biological_record_model_methods(self):
        """ทดสอบ Model BiologicalRecord: to_radar_list() และ get_dysfunctional_axes()"""
        record = BiologicalRecord.objects.create(
            patient=self.patient,
            doctor=self.doctor,
            is_baseline=True,
            axis_1=85,  # High Inflammation
            axis_5=75,  # High Insulin resistance
            axis_8=30,  # Optimal mitochondria
        )

        radar_list = record.to_radar_list()
        self.assertEqual(len(radar_list), 39)
        self.assertEqual(radar_list[0], 85)  # Axis 1
        self.assertEqual(radar_list[4], 75)  # Axis 5
        self.assertEqual(radar_list[7], 30)  # Axis 8

        # ตรวจสอบการคัดกรองแกนวิกฤต (>= 60)
        dysfunctional = record.get_dysfunctional_axes(threshold=60)
        self.assertTrue(any(d['axis_id'] == 1 for d in dysfunctional))
        self.assertTrue(any(d['axis_id'] == 5 for d in dysfunctional))
        self.assertFalse(any(d['axis_id'] == 8 for d in dysfunctional))

    def test_domain_score_averaging(self):
        """ทดสอบการคำนวณคะแนนเฉลี่ยระดับ 12 โดเมน"""
        sample_scores = {i: 50 for i in range(1, 40)}
        sample_scores[1] = 80
        sample_scores[2] = 80
        sample_scores[3] = 80
        sample_scores[4] = 80  # Domain 1 (Axes 1-4) เฉลี่ย = 80

        dom_scores = TspiClinicalEngine.calculate_domain_scores(sample_scores)
        self.assertEqual(len(dom_scores), 12)
        self.assertEqual(dom_scores[0]['domain_id'], 1)
        self.assertEqual(dom_scores[0]['average_score'], 80.0)

    def test_rbac_blocking_for_patient_role(self):
        """Pillar 2: คนไข้ทั่วไปต้องถูกบล็อกด้วย 403 Forbidden ไม่ให้เข้าดูเครื่องมือวิเคราะห์แพทย์"""
        self.client.force_login(self.patient_user)

        resp = self.client.get(reverse('clinical:axes_explorer'))
        self.assertEqual(resp.status_code, 403)

        resp = self.client.get(reverse('clinical:axis_graph'))
        self.assertEqual(resp.status_code, 403)

        resp = self.client.get(reverse('clinical:axis_timeline'))
        self.assertEqual(resp.status_code, 403)

        resp = self.client.get(reverse('clinical:therapeutic_matrix'))
        self.assertEqual(resp.status_code, 403)

    def test_doctor_access_and_auditlog(self):
        """Pillar 8: แพทย์เข้าดูและระบบบันทึก AuditLog อัตโนมัติ"""
        self.client.force_login(self.doctor)

        # เข้าหน้า Explorer
        resp = self.client.get(reverse('clinical:axes_explorer'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Systemic Inflammatory Load")
        self.assertContains(resp, "DNA Repair")

        # สร้าง BiologicalRecord ให้ self.patient
        BiologicalRecord.objects.create(
            patient=self.patient,
            doctor=self.doctor,
            is_baseline=True,
            axis_1=75,
            axis_2=45,
            axis_3=60
        )

        # เข้าหน้า Graph / Topology (แบบระบุคนไข้)
        resp = self.client.get(reverse('clinical:axis_graph') + f'?patient_id={self.patient.pk}')
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context['has_assessment'])
        self.assertContains(resp, "TSPI Mechanistic Topology")

        # ตรวจสอบ AuditLog บันทึกการเข้าดู Graph
        audit = AuditLog.objects.filter(
            action="AXIS_GRAPH_VIEW",
            user=self.doctor
        ).first()
        self.assertIsNotNone(audit)

        # เข้าหน้า Graph / Topology (แบบไม่ระบุคนไข้ - หน้าจอเลือกคนไข้)
        resp_no_patient = self.client.get(reverse('clinical:axis_graph'))
        self.assertEqual(resp_no_patient.status_code, 200)
        self.assertIsNone(resp_no_patient.context['patient'])
        self.assertContains(resp_no_patient, "เลือกคนไข้เพื่อแสดงแผนผังเรดาร์ชีวภาพ")

        # คนไข้ใหม่ที่ยังไม่มีการประเมิน (Actionable Empty State)
        new_patient = Patient.objects.create(
            first_name="ไม่มี",
            last_name="ประเมิน",
            hn="HN-EMPTY-001",
            gender="M",
            phone="0810000000",
        )
        resp_empty = self.client.get(reverse('clinical:axis_graph') + f'?patient_id={new_patient.pk}')
        self.assertEqual(resp_empty.status_code, 200)
        self.assertFalse(resp_empty.context['has_assessment'])
        self.assertContains(resp_empty, "ยังไม่มีการประเมิน 39 แกนชีวภาพ")

        # คนไข้ที่มี BiologicalRecord ว่างเปล่า (ทุกแกนเป็น None) - ตรวจสอบว่า axes_explorer ไม่แครช
        empty_record_patient = Patient.objects.create(
            first_name="ว่าง",
            last_name="เปล่า",
            hn="HN-NONE-001",
            gender="F",
            phone="0820000000",
        )
        BiologicalRecord.objects.create(patient=empty_record_patient, doctor=self.doctor)
        resp_axes_none = self.client.get(reverse('clinical:axes_explorer') + f'?patient_id={empty_record_patient.pk}')
        self.assertEqual(resp_axes_none.status_code, 200)

    def test_htmx_update_axis_score(self):
        """ทดสอบการอัปเดตคะแนนแกนรายตัวผ่าน HTMX endpoint"""
        self.client.force_login(self.doctor)

        url = reverse('clinical:update_score_htmx', args=[self.patient.pk])
        resp = self.client.post(url, data={'axis_id': '11', 'score': '88'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "88 / 100")

        # ตรวจสอบค่าในฐานข้อมูล
        record = self.patient.biological_records.first()
        self.assertIsNotNone(record)
        self.assertEqual(record.axis_11, 88)


class PrecisionReportTests(TestCase):
    def setUp(self):
        # Create Doctor user
        self.doctor = User.objects.create_user(
            username='dr_reports',
            email='dr_reports@tspi.com',
            password='Password12345!',
            role='doctor',
            first_name='หมอรายงาน',
            last_name='แม่นยำ'
        )

        # Create Patient user
        self.patient_user = User.objects.create_user(
            username='pt_reports',
            email='pt_reports@tspi.com',
            password='Password12345!',
            role='patient',
            first_name='คนไข้',
            last_name='ทดสอบรายงาน'
        )

        # Create Patient
        self.patient = Patient.objects.create(
            hn='HN-REP-001',
            first_name='ประเสริฐ',
            last_name='ดีเลิศ',
            gender='M',
            phone='0888888888',
            allergies='Penicillin'
        )

        # Create Biological Record
        self.bio_record = BiologicalRecord.objects.create(
            patient=self.patient,
            doctor=self.doctor,
            is_baseline=True,
            axis_1=80,
            axis_5=75,
            axis_11=65
        )

        self.client = Client()

    def test_report_create_and_snapshot_frozen(self):
        """ทดสอบการสร้าง Snapshot รายงานและแช่แข็งคะแนน 39 แกน"""
        self.client.force_login(self.doctor)

        url = reverse('clinical:report_create', args=[self.patient.pk])
        resp = self.client.post(url, data={
            'status': 'draft',
            'doctor_summary': 'ตรวจพบการอักเสบระดับเซลล์สูง'
        })
        self.assertEqual(resp.status_code, 302)

        analysis = AnalysisRecord.objects.filter(patient=self.patient).first()
        self.assertIsNotNone(analysis)
        self.assertEqual(int(analysis.snapshot_scores.get('1') or analysis.snapshot_scores.get(1)), 80)
        self.assertEqual(int(analysis.snapshot_scores.get('5') or analysis.snapshot_scores.get(5)), 75)

    def test_report_draft_has_watermark_and_approved_removes_it(self):
        """Pillar 15: ฉบับร่างต้องมีลายน้ำ DRAFT และเมื่ออนุมัติลายน้ำจะหายไป"""
        analysis = AnalysisRecord.objects.create(
            patient=self.patient,
            biological_record=self.bio_record,
            physician=self.doctor,
            status='draft',
            snapshot_scores=self.bio_record.to_scores_dict()
        )

        # 1. ทดสอบฉบับร่าง (Draft)
        context_draft = PrecisionReportGenerator.get_report_context(analysis)
        self.assertIsNotNone(context_draft['watermark_text'])
        self.assertIn("DRAFT", context_draft['watermark_text'])

        # 2. ทำการอนุมัติ (Approve Sign-off)
        self.client.force_login(self.doctor)
        signoff_url = reverse('clinical:report_signoff', args=[analysis.pk])
        resp = self.client.post(signoff_url, data={'action': 'approve'})
        self.assertEqual(resp.status_code, 302)

        analysis.refresh_from_db()
        self.assertEqual(analysis.status, 'approved')
        self.assertIsNotNone(analysis.approved_at)

        # ตรวจสอบว่าลายน้ำถูกลบออก
        context_approved = PrecisionReportGenerator.get_report_context(analysis)
        self.assertIsNone(context_approved['watermark_text'])
        self.assertTrue(context_approved['is_approved'])

    def test_report_pdf_binary_generation_weasyprint(self):
        """ทดสอบเครื่องยนต์ WeasyPrint สร้างไฟล์ PDF ไบนารีสมบูรณ์ (ขึ้นต้นด้วย %PDF)"""
        analysis = AnalysisRecord.objects.create(
            patient=self.patient,
            biological_record=self.bio_record,
            physician=self.doctor,
            status='approved',
            snapshot_scores=self.bio_record.to_scores_dict()
        )

        pdf_bytes = PrecisionReportGenerator.generate_pdf(analysis, edition='physician')
        self.assertIsInstance(pdf_bytes, bytes)
        self.assertTrue(pdf_bytes.startswith(b'%PDF'))
        self.assertGreater(len(pdf_bytes), 1000)

    def test_report_pdf_download_view_and_auditlog(self):
        """Pillar 8: ตรวจสอบการดาวน์โหลด PDF สำเร็จและบันทึก AuditLog"""
        self.client.force_login(self.doctor)

        analysis = AnalysisRecord.objects.create(
            patient=self.patient,
            biological_record=self.bio_record,
            physician=self.doctor,
            status='approved',
            snapshot_scores=self.bio_record.to_scores_dict()
        )

        pdf_url = reverse('clinical:report_pdf', args=[analysis.pk])
        resp = self.client.get(pdf_url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'application/pdf')
        self.assertTrue(resp.content.startswith(b'%PDF'))

        # ตรวจสอบ AuditLog
        audit = AuditLog.objects.filter(
            action="REPORT_PDF_DOWNLOADED",
            user=self.doctor,
            object_id=str(analysis.pk)
        ).first()
        self.assertIsNotNone(audit)

    def test_patient_owner_always_gets_patient_edition(self):
        """ผู้ป่วยเจ้าของรายงานเปลี่ยน ?edition=physician เพื่อโหลดฉบับแพทย์ไม่ได้"""
        from unittest.mock import patch
        self.patient.user = self.patient_user
        self.patient.save()
        analysis = AnalysisRecord.objects.create(
            patient=self.patient, biological_record=self.bio_record, physician=self.doctor,
            status='released', snapshot_scores=self.bio_record.to_scores_dict(),
        )
        self.client.force_login(self.patient_user)
        with patch('clinical.views_report.ReportGeneratorService.generate_patient_pdf', return_value=b'%PDF-patient') as patient_pdf, \
             patch('clinical.views_report.ReportGeneratorService.generate_physician_pdf', return_value=b'%PDF-physician') as physician_pdf:
            resp = self.client.get(reverse('clinical:report_pdf', args=[analysis.pk]) + '?edition=physician')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content, b'%PDF-patient')
        patient_pdf.assert_called_once()
        physician_pdf.assert_not_called()

    def test_report_rbac_blocking_for_patient_role(self):
        """Pillar 2: คนไข้ทั่วไปต้องถูกบล็อกด้วย 403 Forbidden ไม่ให้เข้าศูนย์รายงานแพทย์"""
        self.client.force_login(self.patient_user)

        resp = self.client.get(reverse('clinical:report_dashboard'))
        self.assertEqual(resp.status_code, 403)

    def test_ai_three_editions_authoring_sanitization_and_omics_gate(self):
        """
        EP6: ตรวจสอบการเขียนรายงาน 3 ฉบับ (Physician 5 บท, Patient 7 บท, Multi-Omics Gate)
        - ฉบับคนไข้ต้องไม่มีแท็ก [MEASURED], AXIS_1 หรือคะแนน 85/100 หลุดออกมา
        - ฉบับ Multi-Omics แสดง Readiness Mode เมื่อไม่มีข้อมูล Omics และแสดง Full Omics เมื่อมีข้อมูล
        """
        self.client.force_login(self.doctor)
        create_url = reverse('clinical:report_create', args=[self.patient.pk])

        # 1. สร้างรายงานพร้อม AI Authoring (ยังไม่มี Omics)
        resp = self.client.post(create_url, data={
            'status': 'draft',
            'use_ai': '1',
            'doctor_summary': '[MEASURED] AXIS_1 inflammation high 85/100',
        })
        self.assertEqual(resp.status_code, 302)
        analysis = AnalysisRecord.objects.filter(patient=self.patient).first()
        self.assertIsNotNone(analysis)
        editions = analysis.ai_editions_json
        self.assertEqual(len(editions.get('physician', [])), 5)
        self.assertEqual(len(editions.get('patient', [])), 7)
        self.assertEqual(len(editions.get('multiomics', [])), 3)
        self.assertFalse(editions.get('omics_available'))

        # 2. ตรวจสอบ Raw HTML ของทั้ง 3 ฉบับ (ตรงกับ WeasyPrint PDF 100%)
        raw_url = reverse('clinical:report_raw_html', args=[analysis.pk])
        r_phys = self.client.get(raw_url + '?edition=physician')
        self.assertEqual(r_phys.status_code, 200)
        self.assertContains(r_phys, 'Chapter 1 — TSPI Biological State Summary')

        r_pat = self.client.get(raw_url + '?edition=patient')
        self.assertEqual(r_pat.status_code, 200)
        self.assertContains(r_pat, 'สิ่งที่เราทราบแน่ชัดเกี่ยวกับร่างกายของคุณ')
        self.assertNotContains(r_pat, '[MEASURED]')
        self.assertNotContains(r_pat, 'AXIS_1')
        self.assertNotContains(r_pat, '85/100')

        r_omics = self.client.get(raw_url + '?edition=omics')
        self.assertEqual(r_omics.status_code, 200)
        self.assertContains(r_omics, 'Omics Readiness')

        # 3. หากผู้ป่วยมีข้อมูล Multi-Omics และกด Regenerate ต้องเปลี่ยนเป็น Full Omics
        self.patient.extra_data = {'omics': {'microbiome': {'diversity': 'Low'}, 'genomics': {'MTHFR': 'C677T'}}}
        self.patient.save(update_fields=['extra_data'])

        regen_resp = self.client.post(reverse('clinical:report_ai_generate', args=[analysis.pk]), data={
            'edition': 'omics',
            'action': 'regenerate',
        })
        self.assertEqual(regen_resp.status_code, 302)
        analysis.refresh_from_db()
        self.assertTrue(analysis.ai_editions_json.get('omics_available'))
        r_omics2 = self.client.get(raw_url + '?edition=omics')
        self.assertContains(r_omics2, 'Full Omics Profile')

        # 4. ตรวจสอบ PDF Binary Generation ทั้ง 3 ฉบับ (WeasyPrint)
        for ed in ('physician', 'patient', 'omics'):
            pdf_resp = self.client.get(reverse('clinical:report_pdf', args=[analysis.pk]) + f'?edition={ed}')
            self.assertEqual(pdf_resp.status_code, 200)
            self.assertTrue(pdf_resp.content.startswith(b'%PDF'))


class ClinicalRegression500Tests(TestCase):
    """Regression tests for discovered HTTP 500 edge cases across clinical views and templates."""

    def setUp(self):
        self.doctor = User.objects.create_user(
            username='dr_reg500',
            email='dr_reg500@tspi.com',
            password='Password12345!',
            role='doctor',
            first_name='หมอตรวจ',
            last_name='ไม่พัง',
        )
        self.patient = Patient.objects.create(
            hn='HN-REG-500',
            first_name='สมชาย',
            last_name='ทดสอบระบบ',
            gender='M',
            phone='0899990000',
        )
        self.client = Client()
        self.client.force_login(self.doctor)

    def test_report_create_without_bio_record_redirects_safely(self):
        url = reverse('clinical:report_create', args=[self.patient.pk])
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 302)
        self.assertIn(f"{reverse('clinical:axes_explorer')}?patient_id={self.patient.pk}", resp.url)
        follow = self.client.get(resp.url)
        self.assertEqual(follow.status_code, 200)

    def test_box_dashboard_search_and_unlocked_relevant_axes_render(self):
        box = Box.objects.create(
            patient=self.patient,
            source=Box.Source.WEB,
            status=Box.Status.DONE,
            contents={
                'complaint': 'อ่อนเพลีย',
                'soap': {'subjective': 'อ่อนเพลีย', 'objective': '-', 'assessment': '-', 'plan': '-'},
                'relevant_axes': [
                    {
                        'axis_number': 1,
                        'name': 'Cellular Energy',
                        'clinical_significance': 'Mitochondrial ATP production',
                        'citations': [{'source': 'TSPI Compendium'}],
                    }
                ],
            },
        )

        search_resp = self.client.get(reverse('clinical:box_dashboard'), {'q': 'สมชาย'})
        self.assertEqual(search_resp.status_code, 200)
        self.assertContains(search_resp, 'HN-REG-500')

        session = self.client.session
        session[f'box_unlocked_{box.id}'] = True
        session.save()

        detail_resp = self.client.get(reverse('clinical:box_detail', args=[box.id]))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, 'Axis 1')
        self.assertContains(detail_resp, 'Cellular Energy')

    def test_therapeutic_matrix_with_axes_list_without_target_axes(self):
        sample_modules = [
            {
                'code': 'MOD-AX-1',
                'name': 'Test Phytochemical Module',
                'description': 'Module with axes only',
                'axes': [1, 2],
            }
        ]
        with patch.object(TspiClinicalEngine, 'get_modules_data', return_value=sample_modules):
            resp = self.client.get(reverse('clinical:therapeutic_matrix'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Axis 1')
        self.assertContains(resp, 'Axis 2')




class ReportApprovalGateTests(TestCase):
    """รายงานถึงคนไข้ได้เมื่อแพทย์อนุมัติและกดส่งมอบเท่านั้น"""

    def setUp(self):
        from accounts.models import User
        from patients.models import Patient
        self.doctor = User.objects.create_user(username='dr_gate', password='DoctorPass2026!x', role=User.Role.DOCTOR)
        self.nurse = User.objects.create_user(username='rn_gate', password='NursePass2026!x', role=User.Role.NURSE)
        self.patient = Patient.objects.create(hn='HN-GATE-1', first_name='ทดสอบ', last_name='ประตู')
        self.analysis = AnalysisRecord.objects.create(patient=self.patient, physician=self.doctor,
                                                      status='draft', snapshot_scores={})
        self.url = reverse('clinical:report_signoff', args=[self.analysis.pk])

    def test_nurse_cannot_approve_or_release(self):
        self.client.force_login(self.nurse)
        for action in ('approve', 'release'):
            resp = self.client.post(self.url, {'action': action})
            self.assertEqual(resp.status_code, 403)
        self.analysis.refresh_from_db()
        self.assertEqual(self.analysis.status, 'draft')

    def test_release_requires_approval_first(self):
        self.client.force_login(self.doctor)
        self.client.post(self.url, {'action': 'release'})
        self.analysis.refresh_from_db()
        self.assertEqual(self.analysis.status, 'draft')
        self.client.post(self.url, {'action': 'approve'})
        self.client.post(self.url, {'action': 'release'})
        self.analysis.refresh_from_db()
        self.assertEqual(self.analysis.status, 'released')

    def test_cannot_approve_while_ai_job_pending(self):
        from intelligence.models import AIJob
        AIJob.objects.create(kind=AIJob.Kind.REPORT_COMPOSE, analysis=self.analysis,
                             requested_by=self.doctor, payload={})
        self.client.force_login(self.doctor)
        self.client.post(self.url, {'action': 'approve'})
        self.analysis.refresh_from_db()
        self.assertEqual(self.analysis.status, 'draft')

    def test_patient_cannot_download_approved_but_unreleased(self):
        patient_user = User.objects.create_user(username='pt_gate', password='PatientPass2026!x', role=User.Role.PATIENT)
        self.patient.user = patient_user
        self.patient.save()
        self.analysis.status = 'approved'
        self.analysis.save()
        self.client.force_login(patient_user)
        resp = self.client.get(reverse('clinical:report_pdf', args=[self.analysis.pk]))
        self.assertEqual(resp.status_code, 403)

    def test_patient_edition_never_shows_doctor_notes(self):
        from clinical.services.report_generator import ReportGeneratorService
        self.analysis.doctor_summary = 'pt non-compliant, r/o malignancy, f/u US 3 mo'
        self.analysis.save()
        html = ReportGeneratorService.render_html_for_edition(self.analysis, 'patient')
        self.assertNotIn('non-compliant', html)
        self.assertNotIn('malignancy', html)
        physician = ReportGeneratorService.render_html_for_edition(self.analysis, 'physician')
        self.assertIn('non-compliant', physician)
