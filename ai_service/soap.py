"""
TSPI M4: SOAP Clinical Structurer.
Uses Groq Cloud (Llama-3.3-70B-Versatile) for sub-second clinical synthesis
into Subjective, Objective, Assessment, Plan (SOAP) format.
"""

import json
import logging
from typing import Dict, Any, List, Optional
from .gateway import gateway
from .config import config

logger = logging.getLogger("tspi.soap")

SOAP_KEYS = ("subjective", "objective", "assessment", "plan")


def soap_field_text(value: Any) -> str:
    """
    แปลงค่าช่อง SOAP ที่โมเดลตอบมาให้เป็นข้อความเสมอ
    โมเดลในเครื่อง (เช่น qwen) บางครั้งตอบเป็นรายการ ["...", "..."] หรือ object แทนข้อความ
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        parts = [soap_field_text(v) for v in value]
        return "\n".join(f"- {p}" if len(value) > 1 and not p.startswith(("-", "•")) else p for p in parts if p)
    if isinstance(value, dict):
        return "\n".join(f"{k}: {soap_field_text(v)}" for k, v in value.items() if soap_field_text(v))
    return str(value).strip()


def normalize_soap(raw: Any) -> Dict[str, str]:
    """คืน dict 4 ช่อง (S/O/A/P) ที่เป็นข้อความทุกช่อง ไม่ว่าโมเดลจะตอบรูปแบบใด"""
    source = raw if isinstance(raw, dict) else {}
    lowered = {str(k).strip().lower(): v for k, v in source.items()}
    return {key: soap_field_text(lowered.get(key)) for key in SOAP_KEYS}


class SOAPStructurer:
    """Transforms raw patient multimodal intakes into medical SOAP records."""

    SYSTEM_PROMPT = """คุณเป็นบรรณารักษ์ข้อมูลทางการแพทย์ผู้เชี่ยวชาญ (Clinical Documentation Specialist)
หน้าที่ของคุณคือรับข้อมูลอาการคนไข้, ตัวเลขผลแล็บ, และข้อสังเกตจากคลิปวิดีโอ แล้วจัดหมวดหมู่ลงในรูปแบบ SOAP อย่างกระชับ แม่นยำ และเป็นมืออาชีพ

กฎเหล็กด้านจริยธรรมทางการแพทย์และความแม่นยำตามคลังความรู้:
1. ห้ามทำการวินิจฉัยโรคเด็ดขาด ห้ามระบุว่าคนไข้เป็นโรคอะไร (เช่น ห้ามฟันธงว่าเป็นเบาหวาน ความดัน หรือมะเร็ง) ห้ามสั่งจ่ายยาหรือคำสั่งรักษาเด็ดขาด
2. อ้างอิงเฉพาะข้อมูลที่มีในข้อมูลนำเข้าและคลังความรู้ (12 Domains, 39 Biological Axes) ห้ามแต่งชื่อ Domain หรือ Axis ใหม่ ห้ามย้าย Axis ข้าม Domain โดยพลการ และห้ามสร้างป้ายกำกับสถานะที่ไม่มีในต้นฉบับ หากไม่มีข้อมูลให้ระบุว่า 'ไม่พบข้อมูลในคลังความรู้'
3. ในส่วน Assessment (A) ให้สรุปเฉพาะข้อสังเกตเชิงการทำงานของร่างกาย (เช่น 'พบลักษณะสมดุลกลูโคสบกพร่อง' หรือ 'มีสัญญาณการอักเสบระดับต่ำ') โดยแพทย์เป็นผู้ตัดสินใจขั้นสุดท้ายเสมอ
4. ในส่วน Plan (P) ให้เสนอแนะการตรวจยืนยันเพิ่มเติม และประเด็นที่แพทย์ควรซักประวัติเพิ่มเติม (ไม่ใช่คำสั่งรักษา)
5. ถ้าข้อมูลมีอาการที่อาจฉุกเฉิน (เช่น เจ็บ/แน่นหน้าอก ร้าวไปแขน กราม หรือหลัง เหงื่อแตก หายใจลำบาก หมดสติ
   อ่อนแรงหรือชาครึ่งซีก พูดไม่ชัด ปากเบี้ยว ชัก เลือดออกมาก อาเจียนเป็นเลือด ปวดศีรษะรุนแรงฉับพลัน)
   ให้ขึ้นต้น assessment ด้วย "⚠ ควรประเมินด่วน:" ตามด้วยอาการที่พบ
6. แสดงเหตุผลเฉพาะสิ่งที่อยู่ในข้อมูลนำเข้า ใช้ชื่อแกนตามผังที่ให้มาเท่านั้น ห้ามใช้ชื่อหมวดผลิตภัณฑ์แทนชื่อแกน

