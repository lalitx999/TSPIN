"""
ตัวตรวจอาการฉุกเฉิน (red flag) ชุดเดียวของทั้งระบบ: เว็บ พอร์ทัลคนไข้ และ LINE

- ทำงานด้วยกฎตายตัว ไม่เรียก LLM จึงตอบได้ทันทีแม้ AI ล่ม
- ข้อความตอบเป็นข้อความคงที่ แพทย์ตรวจและแก้ได้ที่ RULES ในไฟล์นี้
- ถ้าไม่แน่ใจให้เตือนไว้ก่อน: การเตือนเกินดีกว่าพลาดเคสฉุกเฉิน

สถานะเนื้อหา: ฉบับร่าง รอแพทย์ผู้รับผิดชอบอนุมัติ
"""

import re
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

CONTENT_STATUS = "draft-pending-physician-approval"
RECENT_MESSAGE_LIMIT = 5

# คำปฏิเสธต้องติดกับคำอาการเท่านั้น ประโยคอย่าง "นอนไม่หลับ แน่นหน้าอก" จึงยังเป็นฉุกเฉิน
_NEGATIONS = ('ไม่มีอาการ', 'ไม่ได้มีอาการ', 'ไม่เคยมี', 'ไม่เคย', 'ไม่มี', 'ปฏิเสธอาการ', 'ปฏิเสธ', 'ไม่')
_STANDALONE_SEIZURE = re.compile(r'(?:^|\s)ชัก(?:\s|$)')


@dataclass(frozen=True)
class Rule:
    rule_id: str
    title: str
    cause: str
    risk: str
    while_waiting: str
    terms: Tuple[str, ...] = ()
    # อาการสองกลุ่มที่เกิดร่วมกันจึงถือว่าฉุกเฉิน อาจมาคนละข้อความในบทสนทนาเดียวกันได้
    combos: Tuple[Tuple[Tuple[str, ...], Tuple[str, ...]], ...] = ()


@dataclass(frozen=True)
class RedFlagHit:
    rule: Rule
    terms: Tuple[str, ...]
    rule_ids: Tuple[str, ...]

    @property
    def rule_id(self) -> str:
        return self.rule.rule_id


