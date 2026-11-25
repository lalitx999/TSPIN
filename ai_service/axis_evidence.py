"""
จับคู่หลักฐานในบทสนทนากับทะเบียน A1–A39 ด้วยกฎตายตัว โดย LLM ไม่ได้เป็นผู้เลือกแกน

ผลลัพธ์ของแต่ละแกน: หลักฐานจากเคส -> เลขและชื่อแกน -> สถานะ -> สิ่งที่ยังขาด
ไม่มีคะแนน ไม่จัดอันดับความรุนแรง และไม่แนะนำโมดูล เพราะยังไม่มีกฎที่แพทย์อนุมัติ
เกณฑ์ตัวเลขทั้งหมดมาจากกฎเดิมของระบบ ถ้าไม่มีเกณฑ์จะแสดงค่าไว้โดยไม่ตีความ
"""

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

from . import axis_registry as registry
from .kanda import AXIS_MARKER, AXIS_MARKER_EN
from .red_flags import _is_negated

ASSESSABLE = 'assessable'
SUSPECTED = 'suspected'
NOT_ASSESSABLE = 'not_assessable'
STATUS_LABELS = {
    ASSESSABLE: 'มีข้อมูลให้ประเมิน',
    SUSPECTED: 'สงสัย',
    NOT_ASSESSABLE: 'ยังประเมินไม่ได้',
}

STATUS_LABELS_EN = {
    ASSESSABLE: 'enough data to assess',
    SUSPECTED: 'suspected',
    NOT_ASSESSABLE: 'cannot assess yet',
}

# ข้อความไทยทุกชิ้นที่กฎในไฟล์นี้สร้างได้ แปลตอนแสดงผลภาษาอังกฤษ (เรียงยาวไปสั้นเพื่อไม่ให้แทนที่ซ้อนกัน)
_EN_PHRASES = {
    'ต้องให้แพทย์แปลผลหน่วยนี้': 'a doctor needs to interpret this unit',
    'สูงกว่าเกณฑ์': 'above the threshold of',
    'ต่ำกว่าเกณฑ์': 'below the threshold of',
    'อยู่ในเกณฑ์': 'within range',
    'อยู่ช่วง': 'in the range',
    'อาการอ่อนเพลีย': 'fatigue',
    'อาการท้องผูก': 'constipation',
    'อาการท้องอืดหรือการขับถ่ายเปลี่ยน': 'bloating or a change in bowel habits',
    'ปัญหาการนอนหรือความเครียด': 'sleep problems or stress',
    'อาการปวดข้อหรือกล้ามเนื้อ': 'joint or muscle pain',
    'อาการปวดกระดูก': 'bone pain',
    'การตรวจการทำงานของไมโทคอนเดรียโดยตรง': 'a direct test of mitochondrial function',
    'การตรวจอุจจาระหรือการตรวจการย่อยและดูดซึม': 'a stool test or a digestion and absorption test',
    'การตรวจจุลินทรีย์ในอุจจาระ เช่น 16S rRNA': 'a stool microbiome test such as 16S rRNA',
    'การส่องกล้องลำไส้ใหญ่หรือตรวจอุจจาระ': 'a colonoscopy or stool test',
    'AGE หรือ fructosamine': 'AGE or fructosamine',
    'การตรวจวัดการสร้างและสลายโปรตีนกล้ามเนื้อโดยตรง': 'a direct measurement of muscle protein turnover',
    'ALP หรือภาพถ่ายทางรังสีของกระดูก': 'ALP or a bone X-ray',
    'หลักฐานโดยตรงของเอ็นหรือเนื้อเยื่อเกี่ยวพัน': 'direct evidence about tendons or connective tissue',
    'ผลตรวจไทรอยด์หรือต่อมหมวกไต และกฎประเมินที่แพทย์อนุมัติ':
        'thyroid or adrenal test results, and an assessment rule approved by the doctor',
    'การประเมินการนอนหรือระบบประสาทโดยตรง': 'a direct sleep or nervous system assessment',
}


def _to_english(text: str) -> str:
    for thai in sorted(_EN_PHRASES, key=len, reverse=True):
        text = text.replace(thai, _EN_PHRASES[thai])
    return text


