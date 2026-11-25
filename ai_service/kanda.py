"""
"กานดา" ผู้ช่วย AI ของ TSPI: ชื่อ กติกาการระบุโรค และคำปิดท้ายที่แพทย์กำหนด

กานดาบอกโรคหรือภาวะที่ "อาจเกี่ยวข้อง" ได้ แต่ไม่ฟันธง ไม่แนะนำยา และให้แพทย์เป็นผู้วินิจฉัยขั้นสุดท้าย
คำปิดท้ายเป็นข้อความคงที่ ไม่ให้ LLM แต่งเอง และถูกตัดออกก่อนส่งประวัติแชทให้ LLM เพราะอาจมีชื่อคนไข้
"""

import re
from typing import Optional

AI_NAME = "กานดา"
# ใช้ชื่อภาษาไทยไปก่อน ชื่อภาษาอังกฤษในฟีดแบ็ก ("I ergis health polyclinic") น่าจะสะกดผิด รอแพทย์ยืนยัน
CLINIC_NAME = "ศูนย์สุขภาพ ดร.ภัทร์"
CARE_TOKEN = "[CARE_OPTIONS]"
CARE_MARKER = "ท่านสามารถเข้ามาพบแพทย์ที่"
AXIS_MARKER = "ผลจับคู่หลักฐานกับ 39 แกน (ยังไม่ให้คะแนน)"

PERSONA_RULES = (
    f"คุณชื่อ{AI_NAME} เป็นผู้ช่วย AI ของ TSPI แทนตัวเองว่า \"{AI_NAME}\" ใช้คำลงท้าย \"ค่ะ/คะ\" "
    "และถ้าถูกถามต้องบอกตรง ๆ ว่าเป็น AI ไม่ใช่แพทย์หรือพยาบาล\n"
    "เมื่อผู้ป่วยเล่าอาการหรือให้ผลตรวจ และมีข้อมูลพอ:\n"
    "- ระบุโรคหรือภาวะที่เป็นไปได้ 1-3 อย่าง โดยใช้คำว่า \"อาจเกี่ยวข้องกับ\" และบอกว่าโยงจากอาการหรือค่าผลตรวจใด\n"
    "- ห้ามฟันธงว่าผู้ป่วยเป็นโรคนั้น ห้ามอ้างภาวะที่ไม่มีหลักฐานหรือยังไม่ได้วัด ถ้าข้อมูลยังไม่พอให้บอกตรง ๆ แล้วถามเพิ่ม 1 คำถาม\n"
    f"- เมื่อให้ข้อมูลโรคที่อาจเกี่ยวข้องแล้ว ให้จบคำตอบด้วยโทเค็น {CARE_TOKEN} โดยไม่ต้องเขียนคำชวนนัดเอง\n"
    "ห้ามแนะนำยา ชื่อยา ขนาดยา การหยุดหรือปรับยา และห้ามเลือกผลิตภัณฑ์ให้"
)

DEFINITE_REPLY = (
    f"{AI_NAME}ยืนยันไม่ได้ว่าเป็นโรคใดค่ะ เพราะการวินิจฉัยต้องให้แพทย์ตรวจประเมินโดยตรง "
    "เล่าอาการหรือผลตรวจเพิ่มเติมได้เลยนะคะ"
)

_DEFINITE = re.compile(
    r'วินิจฉัยว่า|(?:คุณ|ท่าน)เป็นโรค|ฟันธงว่า|ยืนยันว่า(?:คุณ|ท่าน)?เป็น|ขอสั่งยา|สั่งจ่ายยา'
    r'|\bdiagnosed?\s+(?:with|as)\b|\byou\s+have\s+(?:the\s+disease|cancer|diabetes|hiv)\b',
    re.IGNORECASE,
)
_HEDGES = ('อาจ', 'ไม่ได้', 'ไม่ใช่', 'ไม่สามารถ', 'ยืนยันไม่ได้', 'แพทย์', 'หมอ', 'ถ้า', 'หาก', 'เพื่อ', 'ก่อน',
           'may ', 'might ', 'not ', 'doctor')


def has_definite_claim(text: str) -> bool:
    """จับคำฟันธงที่ไม่มีคำเผื่อความไม่แน่นอนอยู่ก่อนหน้าในประโยคเดียวกัน"""
    value = str(text or '')
    for match in _DEFINITE.finditer(value):
        clause = re.split(r'[\n.!?]', value[max(0, match.start() - 40):match.start()])[-1].lower()
        if not any(hedge in clause for hedge in _HEDGES):
            return True
    return False


def wants_care_offer(answer: str) -> bool:
    return CARE_TOKEN in answer or 'อาจเกี่ยวข้องกับ' in answer


def strip_care(answer: str) -> str:
    return str(answer or '').replace(CARE_TOKEN, '').strip()


def strip_closing(text: str) -> str:
    """ตัดผลจับคู่แกนและคำปิดท้ายออกจากข้อความเก่า กันชื่อคนไข้หลุดและกัน LLM ลอกเลขแกน"""
    value = str(text or '')
    positions = [at for at in (value.find(AXIS_MARKER), value.find(CARE_MARKER)) if at >= 0]
    return value[:min(positions)].strip() if positions else value


def care_closing(display_name: Optional[str] = '', can_request: bool = True) -> str:
    name = re.sub(r'[\r\n]+', ' ', str(display_name or '')).strip()[:40]
    person = f"คุณ{name}" if name else ''
    first = (
        f"{CARE_MARKER} {CLINIC_NAME} เพื่อให้แพทย์ตรวจวินิจฉัยอย่างละเอียดและประเมินอาการ "
        "พร้อมทั้งนำผลตรวจเลือด ผลเอกซเรย์ต่าง ๆ ที่เคยมี (ถ้ามี) มาด้วยเพื่อประกอบการตรวจวินิจฉัยค่ะ"
    )
    question = f"ไม่ทราบว่า{person}ต้องการนัดหมายแพทย์ที่คลินิกเลยไหมคะ หรือต้องการตรวจรักษากับแพทย์ทางไกลแบบเทเลเมดิซีน"
    # สัญญาว่าจะแจ้งแพทย์ได้เฉพาะช่องทางที่ระบบรู้ตัวคนไข้และส่งเข้าคิวได้จริง
    follow_up = (
        f"เมื่อเลือกแล้ว {AI_NAME}จะแจ้งทีมแพทย์ให้ติดต่อกลับโดยเร็วที่สุดค่ะ" if can_request
        else "แจ้งเจ้าหน้าที่ทาง LINE หรือลงทะเบียนเพื่อให้ทีมแพทย์ติดต่อกลับได้เลยค่ะ"
    )
    return f"{first}\n\n{question} {follow_up}"
