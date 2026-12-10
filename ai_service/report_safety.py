# -*- coding: utf-8 -*-
"""
ตัวกรองฉบับคนไข้ของ Precision Report (ใช้ทั้งใน ai_service และ Django)

- ห้ามมีชื่อผลิตภัณฑ์/ตำรับของคลินิกในฉบับคนไข้ (การเลือกผลิตภัณฑ์เป็นของแพทย์ และยังไม่มีหลักฐานประสิทธิผล)
  รายชื่อมาจากตาราง "42 หมวดผลิตภัณฑ์ต้นฉบับ" ในคลังความรู้ของคลินิก
- ประโยคที่พูดถึงผลิตภัณฑ์แล้วต่อด้วย "เพื่อลด/ช่วยปรับ ..." ถือเป็นการอ้างสรรพคุณ ตัดส่วนอ้างผลออก
"""
import csv
import re
from functools import lru_cache
from pathlib import Path
from typing import List

KNOWLEDGE_DIR = Path(__file__).resolve().parent / "cdss" / "knowledge" / "data"
PRODUCT_PLACEHOLDER = "ผลิตภัณฑ์ของคลินิกตามที่แพทย์พิจารณา"
_TOKEN = "⁣PRODUCT⁣"  # ตัวคั่นชั่วคราวระหว่างแทนชื่อ

# คำทั่วไปที่ปนอยู่ในตารางผลิตภัณฑ์ แต่ใช้ในฉบับคนไข้ได้ตามปกติ
_GENERIC = {
    "beta", "vitamin", "vitamin c", "vitamin d", "zinc", "iron", "omega", "omega 3", "probiotic", "probiotics",
    "fiber", "protein", "collagen", "nac", "pr", "im", "no", "plus",
    # คำทั่วไป/ศัพท์แพทย์ที่ชนกับชื่อในตาราง (เช่น IL-6, focus)
    "il", "kd", "focus", "diuretic", "cathartic", "blood nourishing", "nourishing blood",
    "อาหารอื่นๆ", "น้ำสลัด", "สบู่", "น้ำมะขาม", "ยาสีฟันน้ำยาบ้วนปาก",
}


@lru_cache(maxsize=1)
def product_names() -> List[str]:
    """ชื่อผลิตภัณฑ์ทั้งหมดจากตารางหมวดผลิตภัณฑ์ (ยาวก่อนสั้น เพื่อแทนชื่อเต็มก่อน)"""
    names = set()
    for path in KNOWLEDGE_DIR.glob("*หมวดผลิตภัณฑ์ต้นฉบับ.csv"):
        with open(path, encoding="utf-8") as fh:
            for row in csv.reader(fh):
                if len(row) < 3 or not re.match(r"^\s*\d+\.", row[0] or ""):
                    continue
                for line in (row[2] or "").splitlines():
                    for part in re.split(r"[,/]|\s{2,}", line):
                        part = part.strip(" .-•()").strip()
                        if not part:
                            continue
                        # บรรทัดที่เป็นชื่อหลายตัวคั่นด้วยช่องว่าง เช่น "KS KERRA minoza im6"
                        tokens = part.split()
                        latin = all(re.fullmatch(r"[A-Za-z][A-Za-z0-9.+\-]*", t) for t in tokens)
                        candidates = [part]
                        if latin and len(tokens) > 2:
                            candidates = tokens
                        for c in candidates:
                            c = c.strip()
                            if len(c) >= 2 and c.lower() not in _GENERIC:
                                names.add(c)
    return sorted(names, key=lambda n: (-len(n), n.lower()))