PROMPT_RULE = (
    "ถ้ามี <หลักฐานแกน> ระบบจะแสดงเลขแกน สถานะ และสิ่งที่ยังขาดให้ผู้ป่วยเอง ห้ามเอ่ยเลขหรือชื่อแกนในคำตอบ "
    "ห้ามให้คะแนน จัดอันดับความรุนแรง หรือแนะนำโมดูล ให้อธิบายความหมายของหลักฐานที่ให้มา "
    "และบอกโรคหรือภาวะที่อาจเกี่ยวข้องตามกติกาข้างต้น ห้ามกล่าวถึงภาวะดื้ออินซูลิน เว้นแต่มีค่า Fasting insulin หรือ HOMA-IR"
)


@dataclass(frozen=True)
class Lab:
    key: str
    label: str
    pattern: str
    unit: str
    minimum: float
    maximum: float
    axis: int


_LABS: Tuple[Lab, ...] = (
    Lab('fbs', 'FBS', r'fbs|fpg|fasting\s*(?:blood\s*)?(?:glucose|sugar)|น้ำตาล(?:ในเลือด)?(?:ตอนเช้า)?', 'mg/dL', 20, 800, 5),
    Lab('hba1c', 'HbA1c', r'hba1c|a1c|น้ำตาลสะสม', '%', 3, 20, 5),
    Lab('insulin', 'Fasting insulin', r'(?:fasting\s*)?insulin|อินซูลิน', 'uIU/mL', 0.1, 500, 5),
    Lab('homair', 'HOMA-IR', r'homa[\s-]*ir', '', 0.1, 50, 5),
    Lab('tg', 'TG', r'tg|triglycerides?|ไตรกลีเซอไรด์', 'mg/dL', 10, 5000, 6),
    Lab('hdl', 'HDL', r'hdl(?:-c)?', 'mg/dL', 5, 200, 6),
    Lab('ldl', 'LDL', r'ldl(?:-c)?', 'mg/dL', 5, 500, 6),
    Lab('hscrp', 'hsCRP', r'hs[\s-]*crp', 'mg/L', 0, 300, 1),
    Lab('il6', 'IL-6', r'il[\s-]*6', 'pg/mL', 0, 5000, 1),
)
_LAB_VALUE = {
    lab.key: re.compile(
        rf'(?<![a-z0-9/])(?:{lab.pattern})(?![a-z0-9/])\s*(?:=|:|คือ|ได้|เท่ากับ|ประมาณ|\b(?:is|was|of|at|around|about)\b|\s)*'
        r'(\d+(?:[.,]\d+)?)\s*(mmol\s*/\s*l|mmol\s*/\s*mol|mg\s*/\s*dl|%)?',
        re.IGNORECASE,
    )
    for lab in _LABS
}

_SYMPTOMS = {
    'symptom_fatigue': ('อ่อนเพลีย', 'เพลีย', 'เหนื่อยง่าย', 'fatigue', 'tired all the time', 'always tired',
                        'exhausted'),
    'symptom_constipation': ('ท้องผูก', 'ถ่ายยาก', 'constipation', 'constipated'),
    'symptom_gi': ('ท้องอืด', 'ท้องเฟ้อ', 'ถ่ายผิดปกติ', 'ถ่ายเหลว', 'ท้องเสีย', 'bloating', 'bloated', 'diarrhea',
                   'diarrhoea'),
    'symptom_sleep_stress': ('นอนไม่หลับ', 'หลับยาก', 'เครียด', 'insomnia', "can't sleep", 'trouble sleeping',
                             'stressed'),
    'symptom_joint_pain': ('ปวดข้อ', 'ปวดกล้ามเนื้อ', 'joint pain', 'muscle pain', 'muscle aches'),
    'symptom_bone_pain': ('ปวดกระดูก', 'bone pain'),
}
_SYMPTOM_LABELS = {
    'symptom_fatigue': 'อาการอ่อนเพลีย',
    'symptom_constipation': 'อาการท้องผูก',
    'symptom_gi': 'อาการท้องอืดหรือการขับถ่ายเปลี่ยน',
    'symptom_sleep_stress': 'ปัญหาการนอนหรือความเครียด',
    'symptom_joint_pain': 'อาการปวดข้อหรือกล้ามเนื้อ',
    'symptom_bone_pain': 'อาการปวดกระดูก',
}

