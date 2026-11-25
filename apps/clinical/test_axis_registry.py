"""
กันไม่ให้ชื่อ 39 แกนแตกเป็นหลายชุดอีก: ทุกส่วนต้องอ่านจาก ai_service/axis_registry.py
ซึ่งตรงกับตารางที่แพทย์ยืนยัน 2026-11-25
"""

import json
from pathlib import Path

from django.test import SimpleTestCase

from ai_service import axis_registry as registry
from ai_service.main import SUGGEST_AXES_PROMPT
from clinical.invariants import AXIS_DISPLAY_ALIASES, CANONICAL_12_DOMAINS, CANONICAL_39_AXES, resolve_canonical_axis_name
from clinical.tspi_engine import SYSTEM_DOMAINS

DATA_DIR = Path(__file__).resolve().parent / 'data'


class AxisRegistryTests(SimpleTestCase):
    def test_doctor_confirmed_names(self):
        self.assertEqual(len(registry.OFFICIAL_39_AXES), 39)
        self.assertEqual(registry.canonical_name(36), "Local Organ & Tissue Interface")
        self.assertEqual(registry.canonical_name(26), "Stem Cell & Hematopoiesis")
        self.assertEqual(registry.domain_of(36), 11)
        self.assertEqual(registry.domain_axes(12), [37, 38, 39])

    def test_domains_cover_every_axis_once(self):
        covered = [a for d in registry.OFFICIAL_12_DOMAINS for a in registry.domain_axes(d)]
        self.assertEqual(covered, list(range(1, 40)))

    def test_emr_uses_the_same_registry(self):
        self.assertEqual(CANONICAL_39_AXES, registry.OFFICIAL_39_AXES)
        self.assertEqual(CANONICAL_12_DOMAINS["D11"], "Organ Axis")
        engine_axes = {info["code"]: info["axes"] for info in SYSTEM_DOMAINS.values()}
        self.assertEqual(engine_axes["D11"], [35, 36])
        self.assertEqual(engine_axes["D12"], [37, 38, 39])

    def test_old_emr_names_are_not_aliases(self):
        # ชื่อชุดเก่าที่ความหมายต่างต้องไม่ถูกแปลงเป็นชื่อหลักโดยอัตโนมัติ
        self.assertEqual(resolve_canonical_axis_name(26, "Bone Remodeling & Mineral Homeostasis"),
                         "Bone Remodeling & Mineral Homeostasis")
        self.assertEqual(resolve_canonical_axis_name(36, "Oncology"), "Oncology")
        self.assertEqual(resolve_canonical_axis_name(3, "Pathogen Defense"), registry.canonical_name(3))
        self.assertNotIn(36, AXIS_DISPLAY_ALIASES)

    def test_knowledge_json_matches_registry(self):
        data = json.loads((DATA_DIR / 'tspi_39_axes.json').read_text(encoding='utf-8'))
        for domain in data['domains']:
            self.assertEqual(domain['title'], registry.OFFICIAL_12_DOMAINS[domain['domain_id']])
            for axis in domain['axes']:
                self.assertEqual(axis['name'], registry.canonical_name(axis['axis_id']))

    def test_copilot_prompt_lists_registry_names(self):
        for axis_id in registry.OFFICIAL_39_AXES:
            self.assertIn(registry.axis_label(axis_id), SUGGEST_AXES_PROMPT)
        self.assertNotIn("Telomere Dynamics", SUGGEST_AXES_PROMPT)