# เรียงตามลำดับที่ต้องบอกก่อน ถ้าเข้าหลายกฎจะใช้ข้อความของกฎแรก
RULES: Tuple[Rule, ...] = (
    Rule(
        'unresponsive', 'หมดสติหรือไม่หายใจ',
        'ภาวะหัวใจหยุดเต้น ระบบหายใจล้มเหลว หรือความผิดปกติรุนแรงของสมอง',
        'สมองและอวัยวะสำคัญอาจเสียหายถาวรหรือเสียชีวิตได้ภายในไม่กี่นาที',
        'ถ้าไม่ตอบสนองและไม่หายใจ ให้กดหน้าอกตามคำแนะนำของเจ้าหน้าที่ 1669 ถ้ายังหายใจให้นอนตะแคง และห้ามป้อนอาหารหรือน้ำ',
        terms=('หมดสติ', 'ไม่รู้สึกตัว', 'ไม่ตอบสนอง', 'ไม่หายใจ', 'หัวใจหยุดเต้น'),
    ),
    Rule(
        'cardiac', 'อาจเป็นภาวะหัวใจเฉียบพลัน',
        'กล้ามเนื้อหัวใจขาดเลือดเฉียบพลัน',
        'อาจทำให้หัวใจเต้นผิดจังหวะรุนแรง หัวใจหยุดเต้น หรือเสียชีวิตได้',
        'นั่งพัก ไม่ออกแรง และไม่ควรขับรถไปเอง',
        terms=('แน่นหน้าอก', 'เจ็บหน้าอก', 'ปวดหน้าอก', 'แน่นอก', 'เจ็บอก'),
        combos=((
            ('ร้าวแขน', 'ร้าวไปแขน', 'ร้าวไปที่แขน', 'ร้าวกราม', 'ร้าวไปกราม', 'ร้าวไปที่กราม'),
            ('เหงื่อแตก', 'เหงื่อออกมาก', 'เหงื่อท่วม', 'ใจสั่น', 'หน้ามืด', 'คลื่นไส้'),
        ),),
    ),
    Rule(
        'stroke', 'อาจเป็นโรคหลอดเลือดสมอง',
        'โรคหลอดเลือดสมองตีบ แตก หรือเลือดออกในสมอง',
        'เนื้อสมองอาจตายเพิ่มทุกนาที ทำให้อัมพาต พูดไม่ได้ หรือเสียชีวิต',
        'จดเวลาที่เริ่มมีอาการ ไม่ขับรถไปเอง และงดอาหาร น้ำ และยาทุกชนิดจนกว่าจะพบแพทย์',
        terms=('ปากเบี้ยว', 'หน้าเบี้ยว', 'พูดไม่ชัด', 'พูดไม่ได้', 'ลิ้นแข็ง', 'แขนขาอ่อนแรง', 'แขนอ่อนแรง',
               'ขาอ่อนแรง', 'อ่อนแรงครึ่งซีก', 'ชาครึ่งซีก', 'ปวดหัวรุนแรงที่สุด', 'ปวดหัวรุนแรงทันที',
               'ปวดศีรษะรุนแรงที่สุด', 'ปวดศีรษะรุนแรงทันที'),
    ),
    Rule(
        'seizure', 'อาการชัก',
        'ความผิดปกติเฉียบพลันของสมอง น้ำตาลในเลือดผิดปกติ หรือการติดเชื้อในสมอง',
        'ถ้าชักนานหรือชักซ้ำ สมองอาจขาดออกซิเจนและเป็นอันตรายถึงชีวิต',
        'จัดให้นอนตะแคงในที่ปลอดภัย ห้ามเอาสิ่งของใส่ปาก และจับเวลาที่ชัก',
        terms=('ชักเกร็ง', 'ชักกระตุก', 'อาการชัก', 'กำลังชัก', 'ชักไม่หยุด', 'ลูกชัก'),
    ),
    Rule(
        'breathing', 'หายใจลำบากรุนแรง',
        'หอบหืดกำเริบรุนแรง หัวใจล้มเหลวเฉียบพลัน ลิ่มเลือดอุดปอด หรือการหายใจล้มเหลว',
        'ร่างกายอาจขาดออกซิเจนและหยุดหายใจได้',
        'นั่งตัวตรง คลายเสื้อผ้าให้หลวม และไม่ออกแรง',
        terms=('หายใจไม่ออก', 'หายใจลำบาก', 'หายใจไม่ทัน', 'หอบเหนื่อยมาก', 'ปากเขียว', 'ริมฝีปากเขียว'),
    ),
    Rule(
        'anaphylaxis', 'อาจแพ้รุนแรง',
        'ภาวะแพ้รุนแรงทั้งร่างกาย (anaphylaxis)',
        'ทางเดินหายใจอาจบวมปิด ความดันตก และเสียชีวิตได้อย่างรวดเร็ว',
        'หยุดสิ่งที่สงสัยว่าแพ้ทันที ถ้ามีปากกาอะดรีนาลีนที่แพทย์สั่งไว้ให้ใช้ตามที่แพทย์สั่ง',
        terms=('แพ้ยารุนแรง', 'แพ้รุนแรง', 'ลิ้นบวม', 'ปากบวม'),
        combos=((
            ('แพ้', 'ผื่น', 'ลมพิษ'),
            ('แน่นคอ', 'หายใจติดขัด', 'หน้ามืด', 'เป็นลม'),
        ),),
    ),
    Rule(
        'bleeding', 'เลือดออกรุนแรง',
        'เลือดออกในทางเดินอาหารหรือทางเดินหายใจ',
        'อาจเสียเลือดมากจนช็อกและเป็นอันตรายถึงชีวิต',
        'งดอาหารและน้ำ ถ้ามีแผลให้กดห้ามเลือดไว้ และเก็บข้อมูลยาที่ใช้อยู่ไปด้วย',
        terms=('ไอเป็นเลือด', 'อาเจียนเป็นเลือด', 'อ้วกเป็นเลือด', 'ถ่ายเป็นเลือด', 'ถ่ายดำ', 'อุจจาระดำ',
               'เลือดออกไม่หยุด'),
    ),
    Rule(
        'self_harm', 'ความปลอดภัยของคุณสำคัญที่สุด',
        '', '',
        'ถ้าเป็นไปได้ อยู่กับคนที่ไว้ใจและเอาสิ่งที่อาจทำร้ายตัวเองออกห่าง คุยกับสายด่วนสุขภาพจิต 1323 ได้ตลอด 24 ชั่วโมง',
        terms=('ฆ่าตัวตาย', 'อยากตาย', 'ไม่อยากมีชีวิต', 'ทำร้ายตัวเอง', 'จบชีวิต'),
    ),
    Rule(
        'poisoning', 'อาจได้รับยาเกินขนาดหรือสารพิษ',
        'ภาวะได้รับยาเกินขนาดหรือสารพิษ',
        'อาจทำลายตับ ไต สมอง หรือระบบหายใจ แม้ตอนนี้ยังไม่มีอาการ',
        'เก็บขวดหรือซองยาไปด้วย และห้ามทำให้อาเจียนเอง',
        terms=('กินยาเกินขนาด', 'กินยาเกิน', 'กินยาฆ่าแมลง', 'ดื่มยาฆ่าแมลง', 'กินยาฆ่าหญ้า', 'ดื่มยาฆ่าหญ้า',
               'กินสารพิษ'),
    ),
    Rule(
        'general', 'อาจเป็นภาวะฉุกเฉิน',
        'ภาวะเจ็บป่วยฉุกเฉิน',
        'อาจเป็นอันตรายหากรอดูอาการ',
        'อย่าอยู่คนเดียว และไม่ควรขับรถไปเอง',
        terms=('ฉุกเฉิน',),
    ),
)