# (ชื่อข้อมูล, คีย์ผลตรวจที่ถ้ามีแล้วไม่ต้องขอซ้ำ)
_MISSING: Dict[int, Tuple[Tuple[str, str], ...]] = {
    1: (('hsCRP', 'hscrp'), ('IL-6', 'il6')),
    5: (('FBS', 'fbs'), ('HbA1c', 'hba1c'), ('Fasting insulin', 'insulin'), ('HOMA-IR', 'homair')),
    6: (('TG', 'tg'), ('HDL', 'hdl'), ('LDL', 'ldl')),
    8: (('การตรวจการทำงานของไมโทคอนเดรียโดยตรง', ''),),
    16: (('การตรวจอุจจาระหรือการตรวจการย่อยและดูดซึม', ''),),
    17: (('การตรวจจุลินทรีย์ในอุจจาระ เช่น 16S rRNA', ''),),
    19: (('การส่องกล้องลำไส้ใหญ่หรือตรวจอุจจาระ', ''),),
    27: (('HbA1c', 'hba1c'), ('AGE หรือ fructosamine', ''),),
    28: (('การตรวจวัดการสร้างและสลายโปรตีนกล้ามเนื้อโดยตรง', ''),),
    29: (('ALP หรือภาพถ่ายทางรังสีของกระดูก', ''),),
    30: (('หลักฐานโดยตรงของเอ็นหรือเนื้อเยื่อเกี่ยวพัน', ''),),
    33: (('ผลตรวจไทรอยด์หรือต่อมหมวกไต และกฎประเมินที่แพทย์อนุมัติ', ''),),
    34: (('การประเมินการนอนหรือระบบประสาทโดยตรง', ''),),
}

_AXIS_MENTION = re.compile(
    r'(?<![A-Za-z0-9])A(?:[1-9]|[12]\d|3\d)(?!\d)|แกน(?:ที่)?\s*\d+|axis\s*\d+|'
    + '|'.join(re.escape(name) for name in sorted(registry.OFFICIAL_39_AXES.values(), key=len, reverse=True)),
    re.IGNORECASE,
)
# ดื้ออินซูลินต้องมีผลวัดโดยตรงตามข้อกำหนดของผู้ตรวจ จึงตัดเฉพาะวลีนี้ออกเมื่อยังไม่มีค่า
_UNMEASURED_INSULIN_RESISTANCE = re.compile(
    r'\s*(?:(?:และ|หรือ|รวมถึง)\s*|[,、]\s*)?(?:ภาวะ)?\s*(?:ดื้ออินซูลิน|ดื้อต่ออินซูลิน)(?:\s*\(\s*insulin resistance\s*\))?'
    r'|\s*(?:(?:and|or)\s+|,\s*)?insulin resistance',
    re.IGNORECASE,
)
_ASKS_AXES = re.compile(r'(?<![A-Za-z0-9])A(?:[1-9]|[12]\d|3\d)(?!\d)|แกน|axis', re.IGNORECASE)