ตอบกลับเป็น JSON Object เท่านั้น ตามโครงสร้างนี้:
{
  "subjective": "สรุปอาการที่คนไข้บอกเล่า ระยะเวลา และปัจจัยกระตุ้น",
  "objective": "สรุปผลแล็บ ตัวเลข สัญญาณชีพ และสิ่งตรวจพบทางกายภาพ",
  "assessment": "บทวิเคราะห์ความสมดุลของระบบชีวภาพเบื้องต้น (ไม่มีการฟันธงชื่อโรค)",
  "plan": "ข้อเสนอแนะในการตรวจทางห้องปฏิบัติการเพิ่มเติม และคำถามสำหรับแพทย์"
}
"""

    @classmethod
    async def generate_soap(
        cls,
        patient_complaint: str,
        lab_markers: Optional[List[Dict[str, Any]]] = None,
        video_observations: Optional[str] = None,
        relevant_axes: Optional[List[Dict[str, Any]]] = None,
        domain_axis_product_map: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Synthesizes multimodal evidence into a structured clinical SOAP report."""
        user_content_lines = [f"ข้อมูลอาการคนไข้ (Subjective Evidence):\n{patient_complaint}\n"]

        if lab_markers:
            user_content_lines.append(f"ผลตรวจทางห้องปฏิบัติการ (Lab Numbers):\n{json.dumps(lab_markers, ensure_ascii=False, indent=2)}\n")

        if video_observations:
            user_content_lines.append(f"ข้อสังเกตจากคลิปวิดีโอ (Video Observations):\n{video_observations}\n")

        if relevant_axes:
            axes_summary = ", ".join([f"แกน {ax.get('axis_id')}: {ax.get('title')}" for ax in relevant_axes])
            user_content_lines.append(f"แกนชีวภาพที่เกี่ยวข้อง (39 Biological Axes):\n{axes_summary}\n")

        if domain_axis_product_map:
            user_content_lines.append(f"ผังความสัมพันธ์ 12 Domain <-> Axis <-> หมวดผลิตภัณฑ์:\n{domain_axis_product_map}\n")

        user_content = "\n".join(user_content_lines)

        messages = [
            {"role": "system", "content": cls.SYSTEM_PROMPT},
            {"role": "user", "content": user_content}
        ]

        # เรียกผู้ให้บริการที่ตั้งค่าไว้ (AI_SOAP_PROVIDER) ในโหมด JSON
        res = await gateway.call_chat(
            config.SOAP_PROVIDER,
            messages=messages,
            temperature=0.1,
            max_tokens=1500,
            json_mode=True,
        )
        meta = {"provider": res.get("provider", config.SOAP_PROVIDER), "model": res.get("model", ""),
                "usage": res.get("usage", {})}

        content = res.get("content", "")

        # Fallback simulation if Groq key wasn't present
        if not res.get("success") or not content or "ขออภัย" in content:
            # Deterministic Fallback simulation
            markers_desc = ", ".join([f"{m.get('marker')}={m.get('value')}" for m in (lab_markers or [])]) or "ไม่พบตัวเลขแล็บผิดปกติ"
            return {
                "success": True,
                "is_fallback": True,
                "soap": {
                    "subjective": f"คนไข้บ่นอาการ: {patient_complaint[:150]}...",
                    "objective": f"ผลตรวจทางกายภาพและแล็บ: {markers_desc}. ข้อสังเกตวิดีโอ: {video_observations or 'ไม่มี'}",
                    "assessment": "พบลักษณะความเครียดทางสรีรวิทยาเบื้องต้นของระบบชีวภาพที่เกี่ยวข้อง (แพทย์เป็นผู้ตัดสินใจวินิจฉัย)",
                    "plan": "แนะนำให้แพทย์ตรวจร่างกายซ้ำ และพิจารณาส่งตรวจระดับน้ำตาล/ไขมันเพิ่มเติม"
                },
                "gateway": "groq-fallback"
            }

        try:
            parsed_soap = normalize_soap(json.loads(content))
            if not any(parsed_soap.values()):
                raise ValueError("SOAP JSON has no usable fields")
            return {
                "success": True,
                "is_fallback": False,
                "soap": parsed_soap,
                "gateway": f"{meta['provider']}:{meta['model']}",
                **meta,
            }
        except Exception as e:
            logger.warning(f"Could not parse Groq SOAP JSON: {e}. Raw content: {content}")
            return {
                "success": True,
                "is_fallback": True,
                "soap": {
                    "subjective": patient_complaint,
                    "objective": str(lab_markers or "ปกติ"),
                    "assessment": content[:300],
                    "plan": "ส่งต่อข้อมูลให้แพทย์ผู้รักษาประเมินการรักษา"
                },
                "gateway": "groq-raw-fallback",
                **meta,
            }


soap_structurer = SOAPStructurer()