@lru_cache(maxsize=1)
def _product_regex():
    names = product_names()
    if not names:
        return None
    parts = []
    for n in names:
        if re.match(r"[A-Za-z0-9]", n):
            # "hepa1" ต้องจับ "Hepa-1", "Hepa 1", "HEPA_1" ด้วย: ยอมให้มีตัวคั่นตรงรอยต่อตัวอักษร-ตัวเลข
            pieces = re.split(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", n)
            esc = r"[\s\-_]?".join(re.escape(p).replace(r"\ ", r"\s+") for p in pieces)
        else:
            esc = re.escape(n).replace(r"\ ", r"\s+")
        if re.match(r"[A-Za-z0-9]", n):
            parts.append(rf"(?<![A-Za-z0-9]){esc}(?![A-Za-z0-9])")
        else:
            parts.append(esc)
    return re.compile("|".join(parts), re.IGNORECASE)


_CLAIM_AFTER_PRODUCT = re.compile(
    r"\s*(?:,\s*)?(?:ซึ่ง)?(?:จะ|อาจ|สามารถ)?\s*(?:เพื่อ(?:ช่วย)?|ช่วย|มีส่วนช่วย)\s*(?:ใน)?(?:การ)?\s*"
    r"(?:ลด|ปรับ|รักษา|ป้องกัน|ฟื้นฟู|เพิ่ม|บรรเทา|ควบคุม|เสริม|บำรุง|กระตุ้น|ซ่อมแซม|ล้าง|ขับ|จัดการ|ดูแล)"
    r"[^\n]*?(?=(?:\s+(?:ครับ|ค่ะ|นะครับ|นะคะ)\b)|ครับ|ค่ะ|[.!]|\n|$)"
)


# "ใช้ตำรับของคลินิกแทนการใช้ยาเดิมทั้งหมด" = อ้างว่าผลิตภัณฑ์ทดแทนยา (แพทย์ห้าม): ตัดวลี "แทน...ยา..." ออก
_PRODUCT_MENTION_RX = re.compile(r"ผลิตภัณฑ์|สมุนไพร|ตำรับ")
_REPLACES_DRUGS = re.compile(r"\s*(?:เพื่อ)?(?:ใช้)?(?:ทด)?แทน(?:การ(?:ใช้|รับประทาน|ทาน))?ยา(?:แผนปัจจุบัน)?(?:เดิม)?(?:ทั้งหมด)?")


def strip_products(text: str) -> str:
    """แทนชื่อผลิตภัณฑ์ด้วยข้อความกลาง รวมรายการชื่อหลายตัวเป็นข้อความเดียว และตัดคำอ้างผลที่ตามหลัง"""
    if not text:
        return text or ""
    text = "\n".join(_REPLACES_DRUGS.sub("", ln) if _PRODUCT_MENTION_RX.search(ln) else ln
                     for ln in text.split("\n"))
    rx = _product_regex()
    if rx is None or not rx.search(text):
        return text
    out = rx.sub(_TOKEN, text)
    # "KS, Kerra และ Minoza" -> ตัวเดียว
    out = re.sub(rf"{_TOKEN}(?:\s*(?:,|และ|หรือ|กับ|/|&|\+)\s*{_TOKEN})+", _TOKEN, out)
    # "(เช่น KS)" / "(KS)" -> ตัดวงเล็บทิ้ง เหลือคำบรรยายก่อนหน้า
    out = re.sub(rf"\s*\(\s*(?:เช่น|ได้แก่|คือ)?\s*{_TOKEN}\s*\)", "", out)
    # ประโยคที่มีผลิตภัณฑ์: ตัดส่วน "เพื่อลด/ช่วยปรับ ..." ที่ตามหลัง
    lines = []
    for line in out.split("\n"):
        if _TOKEN in line or "สมุนไพร" in line or "ตำรับ" in line or "ผลิตภัณฑ์" in line:
            line = _CLAIM_AFTER_PRODUCT.sub("", line)
            line = _REPLACES_DRUGS.sub("", line)
        lines.append(line)
    out = "\n".join(lines)
    out = re.sub(rf"(?:เช่น|ได้แก่)\s*{_TOKEN}", PRODUCT_PLACEHOLDER, out)
    out = out.replace(_TOKEN, PRODUCT_PLACEHOLDER)
    # "ผลิตภัณฑ์ตามที่แพทย์พิจารณา <ข้อความกลาง>" (AI เขียนข้อความกลางเองแล้วตามด้วยชื่อ) -> ข้อความกลางครั้งเดียว
    out = re.sub(rf"ผลิตภัณฑ์(?:ของคลินิก)?ตามที่แพทย์พิจารณา(?!\S)\s*{re.escape(PRODUCT_PLACEHOLDER)}", PRODUCT_PLACEHOLDER, out)
    out = re.sub(rf"({re.escape(PRODUCT_PLACEHOLDER)})(\s*{re.escape(PRODUCT_PLACEHOLDER)})+", r"\1", out)
    # "<ข้อความกลาง>อย่างต่อเนื่อง, <ข้อความกลาง> และ ..." -> ตัดตัวซ้ำในวลีเดียวกัน
    out = re.sub(rf"({re.escape(PRODUCT_PLACEHOLDER)}[^\n,]{{0,40}}?)\s*(?:,|และ|หรือ)\s*{re.escape(PRODUCT_PLACEHOLDER)}",
                 r"\1", out)
    # "ตำรับสมุนไพรที่ชื่อว่า <ข้อความกลาง>" -> "<ข้อความกลาง>"
    out = re.sub(rf"(?:ตำรับ|ผลิตภัณฑ์)?(?:สมุนไพร)?\s*(?:ที่)?(?:ชื่อว่า|มีชื่อว่า|ชื่อ)\s*{re.escape(PRODUCT_PLACEHOLDER)}",
                 PRODUCT_PLACEHOLDER, out)
    # "ซึ่งประกอบด้วยตำรับ <ข้อความกลาง>" ซ้ำความ ตัดให้เหลือข้อความกลางครั้งเดียว
    out = re.sub(rf"\s*ซึ่ง(?:ประกอบ)?ด้วย(?:ตำรับ|ผลิตภัณฑ์)?\s*{re.escape(PRODUCT_PLACEHOLDER)}", "", out)
    return re.sub(r"[ \t]{2,}", " ", out).strip()


_PRODUCT_MENTION = re.compile(r"ผลิตภัณฑ์|สมุนไพร|ตำรับ")  # "งดอาหารเสริมไอโอดีน" ไม่นับ


def plan_mentions_products(plan_text: str) -> bool:
    """แผนของแพทย์พูดถึงผลิตภัณฑ์/สมุนไพร/ตำรับหรือไม่ (ถ้าไม่ ฉบับคนไข้ห้ามพูดถึงผลิตภัณฑ์เลย)"""
    if not plan_text:
        return False
    rx = _product_regex()
    return bool(_PRODUCT_MENTION.search(plan_text) or (rx is not None and rx.search(plan_text)))


def drop_product_mentions(text: str) -> str:
    """ลบช่วงข้อความ (คั่นด้วยช่องว่างแบบภาษาไทย) ที่พูดถึงผลิตภัณฑ์ของคลินิก ใช้เมื่อแผนไม่มีผลิตภัณฑ์แต่ AI แต่งใส่มาเอง"""
    if not text or PRODUCT_PLACEHOLDER not in text:
        return text or ""
    lines = []
    for line in text.split("\n"):
        if PRODUCT_PLACEHOLDER in line:
            # ชื่ออังกฤษมีช่องว่างคั่นในประโยคไทย: ต่อกลับเป็นช่วงเดียวก่อน แล้วตัดทั้งช่วง
            line = re.sub(rf"[ \t]*{re.escape(PRODUCT_PLACEHOLDER)}[ \t]*", PRODUCT_PLACEHOLDER, line)
            chunks = [c for c in re.split(r"[ \t]+", line) if PRODUCT_PLACEHOLDER not in c]
            line = " ".join(chunks)
            if not line.strip(" -•"):
                continue
        lines.append(line)
    return "\n".join(lines).strip()


# อาการเตือนที่ AI จับคู่ผิดสาเหตุ: (อาการ, สาเหตุที่ผิด, ประโยคมาตรฐานแทนทั้งบรรทัด)
_REDFLAG_MIXUPS = [
    (
        # "อุจจาระดำ" "อุจจาระเป็นสีดำ" "ถ่ายออกมาเป็นสีดำ" "ถ่ายดำ" melena/tarry stool
        re.compile(r"(?:อุจจาระ|ถ่าย)[^\n]{0,15}?ดำ|melena|tarry", re.IGNORECASE),
        re.compile(r"น้ำตาล[^\n]{0,20}?(?:ต่ำ|ลดลง|ตก)|hypoglyc", re.IGNORECASE),
        ["ถ่ายอุจจาระสีดำเหนียวคล้ายยางมะตอย หรืออาเจียนเป็นเลือด อาจเป็นสัญญาณของเลือดออกในทางเดินอาหาร ควรมาพบแพทย์ทันที",
         "ใจสั่น เหงื่อแตก หน้ามืด หรือสับสน อาจเป็นสัญญาณของน้ำตาลในเลือดต่ำ ให้ตรวจน้ำตาลปลายนิ้วและมาพบแพทย์"],
    ),
]


def fix_redflag_mixups(text: str) -> str:
    """แทนบรรทัดที่ผูกอาการเตือนกับสาเหตุผิด (เช่น อุจจาระดำ = น้ำตาลต่ำ) ด้วยประโยคมาตรฐาน คงเครื่องหมายหัวข้อเดิม"""
    if not text:
        return text or ""
    lines = []
    for line in text.split("\n"):
        for symptom, wrong_cause, standard in _REDFLAG_MIXUPS:
            if symptom.search(line) and wrong_cause.search(line):
                # แยกเป็นสองข้อ: อาการแต่ละกลุ่มพร้อมความหมายที่ถูกต้อง
                bullet = re.match(r"^\s*(?:[-•*]|\d+[.)])\s*", line)
                prefix = bullet.group(0) if bullet else "- "
                lines.extend(prefix + s for s in standard)
                break
        else:
            lines.append(line)
    return "\n".join(lines)


_TH_MONTH = (r"(?:มกราคม|กุมภาพันธ์|มีนาคม|เมษายน|พฤษภาคม|มิถุนายน|กรกฎาคม|สิงหาคม|กันยายน|ตุลาคม|พฤศจิกายน|ธันวาคม|"
             r"ม\.ค\.|ก\.พ\.|มี\.ค\.|เม\.ย\.|พ\.ค\.|มิ\.ย\.|ก\.ค\.|ส\.ค\.|ก\.ย\.|ต\.ค\.|พ\.ย\.|ธ\.ค\.)")
_DATE_RX = re.compile(rf"(\d{{1,2}})\s*{_TH_MONTH}|\d{{1,2}}/\d{{1,2}}(?:/\d{{2,4}})?")
FOLLOWUP_PLACEHOLDER = "นัดติดตามครั้งถัดไปตามวันที่แพทย์กำหนด"
# บรรทัดที่พูดถึงการนัด/ติดตามครั้งหน้า (AI ใช้หลายถ้อยคำ: "นัด", "ติดตามผลครั้งถัดไป", "พบแพทย์ครั้งหน้า")
_FOLLOWUP_RX = re.compile(r"นัด|ครั้ง(?:ถัด|หน้า)|follow[\s-]?up", re.IGNORECASE)


def drop_unsupported_followup_dates(text: str, plan_text: str) -> str:
    """บรรทัดที่พูดถึงนัดพร้อมวันที่ซึ่งไม่มีใน SOAP Plan (AI เดาวันนัด) แทนด้วยข้อความกลาง"""
    if not text:
        return text or ""
    plan = plan_text or ""
    lines = []
    for line in text.split("\n"):
        if _FOLLOWUP_RX.search(line):
            dates = [m.group(0) for m in _DATE_RX.finditer(line)]
            if any(re.sub(r"\s+", "", d) not in re.sub(r"\s+", "", plan) for d in dates):
                bullet = re.match(r"^\s*(?:[-•*]|\d+[.)])\s*", line)
                line = (bullet.group(0) if bullet else "") + FOLLOWUP_PLACEHOLDER
        lines.append(line)
    return "\n".join(lines)


# ตัวเลขที่ AI เขียนได้โดยไม่ต้องมีในข้อมูลคนไข้: เกณฑ์มาตรฐานที่อยู่ในคำสั่ง (CGM, ความดัน, BMI เอเชีย, remission)
_ALLOWED_NUMBERS = {
    "70", "180", "140", "135", "85", "130", "80", "100", "60", "39", "12", "14", "24", "48", "72",
    "18.5", "22.9", "23", "24.9", "25", "6.5", "5.7", "126", "200", "250",
}
_NUM_RX = re.compile(r"(?<![A-Za-z_\d.])\d+(?:\.\d+)?")
UNGROUNDED_MARK = " [ตัวเลขนี้ไม่พบในข้อมูลคนไข้ — แพทย์ตรวจสอบ]"


def _numbers(text: str) -> set:
    out = set()
    for m in _NUM_RX.finditer(text or ""):
        n = m.group(0)
        out.add(n)
        if "." in n:
            out.add(n.rstrip("0").rstrip("."))
    return out


def ungrounded_numbers(line: str, source_numbers: set) -> List[str]:
    """ตัวเลขในบรรทัดที่ไม่มีในข้อมูลคนไข้และไม่ใช่เกณฑ์มาตรฐาน (ข้ามจำนวนเต็ม ≤10 ที่ใช้นับ และรหัส AXIS_x / IL-x)"""
    bad = []
    for m in _NUM_RX.finditer(line or ""):
        n = m.group(0)
        before = line[max(0, m.start() - 5):m.start()]
        if before.upper().endswith("AXIS_") or re.search(r"[A-Za-z]-$", before):  # AXIS_12, IL-17, CD-4
            continue
        if "." not in n and int(n) <= 10:  # เลขนับ เช่น 2 ครั้ง 7 วัน; ทศนิยม (HbA1c 7.9, K 3.2) ตรวจทุกตัว
            continue
        if n in source_numbers or n.rstrip("0").rstrip(".") in source_numbers or n in _ALLOWED_NUMBERS:
            continue
        bad.append(n)
    return bad


def ground_numbers(text: str, source_text: str, drop: bool) -> (str, int):
    """ตรวจตัวเลขทุกบรรทัดกับข้อมูลคนไข้: drop=True (ฉบับคนไข้) ลบบรรทัดที่มีตัวเลขแต่งเอง,
    drop=False (ฉบับแพทย์) คงไว้แต่ติดป้ายให้แพทย์ตรวจ คืน (ข้อความ, จำนวนบรรทัดที่พบ)"""
    if not text:
        return text or "", 0
    src = _numbers(source_text)
    lines, flagged = [], 0
    for line in text.split("\n"):
        if ungrounded_numbers(line, src):
            flagged += 1
            if drop:
                continue
            line = line.rstrip() + UNGROUNDED_MARK
        lines.append(line)
    return "\n".join(lines), flagged


FACT_CHECK_MARK = " [ผู้ตรวจทาน AI พบว่าอาจไม่ตรงข้อมูล: {reason} — แพทย์ตรวจสอบ]"
FACT_CHECK_MAX_FIXES = 8  # กันผู้ตรวจทานลบเนื้อหามากผิดปกติ


def apply_fact_check(chapters: List[dict], issues: List[dict], drop: bool):
    """แก้ประโยคที่ผู้ตรวจทานชี้ว่าผิด: drop=True (ฉบับคนไข้) ลบประโยคนั้น, drop=False (ฉบับแพทย์) ติดป้ายเหตุผล
    ใช้เฉพาะประโยคที่พบตรงตัวในเนื้อหา (ยาว ≥ 15 ตัวอักษร) คืน (บทที่แก้แล้ว, จำนวนที่แก้)"""
    fixed = 0
    out = [dict(c) for c in chapters]
    for issue in issues[:FACT_CHECK_MAX_FIXES]:
        sentence = (issue.get("sentence") or "").strip().strip("-• ").strip()
        if len(sentence) < 15:
            continue
        reason = re.sub(r"\s+", " ", str(issue.get("reason") or "ไม่ระบุ")).strip()[:120]
        for c in out:
            if sentence not in c["content"]:
                continue
            if drop:
                lines = []
                for line in c["content"].split("\n"):
                    if sentence in line:
                        line = line.replace(sentence, "").strip()
                        if not line.strip("-• ").strip():
                            continue
                    lines.append(line)
                c["content"] = "\n".join(lines)
            else:
                c["content"] = c["content"].replace(sentence, sentence + FACT_CHECK_MARK.format(reason=reason), 1)
            fixed += 1
            break
    return out, fixed


@lru_cache(maxsize=1)
def _axis_name_regex():
    """ชื่อแกนภาษาอังกฤษทั้ง 39 แกน (ฉบับคนไข้ห้ามมี) ยาวก่อนสั้น"""
    from .axis_registry import canonical_name
    names = sorted({canonical_name(i) for i in range(1, 40)}, key=len, reverse=True)
    # AI เขียนขีดได้หลายแบบ ("Thyroid-Adrenal-Growth" แทน "Thyroid–Adrenal–Growth") และเว้นวรรคต่างกัน
    parts = []
    for n in names:
        esc = re.escape(n)
        esc = re.sub(r"(?:\\\s|\\-|–|—)+", r"[\\s\\-–—]+", esc)
        parts.append(esc)
    return re.compile("|".join(parts), re.IGNORECASE)


def strip_axis_names(text: str) -> str:
    """ลบชื่อแกนภาษาอังกฤษออกจากฉบับคนไข้ ทั้งแบบในวงเล็บ "(Muscle Protein Turnover)" และแบบลอย ๆ"""
    if not text:
        return text or ""
    rx = _axis_name_regex()
    out = re.sub(r"\s*\(\s*(?:" + rx.pattern + r")\s*\)", "", text, flags=re.IGNORECASE)
    out = rx.sub("", out)
    out = re.sub(r"\(\s*\)", "", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out


_PRODUCT_WORD = re.compile("ผลิตภัณฑ์|ตำรับ|สมุนไพร")
_CAUSAL_WORD = re.compile("เกิดจาก|เป็นผลจาก|ผลจาก|ส่งผลให้|ทำให้|ช่วยให้|ช่วยลด|ช่วยฟื้นฟู|ช่วยรักษา|ช่วยปรับ")


def drop_product_causal_claims(text: str) -> str:
    """ฉบับคนไข้: ตัดวลีที่โยงผลิตภัณฑ์/ตำรับกับผลการรักษา เช่น "การฟื้นตัวนี้เกิดจาก...การใช้ผลิตภัณฑ์ของคลินิก"
    ตัดตั้งแต่ช่วงข้อความแรกที่มีคำโยงเหตุหรือคำผลิตภัณฑ์ไปจนจบบรรทัด (ช่วงข้อความคั่นด้วยช่องว่างแบบภาษาไทย)"""
    if not text:
        return text or ""
    lines = []
    for line in text.split("\n"):
        if _PRODUCT_WORD.search(line) and _CAUSAL_WORD.search(line):
            chunks = line.split(" ")
            ci = next((i for i, c in enumerate(chunks) if _CAUSAL_WORD.search(c)), None)
            pi = next((i for i, c in enumerate(chunks) if _PRODUCT_WORD.search(c)), None)
            if ci is not None and pi is not None and abs(ci - pi) <= 6:
                line = " ".join(chunks[:min(ci, pi)]).rstrip(" ,")
                if not line.strip("-• "):
                    continue
        lines.append(line)
    return "\n".join(lines)