def _pattern(term: str) -> 're.Pattern[str]':
    # คนไทยอาจเว้นวรรคกลางคำ เช่น "แน่น หน้าอก"
    return re.compile(r'\s*'.join(re.escape(ch) for ch in term))


_PATTERNS = {term: _pattern(term) for rule in RULES for term in rule.terms}
_PATTERNS.update({
    term: _pattern(term)
    for rule in RULES for pair in rule.combos for group in pair for term in group
})


def _normalize(text: str) -> str:
    return re.sub(r'[​-‍﻿]', '', str(text or '')).lower().strip()


def _is_negated(text: str, start: int, end: int) -> bool:
    before = text[max(0, start - 16):start]
    if before.endswith('ไม่หาย'):
        return False
    if before.endswith('หาย') and text[end:end + 8].lstrip().startswith('แล้ว'):
        return True
    return before.endswith(_NEGATIONS)


def _found(text: str, terms: Iterable[str]) -> List[str]:
    hits = []
    for term in terms:
        for match in _PATTERNS[term].finditer(text):
            if not _is_negated(text, match.start(), match.end()):
                hits.append(term)
                break
    return hits


def _rule_hits(rule: Rule, latest: str, recent_blob: str) -> List[str]:
    hits = _found(latest, rule.terms)
    if rule.rule_id == 'seizure' and _STANDALONE_SEIZURE.search(latest):
        hits.append('ชัก')
    for first, second in rule.combos:
        latest_first, latest_second = _found(latest, first), _found(latest, second)
        # ต้องมีอาการใหม่ในข้อความล่าสุด ไม่อย่างนั้นทุกข้อความหลังจากนี้จะถูกเตือนซ้ำตลอด
        if not (latest_first or latest_second):
            continue
        pool = f"{recent_blob}\n{latest}"
        all_first, all_second = _found(pool, first), _found(pool, second)
        if all_first and all_second:
            hits.extend(all_first + all_second)
    return list(dict.fromkeys(hits))


def detect(text: str, recent: Sequence[str] = ()) -> Optional[RedFlagHit]:
    """ตรวจข้อความล่าสุด โดยใช้ข้อความก่อนหน้าของผู้ป่วยเฉพาะกฎที่ต้องดูอาการร่วมกัน"""
    latest = _normalize(text)
    if not latest:
        return None
    recent_blob = "\n".join(_normalize(item) for item in list(recent)[-RECENT_MESSAGE_LIMIT:])
    matched = [(rule, _rule_hits(rule, latest, recent_blob)) for rule in RULES]
    matched = [(rule, terms) for rule, terms in matched if terms]
    if not matched:
        return None
    all_terms = tuple(dict.fromkeys(term for _, terms in matched for term in terms))
    return RedFlagHit(rule=matched[0][0], terms=all_terms, rule_ids=tuple(rule.rule_id for rule, _ in matched))


def message(hit: RedFlagHit, staff_alerted: bool = False) -> str:
    """ข้อความแรกต้องบอกให้โทร 1669 เสมอ ตามด้วยโรคที่อาจเกี่ยวข้อง ความเสี่ยง และสิ่งที่ทำระหว่างรอ"""
    rule = hit.rule
    if rule.rule_id == 'self_harm':
        lines = [
            'ถ้าตอนนี้คุณเสี่ยงอันตราย หรือทำร้ายตัวเองไปแล้ว โทร 1669 ทันทีค่ะ',
            'สิ่งที่คุณกำลังเจอฟังดูหนักมาก คุณไม่ต้องผ่านเรื่องนี้คนเดียวนะคะ',
            rule.while_waiting,
        ]
    else:
        lines = [
            'โทร 1669 ทันทีค่ะ',
            f'อาการนี้อาจเกี่ยวข้องกับ{rule.cause} ซึ่ง{rule.risk} ต้องให้แพทย์ตรวจยืนยันโดยเร็ว',
            f'ระหว่างรอ: {rule.while_waiting}',
        ]
    if staff_alerted:
        lines.append('เรื่องนี้เข้าคิวด่วนของทีมแพทย์แล้ว แต่กรุณาอย่ารอการติดต่อกลับ')
    return "\n\n".join(lines)
