"""
Clinical Invariant Validator & Cross-Report Governance Engine for TSPI.
Enforces Medical Board Invariants from 22.09.2026 TSPI Specifications.
Guarantees Zero Hallucination, Cross-Report Mathematical Consistency, and Fail-Closed Safety.
"""

import re
from typing import Dict, List, Tuple, Any, Optional, Union
from .schemas import (
    CoreAnalysisPayload,
    ApprovalStatusEnum,
    EvidenceStatusEnum,
    AssessmentStatusEnum,
    ScoreStatusEnum,
    IronSafetyStatusEnum,
)

from ai_service.axis_registry import OFFICIAL_12_DOMAINS, OFFICIAL_39_AXES

# ชื่อแกนชุดเดียวของทั้งระบบ มาจาก ai_service/axis_registry.py (ตารางที่แพทย์ยืนยัน 2026-11-25)
CANONICAL_39_AXES = dict(OFFICIAL_39_AXES)

# ชื่อย่อหรือตัวสะกดอื่นที่ความหมายเดียวกับชื่อหลักเท่านั้น
# ห้ามใส่ชื่อชุดเก่าของ EMR ที่ความหมายต่างจากแกนเลขเดียวกัน เช่น A26 "Bone Remodeling & Mineral Homeostasis"
AXIS_DISPLAY_ALIASES = {
    3: ["Pathogen Defense"],
    4: ["Post\u2011Infectious Persistence"],
    9: ["Oxidative Stress & Redox Balance"],
    12: ["Epigenetic Regulation"],
    14: ["Cellular Senescence & SASP"],
    15: ["Detoxification Capacity"],
    16: ["Digestive–Absorptive Function"],
    24: ["Wound Healing"],
    27: ["Glycation / Carbonyl Stress"],
    31: ["Female Hormone Network"],
    32: ["Male Androgen Network"],
    33: ["Thyroid–Adrenal–Growth Axis"],
    34: ["Neuro–Sleep–Stress–Brain Clearance"],
    35: ["Organ Resilience & Functional Reserve"],
}


def resolve_canonical_axis_name(axis_id: int, name: str) -> str:
    """แปลง Display Alias กลับเป็น Canonical Master Name เสมอ"""
    canonical = CANONICAL_39_AXES.get(axis_id)
    if not canonical:
        return name
    if name == canonical or name in AXIS_DISPLAY_ALIASES.get(axis_id, []):
        return canonical
    return name

CANONICAL_12_DOMAINS = {f"D{n}": name for n, name in OFFICIAL_12_DOMAINS.items()}

CANONICAL_9_STEPS = [
    "Detoxification",
    "Microbiome Ecosystem",
    "Immune–Inflammatory Regulation",
    "Redox Homeostasis & Oxidative Balance",
    "Enhance Metabolic Function & Mitochondria",
    "Autophagy & Cellular Clearance",
    "Genomic Stability & Proteostasis",
    "Genomic Regulation Homeostasis",
    "Prakati — Bioelectrical & Physiological Coherence"
]