@dataclass
class AxisFinding:
    axis: int
    evidence: List[str] = field(default_factory=list)
    relations: Set[str] = field(default_factory=set)
    missing: List[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.axis in registry.HYPOTHESIS_AXES:
            return NOT_ASSESSABLE
        if self.axis in registry.CLINICAL_INFERENCE_AXES:
            return SUSPECTED if self.relations & {'DIRECT_SCORING', 'SUPPORTING'} else NOT_ASSESSABLE
        if 'DIRECT_SCORING' in self.relations:
            return ASSESSABLE
        if 'SUPPORTING' in self.relations:
            return SUSPECTED
        return NOT_ASSESSABLE

    @property
    def code(self) -> str:
        return registry.axis_code(self.axis)

    @property
    def name(self) -> str:
        return registry.canonical_name(self.axis)


@dataclass
class AxisAssessment:
    findings: List[AxisFinding] = field(default_factory=list)
    has_insulin_data: bool = False
    nonspecific_only: bool = False

    def __bool__(self) -> bool:
        return bool(self.findings)

    @property
    def wants_care(self) -> bool:
        return any(item.status in (ASSESSABLE, SUSPECTED) for item in self.findings)

    def resolve_care(self, llm_wants_care: bool) -> bool:
        """อาการไม่เฉพาะเจาะจงอย่างเดียวต้องซักเพิ่มก่อน จึงยังไม่ปิดท้ายด้วยคำชวนนัด"""
        if self.nonspecific_only:
            return False
        return llm_wants_care or self.wants_care

    def prompt_block(self) -> str:
        if not self.findings:
            return ''
        # ไม่ส่งเลขแกนให้ LLM เพื่อไม่ให้ลอกมาตอบ เลขแกนแสดงจากกฎใน render() เท่านั้น
        facts = list(dict.fromkeys(fact for item in self.findings for fact in item.evidence))
        note = ("- อาการนี้ไม่เฉพาะเจาะจงและข้อมูลยังไม่พอ ห้ามระบุโรคหรือกลไกของร่างกาย "
                "ให้บอกว่าข้อมูลยังไม่พอและถามเพิ่ม 1 คำถาม\n") if self.nonspecific_only else ''
        return "<หลักฐานแกน>\n" + "\n".join(f"- {fact}" for fact in facts) + f"\n{note}</หลักฐานแกน>\n\n"

    def render(self, language: str = 'th') -> str:
        if not self.findings:
            return ''
        if language == 'en':
            sections = [AXIS_MARKER_EN]
            for item in self.findings:
                sections.append(f"{item.code} {item.name}: {STATUS_LABELS_EN[item.status]}")
                sections.append(f"- Evidence: {_to_english(', '.join(item.evidence))}")
                if item.missing:
                    sections.append(f"- Still needed: {_to_english(', '.join(item.missing))}")
            return "\n".join(sections)
        sections = [AXIS_MARKER]
        for item in self.findings:
            sections.append(f"{item.code} {item.name}: {STATUS_LABELS[item.status]}")
            sections.append(f"- หลักฐาน: {', '.join(item.evidence)}")
            if item.missing:
                sections.append(f"- ยังขาด: {', '.join(item.missing)}")
        return "\n".join(sections)

    def clean_answer(self, text: str, language: str = 'th') -> str:
        """กันไม่ให้ LLM เดาเลขแกนเอง เมื่อระบบมีผลจับคู่แกนจากกฎแล้ว"""
        if not self.findings:
            return text
        kept = [line for line in str(text or '').splitlines() if not _AXIS_MENTION.search(line)]
        cleaned = "\n".join(kept).strip()
        if not self.has_insulin_data:
            cleaned = _UNMEASURED_INSULIN_RESISTANCE.sub('', cleaned).strip()
        if cleaned:
            return cleaned
        return ('Kanda has summarised the evidence from your information below.' if language == 'en'
                else 'กานดาสรุปหลักฐานจากข้อมูลที่ได้รับไว้ด้านล่างแล้วค่ะ')


def _number(raw: str) -> float:
    return float(raw.replace(',', '.'))


def _extract_labs(texts: Sequence[str]) -> Dict[str, Tuple[float, str]]:
    found: Dict[str, Tuple[float, str]] = {}
    for text in texts:
        value_text = str(text or '')
        for lab in _LABS:
            for match in _LAB_VALUE[lab.key].finditer(value_text):
                unit = re.sub(r'\s+', '', (match.group(2) or '')).lower()
                value = _number(match.group(1))
                # หน่วยอื่นไม่เทียบเกณฑ์ mg/dL จึงเก็บไว้แสดงโดยไม่ตรวจช่วงค่า
                if unit.startswith('mmol') or lab.minimum <= value <= lab.maximum:
                    found[lab.key] = (value, unit)
    return found


def _lab_text(lab: Lab, value: float, unit: str) -> str:
    shown = f"{value:g}"
    if unit.startswith('mmol'):
        return f"{lab.label} {shown} {'mmol/L' if unit == 'mmol/l' else 'mmol/mol'} (ต้องให้แพทย์แปลผลหน่วยนี้)"
    display_unit = lab.unit
    return f"{lab.label} {shown}{'' if display_unit == '%' else ' '}{display_unit}".strip()


def _lab_marker(key: str, value: float) -> Tuple[Optional[str], str]:
    """คืนชื่อกฎและคำอธิบาย ถ้าไม่มีกฎในระบบจะไม่ตีความค่า"""
    if key == 'fbs':
        if value > 125:
            return 'fbs_high', 'สูงกว่าเกณฑ์ 125'
        if value >= 100:
            return 'fbs_prediabetic', 'อยู่ช่วง 100-125'
        if value < 70:
            return 'fbs_low', 'ต่ำกว่าเกณฑ์ 70'
        return None, 'อยู่ในเกณฑ์'
    if key == 'hba1c':
        if value > 6.5:
            return 'hba1c_high', 'สูงกว่าเกณฑ์ 6.5'
        if value >= 5.7:
            return 'hba1c_prediabetic', 'อยู่ช่วง 5.7-6.5'
        return None, 'อยู่ในเกณฑ์'
    limits = {'insulin': ('insulin_high', 10.0), 'homair': ('homair_high', 2.0), 'hscrp': ('hscrp_high', 3.0),
              'il6': ('il6_high', 5.0)}
    if key in limits:
        marker, limit = limits[key]
        return (marker, f'สูงกว่าเกณฑ์ {limit:g}') if value > limit else (None, 'อยู่ในเกณฑ์')
    return None, ''


def _symptoms(texts: Sequence[str]) -> List[str]:
    blob = "\n".join(str(item or '') for item in texts).lower()
    found = []
    for key, terms in _SYMPTOMS.items():
        for term in terms:
            # คำอังกฤษต้องเป็นคำเต็ม เช่น "stressed" ไม่นับใน "distressed"
            pattern = rf'(?<![a-z]){re.escape(term)}(?![a-z])' if re.search(r'[a-z]', term) else re.escape(term)
            if any(not _is_negated(blob, m.start(), m.end()) for m in re.finditer(pattern, blob)):
                found.append(key)
                break
    return found


def _add(findings: Dict[int, AxisFinding], axis: int, evidence: str, relation: str) -> None:
    item = findings.setdefault(axis, AxisFinding(axis))
    if evidence not in item.evidence:
        item.evidence.append(evidence)
    item.relations.add(relation)


def _add_marker(findings: Dict[int, AxisFinding], marker: str, evidence: str) -> None:
    for relation in registry.MARKER_AXIS_RELATIONS[marker]:
        _add(findings, relation['axis'], evidence, relation['relation_type'])


def assess(latest: str, recent: Sequence[str] = ()) -> AxisAssessment:
    """ประเมินเมื่อข้อความล่าสุดมีหลักฐานใหม่ หรือถามถึงแกน เพื่อไม่แปะตารางซ้ำทุกข้อความ"""
    latest_labs = _extract_labs([latest])
    latest_symptoms = _symptoms([latest])
    if not (latest_labs or latest_symptoms or _ASKS_AXES.search(str(latest or ''))):
        return AxisAssessment()

    texts = [*recent, latest]
    labs = _extract_labs(texts)
    findings: Dict[int, AxisFinding] = {}
    by_key = {lab.key: lab for lab in _LABS}
    for key, (value, unit) in labs.items():
        lab = by_key[key]
        evidence = _lab_text(lab, value, unit)
        if unit.startswith('mmol'):
            _add(findings, lab.axis, evidence, 'SUPPORTING')
            continue
        marker, note = _lab_marker(key, value)
        if note:
            evidence = f"{evidence} ({note})"
        if marker:
            _add_marker(findings, marker, evidence)
        elif key in ('tg', 'hdl', 'ldl'):
            _add(findings, lab.axis, evidence, 'SUPPORTING')
        else:
            _add(findings, lab.axis, evidence, 'DIRECT_SCORING')

    usable = lambda key: key in labs and not labs[key][1].startswith('mmol')
    if usable('tg') and usable('hdl') and labs['hdl'][0] > 0:
        ratio = labs['tg'][0] / labs['hdl'][0]
        evidence = f"TG/HDL {ratio:.1f} ({'สูงกว่าเกณฑ์ 2.5' if ratio > 2.5 else 'อยู่ในเกณฑ์'})"
        if ratio > 2.5:
            _add_marker(findings, 'tg_hdl_high', evidence)
        else:
            _add(findings, 6, evidence, 'DIRECT_SCORING')

    for key in _symptoms(texts):
        _add_marker(findings, key, _SYMPTOM_LABELS[key])

    for item in findings.values():
        item.missing = [label for label, lab_key in _MISSING.get(item.axis, ()) if not (lab_key and lab_key in labs)]
    # เรียงตามเลขแกน เพราะยังไม่มีกฎอนุมัติสำหรับจัดอันดับความรุนแรง
    return AxisAssessment([findings[axis] for axis in sorted(findings)],
                          has_insulin_data=bool({'insulin', 'homair'} & set(labs)),
                          nonspecific_only=not labs and _symptoms(texts) == ['symptom_fatigue'])
