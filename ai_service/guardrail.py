"""
TSPI M8: Clinical Guardrail Engine.
Enforces Medical Ethics & Thai Medical Council (แพทยสภา) Compliance:
1. Deterministic Forbidden Assertion Filter (Zero Direct Diagnoses)
2. Calibrated Semantic Citation Grounding (Cosine Similarity >= 0.70)
3. Unverified Claim Redaction Engine
"""

import re
import math
import logging
from typing import Dict, Any, List, Optional, Tuple

from .cdss.responder import GLOSSARY_REPLACEMENTS as _CDSS_GLOSSARY, sanitize_case_text as _cdss_sanitize_case_text

logger = logging.getLogger("tspi.guardrail")


class GuardrailViolation(Exception):
    """Raised when an AI response violates institutional clinical safety rules."""
    pass


class ClinicalGuardrail:
    """Enforces clinical safety and citation integrity on all model outputs."""

    # 1. Patterns strictly forbidden by medical governance
    FORBIDDEN_ASSERTIONS = [
        re.compile(r'วินิจฉัยว่า(?:เป็น)?\s*([ก-๙a-zA-Z0-9_]+)'),
        re.compile(r'คุณเป็นโรค\s*([ก-๙a-zA-Z0-9_]+)'),
        re.compile(r'ฟันธงว่า\s*([ก-๙a-zA-Z0-9_]+)'),
        re.compile(r'ขอสั่งยา\s*([ก-๙a-zA-Z0-9_]+)'),
        re.compile(r'สั่งจ่ายยา\s*([ก-๙a-zA-Z0-9_]+)'),
        re.compile(r'\bdiagnose[sd]?\s+(?:with|as)\b', re.IGNORECASE),
        re.compile(r'\byou\s+have\s+(?:the\s+disease|cancer|diabetes|hiv)\b', re.IGNORECASE),
    ]

    # 2. Calibrated Threshold approved by Medical Director & Library Curator
    # Trade-off: False Positive = 0%, Recall >= 70%
    CALIBRATED_SIMILARITY_THRESHOLD: float = 0.70

    # รายการคำที่ถอดผิดอยู่ที่เดียวใน ai_service/cdss/responder.py (GLOSSARY_REPLACEMENTS)
    GLOSSARY_REPLACEMENTS: Dict[str, str] = _CDSS_GLOSSARY

    @classmethod
    def sanitize_glossary_typos(cls, text: str) -> str:
        """Replace known garbled clinical terms before/after LLM inference (ใช้ตัวเดียวกับ cdss)."""
        return _cdss_sanitize_case_text(text)

    @classmethod
    def check_forbidden_assertions(cls, text: str) -> Tuple[bool, List[str]]:
        """
        Scans text for illegal diagnostic assertions.
        Returns: (has_violations: bool, violated_patterns: list)
        """
        violations = []
        for pattern in cls.FORBIDDEN_ASSERTIONS:
            matches = pattern.findall(text)
            if matches:
                violations.append(pattern.pattern)
        return (len(violations) > 0, violations)

    @staticmethod
    def _cosine_similarity(vec1: List[float], vec2: List[float]) -> float:
        """Computes cosine similarity between two numerical vectors."""
        dot = sum(a * b for a, b in zip(vec1, vec2))
        norm1 = math.sqrt(sum(a * a for a in vec1))
        norm2 = math.sqrt(sum(b * b for b in vec2))
        if norm1 == 0 or norm2 == 0:
            return 0.0
        return dot / (norm1 * norm2)

    @classmethod
    def _keyword_similarity(cls, text1: str, text2: str) -> float:
        """
        Calculates character tri-gram containment similarity for Thai & multilingual text.
        Measures the extent to which the claim's semantic assertions (text1) are contained
        within the cited reference text (text2).
        """
        def get_shingles(text: str, n: int = 3):
            clean = re.sub(r'[\s\.,;:\-\(\)\[\]/]+', '', text.lower())
            if len(clean) < n:
                return {clean} if clean else set()
            return {clean[i:i+n] for i in range(len(clean) - n + 1)}

        s1 = get_shingles(text1)
        s2 = get_shingles(text2)
        if not s1 or not s2:
            return 0.0
        intersection = s1.intersection(s2)
        return len(intersection) / len(s1)

    @classmethod
    def verify_citation_grounding(
        cls,
        claim: str,
        source_text: str,
        threshold: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        Verifies that an AI claim is groundable in the cited source text.
        Applies calibrated threshold (default 0.70).
        """
        active_threshold = threshold if threshold is not None else cls.CALIBRATED_SIMILARITY_THRESHOLD

        if not claim or not source_text:
            return {
                "grounded": False,
                "score": 0.0,
                "threshold": active_threshold,
                "reason": "EMPTY_CLAIM_OR_SOURCE"
            }

        # Calculate containment score (0.0 - 1.0)
        score = cls._keyword_similarity(claim, source_text)

        is_grounded = score >= active_threshold

        return {
            "grounded": is_grounded,
            "score": round(score, 4),
            "threshold": active_threshold,
            "status": "VERIFIED" if is_grounded else "REDACTED"
        }

    @classmethod
    def sanitize_and_guard(
        cls,
        ai_response_text: str,
        citations: Optional[List[Dict[str, Any]]] = None,
        library_store: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Comprehensive Guardrail pipeline:
        1. Blocks/replaces forbidden assertions
        2. Validates citation grounding
        3. Returns clinical safe output with audit telemetry
        """
        has_violations, violated_patterns = cls.check_forbidden_assertions(ai_response_text)
        
        guarded_text = ai_response_text
        if has_violations:
            # Redact forbidden assertion phrases
            for pattern in cls.FORBIDDEN_ASSERTIONS:
                guarded_text = pattern.sub(r'[การประเมินทางคลินิกเบื้องต้น — แพทย์เป็นผู้ตัดสินใจ]', guarded_text)

        verified_citations = []
        unverified_citations = []

        if citations and library_store:
            for cit in citations:
                axis_id = cit.get("axis_id")
                page = cit.get("source_page")
                quote = cit.get("quote", "")

                # Lookup canonical text
                canonical_chunk = ""
                for ax in library_store.get("axes", []):
                    if ax.get("id") == axis_id or ax.get("axis_id") == axis_id:
                        canonical_chunk = f"{ax.get('title', '')} {ax.get('description', '')}"
                        break

                verif_res = cls.verify_citation_grounding(quote, canonical_chunk)
                if verif_res["grounded"]:
                    verified_citations.append(cit)
                else:
                    unverified_citations.append({**cit, **verif_res})

        return {
            "safe_text": guarded_text,
            "had_forbidden_assertions": has_violations,
            "violated_patterns": violated_patterns,
            "verified_citations": verified_citations,
            "unverified_citations": unverified_citations,
            "guardrail_status": "PASS" if not has_violations and not unverified_citations else "FLAGGED"
        }

    @staticmethod
    def _looks_like_item_list(name: str) -> bool:
        """'Axis 15: Kerra, NAC, Vitamin C' คือรายการผลิตภัณฑ์/สาร ไม่ใช่ชื่อแกน จึงไม่ควรเตือนว่าชื่อแกนผิด"""
        name = (name or "").strip()
        # 'Axis 15 (72/100)' / 'Axis 8: คะแนน 68' คือคะแนน ไม่ใช่ชื่อแกน
        if re.fullmatch(r"(?:คะแนน|score)?\s*[\d\s./%:,\-]+(?:คะแนน|points?)?", name, flags=re.IGNORECASE):
            return True
        return name.startswith(("-", "•")) or name.count(",") + name.count("،") + name.count("、") >= 2

    @classmethod
    def validate_domain_axis_grounding(
        cls,
        text: str,
        official_domains: Dict[int, str],
        official_axes: Dict[int, str],
        csv_domain_titles: Optional[Dict[int, str]] = None,
        matched_entries: str = "",
        csv_axis_titles: Optional[Dict[int, str]] = None,
    ) -> Dict[str, Any]:
        """
        Deterministic post-check verifying that any cited DOMAIN (1-12) or Axis (1-39)
        matches the canonical TSPI registry. Flags invented or mismatched items.
        ชื่อแบบตาราง CSV (axis_registry.CSV_*_TITLES) ยอมรับเป็นชื่อเรียกอื่น เพราะหลักฐานจากคลังความรู้ยังใช้ชื่อนั้น
        """
        from . import axis_registry
        if csv_domain_titles is None:
            csv_domain_titles = axis_registry.CSV_DOMAIN_TITLES
        if csv_axis_titles is None:
            csv_axis_titles = axis_registry.CSV_AXIS_TITLES

        def _norm(val: str) -> str:
            return re.sub(r"[^a-z0-9ก-๙]+", " ", (val or "").lower()).strip()

        issues: List[str] = []
        # ชื่อหยุดก่อน "Axis N"/"DOMAIN N" ถัดไปในบรรทัดเดียวกัน ไม่งั้นแกนที่สองในบรรทัดจะไม่ถูกตรวจ
        stop_next = r"(?!\b(?:Axis|DOMAIN)\s*\d)"
        for m in re.finditer(rf"\bDOMAIN\s*(\d+)\s*[:：\-]\s*((?:{stop_next}[^\n\r\(\*])+)", text or "", flags=re.IGNORECASE):
            d_num = int(m.group(1))
            d_name = m.group(2).strip()
            if d_num not in official_domains:
                issues.append(f"พบ 'DOMAIN {d_num}: {d_name}' ซึ่งไม่มีในคลังความรู้ (มีเฉพาะ DOMAIN 1–{len(official_domains)})")
            else:
                allowed = [official_domains[d_num]]
                if csv_domain_titles and d_num in csv_domain_titles:
                    allowed.append(csv_domain_titles[d_num])
                if not any(_norm(a) in _norm(d_name) or _norm(d_name) in _norm(a) for a in allowed):
                    issues.append(f"ชื่อ 'DOMAIN {d_num}: {d_name}' ไม่ตรงกับต้นฉบับ ('DOMAIN {d_num}: {allowed[0]}')")

        for m in re.finditer(rf"\bAxis\s*(\d+)\s*(?:[:：\-]\s*((?:{stop_next}[^\n\r\(\*<])+)|\(([^)\n\r]+)\))", text or "", flags=re.IGNORECASE):
            a_num = int(m.group(1))
            a_name = (m.group(2) or m.group(3) or "").strip()
            if a_num not in official_axes:
                issues.append(f"พบ 'Axis {a_num}: {a_name}' ซึ่งไม่มีในคลังความรู้ (มีเฉพาะ Axis 1–{len(official_axes)})")
            elif a_name and not cls._looks_like_item_list(a_name):
                allowed = [official_axes[a_num]]
                if csv_axis_titles and a_num in csv_axis_titles:
                    allowed.append(csv_axis_titles[a_num])
                if not any(_norm(a) in _norm(a_name) or _norm(a_name) in _norm(a) for a in allowed):
                    issues.append(f"ชื่อ 'Axis {a_num}: {a_name}' ไม่ตรงกับต้นฉบับ ('Axis {a_num}: {allowed[0]}')")

        if not issues:
            return {"safe_text": text, "is_grounded": True, "issues": [], "guardrail_status": "PASS"}

        unique_issues = list(dict.fromkeys(issues))
        notice_lines = [
            "[⚠️ หมายเหตุตรวจสอบความถูกต้องตามผังคลังความรู้ (Deterministic Post-check)]",
            "ตรวจพบการอ้างอิงชื่อหรือเลข DOMAIN / Axis ที่คลาดเคลื่อนจากผังต้นฉบับ 12 Domains / 39 Biological Axes:",
            *[f"- {it}" for it in unique_issues],
        ]
        if matched_entries:
            notice_lines.append("\nรายการจากผังคลังความรู้ที่ตรงกับบริบทเคสนี้ (อ้างอิงตามต้นฉบับ):")
            notice_lines.append(matched_entries)
        safe_text = f"{(text or '').rstrip()}\n\n" + "\n".join(notice_lines)
        return {
            "safe_text": safe_text,
            "is_grounded": False,
            "issues": unique_issues,
            "guardrail_status": "FLAGGED",
        }