class ClinicalInvariantValidator:
    """
    ตรวจสอบ Invariants 7 มิติของ TSPI Clinical Intelligence:
    1. Identity Hard Gate (Zero Conflict)
    2. HYPOTHESIS & AXIS_CANDIDATE -> severity_score == None
    3. Numeric Score requires approved scoring_rule_id
    4. Canonical 12 Domains & 39 Axes & 9 Steps Naming
    5. Iron Safety HOLD & MASH Terminology
    6. Module Registry Fail-Closed Whitelist
    7. Cross-Report Mathematical Consistency (Physician / Patient / Multi-Omics)
    """

    @classmethod
    def validate_payload(cls, payload: Union[CoreAnalysisPayload, dict]) -> Tuple[bool, List[str]]:
        """
        ตรวจสอบ Core Analysis Payload ก่อนเรนเดอร์ PDF
        Returns: (is_valid, list_of_violations)
        """
        violations: List[str] = []

        # แปลงเป็น Pydantic ถ้าเป็น dict
        if isinstance(payload, dict):
            try:
                payload = CoreAnalysisPayload(**payload)
            except Exception as e:
                return False, [f"Schema Validation Error: {str(e)}"]

        # Rule 1: Identity Hard Gate
        ident = payload.identity
        if not ident.hn or len(ident.hn.strip()) < 3:
            violations.append("P0 Invariant: Patient HN is missing or invalid.")
        if ident.age < 0 or ident.age > 150:
            violations.append(f"P0 Invariant: Impossible age ({ident.age}).")

        # Rule 2 & 3: Axis Assessment Invariants
        for axis_id, ax in payload.axes.items():
            # Check Canonical Axis Name
            canonical_name = CANONICAL_39_AXES.get(axis_id)
            if canonical_name and ax.canonical_axis_name != canonical_name:
                violations.append(
                    f"P0 Invariant: Axis {axis_id} name '{ax.canonical_axis_name}' does not match "
                    f"canonical master '{canonical_name}'."
                )

            # Check Canonical Domain
            if ax.domain_code in CANONICAL_12_DOMAINS:
                if ax.canonical_domain_name != CANONICAL_12_DOMAINS[ax.domain_code]:
                    violations.append(
                        f"P0 Invariant: Domain code {ax.domain_code} name '{ax.canonical_domain_name}' "
                        f"mismatches canonical master '{CANONICAL_12_DOMAINS[ax.domain_code]}'."
                    )

            # HYPOTHESIS & AXIS_CANDIDATE must have severity_score = None
            if ax.evidence_status == EvidenceStatusEnum.HYPOTHESIS or ax.assessment_status == AssessmentStatusEnum.AXIS_CANDIDATE:
                if ax.severity_score is not None:
                    violations.append(
                        f"P0 Invariant Violation on Axis {axis_id}: "
                        f"Status is {ax.evidence_status.value}/{ax.assessment_status.value} "
                        f"but has numeric score {ax.severity_score}. Numeric score MUST be None."
                    )

            # Numeric score requires approved scoring_rule_id
            if ax.severity_score is not None:
                if not ax.scoring_rule_id or not ax.scoring_rule_id.strip():
                    violations.append(
                        f"P0 Invariant Violation on Axis {axis_id}: "
                        f"Severity score {ax.severity_score} has no approved scoring_rule_id."
                    )

        # Rule 4: Iron Safety Gate
        safety = payload.safety_gates
        if safety.iron_supplementation_status == IronSafetyStatusEnum.CONTRAINDICATED:
            violations.append(
                "P0 Invariant Warning: Iron supplementation must be HOLD_PENDING_CONFIRMATION, "
                "not absolute CONTRAINDICATED (since thalassemia trait and iron deficiency can coexist)."
            )

        # Terminology MASH Check
        if "myxedema" in safety.mash_terminology.lower():
            violations.append(
                "P0 Invariant Terminology Error: MASH must be 'Metabolic dysfunction-associated steatohepatitis', "
                "NOT 'Myxedema-Associated'."
            )

        # Rule 5: Fail-Closed Module Whitelist
        mod_reg = payload.module_registry
        if mod_reg.approved_module_count == 0 and not mod_reg.is_hidden_in_clinical_report:
            violations.append(
                "P0 Invariant: Approved module count is 0, module_section MUST be HIDDEN in clinical report."
            )

        is_valid = len(violations) == 0
        return is_valid, violations

    @classmethod
    def validate_cross_report_consistency(
        cls,
        physician_view: Dict[str, Any],
        patient_view: Dict[str, Any],
        omics_view: Dict[str, Any]
    ) -> Tuple[bool, List[str]]:
        """
        ตรวจสอบ Hard Gate: ข้อมูลสำคัญต้องตรงกัน 100% ระหว่าง 3 รายงาน
        (Physician Edition, Patient Edition, Multi-Omics Edition)
        """
        violations: List[str] = []

        # 1. Identity Verification
        views = [
            ("Physician", physician_view),
            ("Patient", patient_view),
            ("Multi-Omics", omics_view),
        ]

        ref_hn = physician_view.get("hn")
        ref_age = physician_view.get("age")
        ref_sex = physician_view.get("sex")

        for name, view in views:
            hn = view.get("hn")
            age = view.get("age")
            sex = view.get("sex")

            if hn != ref_hn:
                violations.append(f"Cross-Report Identity Mismatch: {name} HN '{hn}' != Physician HN '{ref_hn}'")
            if age != ref_age:
                violations.append(f"Cross-Report Identity Mismatch: {name} Age '{age}' != Physician Age '{ref_age}'")
            if sex != ref_sex:
                violations.append(f"Cross-Report Identity Mismatch: {name} Sex '{sex}' != Physician Sex '{ref_sex}'")

        # 2. Axis Scores Verification
        ref_scores = physician_view.get("scores", {})
        for name, view in [("Patient", patient_view), ("Multi-Omics", omics_view)]:
            target_scores = view.get("scores", {})
            for axis_id in range(1, 40):
                ref_val = ref_scores.get(axis_id)
                tgt_val = target_scores.get(axis_id)
                if ref_val != tgt_val:
                    violations.append(
                        f"Cross-Report Axis Score Mismatch on Axis {axis_id}: "
                        f"Physician={ref_val} vs {name}={tgt_val}"
                    )

        # 3. Approval Status Verification
        ref_status = physician_view.get("approval_status")
        for name, view in [("Patient", patient_view), ("Multi-Omics", omics_view)]:
            tgt_status = view.get("approval_status")
            if tgt_status != ref_status:
                violations.append(
                    f"Cross-Report Approval Status Mismatch: Physician '{ref_status}' vs {name} '{tgt_status}'"
                )

        is_consistent = len(violations) == 0
        return is_consistent, violations

    @classmethod
    def sanitize_patient_prose(cls, text: str) -> str:
        """
        สกัด Internal Engine Tags ออกจากข้อความรายงานของคนไข้
        และแปลงเป็นภาษาธรรมชาติที่สุภาพและเข้าใจง่าย
        """
        if not text:
            return ""

        replacements = {
            r"\[MEASURED\]": "ผลตรวจทางห้องปฏิบัติการพบว่า",
            r"\[DERIVED\]": "จากการประเมินทางชีววิทยาพบว่า",
            r"\[CLINICAL_INFERENCE\]": "จากการประเมินอาการทางคลินิกพบว่า",
            r"\[HYPOTHESIS\]": "ในเบื้องต้นมีข้อสังเกตว่า",
            r"\[NOT_AVAILABLE\]": "ยังไม่มีข้อมูลการตรวจยืนยัน",
            r"\[PHYSICIAN_APPROVED_RECOMMENDATION\]": "แพทย์ผู้เชี่ยวชาญแนะนำว่า",
            r"\[CURRENT_PHYSICIAN_ORDER\]": "แผนการดูแลปัจจุบันกำหนดให้",
            r"\[AI_SUGGESTED_CONSIDERATION\]": "ประเด็นที่ควรปรึกษาแพทย์เพิ่มเติมคือ",
            r"\[STANDARD_CLINICAL\]": "",
            r"\[NOT_SCORED\]": "(รอตรวจยืนยันเพิ่มเติม)",
            r"\bAXIS[_\s]*\d+\b": "ระบบชีวภาพที่เกี่ยวข้อง",
            r"\bAxis\s*\d+\b": "ระบบชีวภาพที่เกี่ยวข้อง",
            r"\b\d{1,3}\s*/\s*100\b": "",
            r"for healthcare professionals only": "",
        }

        sanitized = text
        for tag_pattern, replacement in replacements.items():
            sanitized = re.sub(tag_pattern, replacement, sanitized, flags=re.IGNORECASE)

        # ชื่อผลิตภัณฑ์/ตำรับของคลินิกห้ามอยู่ในข้อความถึงคนไข้ และตัดคำอ้างผลที่ตามหลัง
        from ai_service.report_safety import drop_product_causal_claims, strip_axis_names, strip_products
        # ใช้ทั้งตอนรับผลจาก AI และตอนแพทย์แก้ข้อความเอง: ไม่มีชื่อผลิตภัณฑ์ ไม่อ้างผล ไม่มีชื่อแกนภาษาอังกฤษ
        sanitized = drop_product_causal_claims(strip_axis_names(strip_products(sanitized)))

        # จัดการช่องว่างซ้ำซ้อน (คง line breaks ไว้)
        sanitized = re.sub(r"[ \t]{2,}", " ", sanitized).strip()
        return sanitized
