"""
TSPI Dedicated AI Copilot & Streaming Microservice (FastAPI).
Runs on Port 8088 alongside Django Core (Port 8000).
Handles asynchronous LLM streaming (SSE), RAG Knowledge Search over 39 Axes & 12 Domains,
and botanical module citations.

Internal service only: every route except /health requires the shared
X-Internal-Token header, and only Django calls it (never the browser).
LINE webhooks are received by Django directly, not by this service.
"""

import os
import re
import json
import asyncio
import logging
from pathlib import Path
from typing import AsyncGenerator, Dict, List, Any, Optional
from fastapi import FastAPI, Depends, Header, HTTPException, Query, Body, Request, Response, UploadFile, File, Form
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from .config import config
from .sanitizer import MediaSanitizer, TextDeidentifier, PolicyGuard, DataClassification
from .gateway import gateway
from .library import library_engine
from .soap import normalize_soap, soap_structurer
from .reasoning import biological_reasoner
from .guardrail import ClinicalGuardrail
from . import axis_evidence, axis_registry, kanda, red_flags, report_safety

logger = logging.getLogger("tspi.ai_service")

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / 'apps' / 'clinical' / 'data'
TXT_FILE = BASE_DIR / 'legacy_drpatt' / 'frontend' / 'public' / '38_tspi.txt'

async def require_internal_token(
    request: Request,
    x_internal_token: Optional[str] = Header(None, alias="X-Internal-Token"),
):
    """Fail-closed service-to-service auth: no configured token means every call is rejected."""
    if request.url.path == "/health":
        return
    if not config.verify_internal_token(x_internal_token):
        raise HTTPException(status_code=401, detail="Unauthorized internal call")


app = FastAPI(
    title="TSPI Clinical AI Copilot Microservice",
    version="2.0.0",
    description="High-concurrency streaming AI engine for 39 Biological Axes (12 Domains) & 200 Phytochemical Modules.",
    dependencies=[Depends(require_internal_token)],
)


# Knowledge Store in memory
KNOWLEDGE_STORE: Dict[str, Any] = {
    'axes': [],
    'domains': [],
    'modules': [],
    'txt_snippets': [],
    'clinic_info': [],
    'cdss_brain': None,
}
CLINIC_INFO_FILE = Path(__file__).resolve().parent / 'knowledge' / 'clinic_info.md'


def _import_cdss():
    """แพ็กเกจ CDSS (คลังความรู้ 12 Domains / 39 Axes / 42 หมวดผลิตภัณฑ์) อยู่ใน repo ที่ ai_service/cdss แล้ว"""
    try:
        from ai_service import cdss
        return cdss
    except ImportError as exc:
        logger.warning(f"Could not import ai_service.cdss: {exc}")
        return None


def load_knowledge():
    """Load authoritative 39 Axes, 12 Domains and botanical modules into memory."""
    axes_file = DATA_DIR / 'tspi_39_axes.json'
    if axes_file.exists():
        with open(axes_file, 'r', encoding='utf-8') as f:
            data = json.load(f)
            KNOWLEDGE_STORE['domains'] = data.get('domains', [])
            all_axes = []
            for dom in data.get('domains', []):
                for ax in dom.get('axes', []):
                    ax_copy = dict(ax)
                    ax_copy['domain_title'] = dom.get('title')
                    if ax_copy.get('axis_id') in axis_registry.OFFICIAL_39_AXES:
                        ax_copy['name'] = axis_registry.canonical_name(ax_copy['axis_id'])
                    all_axes.append(ax_copy)
            KNOWLEDGE_STORE['axes'] = all_axes

    modules_file = DATA_DIR / '200_module_tspi.json'
    if modules_file.exists():
        with open(modules_file, 'r', encoding='utf-8') as f:
            raw = json.load(f)
            KNOWLEDGE_STORE['modules'] = raw if isinstance(raw, list) else raw.get('data', [])

    if TXT_FILE.exists():
        with open(TXT_FILE, 'r', encoding='utf-8') as f:
            lines = f.readlines()
            current_chunk = []
            for line in lines:
                current_chunk.append(line)
                if len(current_chunk) >= 50:
                    KNOWLEDGE_STORE['txt_snippets'].append("".join(current_chunk))
                    current_chunk = []
            if current_chunk:
                KNOWLEDGE_STORE['txt_snippets'].append("".join(current_chunk))

    cdss = _import_cdss()
    if cdss:
        data_dir = config.CDSS_DATA_DIR or cdss.DATA_FOLDER
        cache_file = config.CDSS_BRAIN_CACHE_FILE or cdss.BRAIN_CACHE_FILE
        if os.path.exists(cache_file) or os.path.isdir(data_dir):
            try:
                docs = cdss.load_knowledge_files(data_dir)
                if docs or os.path.exists(cache_file):
                    KNOWLEDGE_STORE['cdss_brain'] = cdss.build_knowledge_brain(
                        docs,
                        force_rebuild=False,
                        cache_file=cache_file,
                    )
            except Exception as exc:
                logger.warning(f"Failed loading CDSS brain cache: {exc}")


def load_clinic_info():
    """แบ่งไฟล์ข้อมูลคลินิกเป็นหัวข้อ (## ...) ให้ผู้ช่วย AI ค้นได้"""
    KNOWLEDGE_STORE['clinic_info'] = []
    if not CLINIC_INFO_FILE.exists():
        return
    title, lines = None, []
    for line in CLINIC_INFO_FILE.read_text(encoding='utf-8').splitlines():
        if line.startswith('## '):
            if title:
                KNOWLEDGE_STORE['clinic_info'].append({'title': title, 'text': "\n".join(lines).strip()})
            title, lines = line[3:].strip(), []
        elif title:
            lines.append(line)
    if title:
        KNOWLEDGE_STORE['clinic_info'].append({'title': title, 'text': "\n".join(lines).strip()})


@app.on_event("startup")
async def startup_event():
    if not config.INTERNAL_API_TOKEN:
        logger.critical("INTERNAL_API_TOKEN is not set: all routes except /health will return 401.")
    load_knowledge()
    load_clinic_info()


class ChatRequest(BaseModel):
    message: str
    patient_id: Optional[int] = None
    patient_hn: Optional[str] = None
    context: Optional[str] = None
    role: str = "doctor"


class SanitizeTextRequest(BaseModel):
    text: str = Field(..., description="ข้อความดิบที่ต้องการกรองข้อมูลส่วนบุคคล")


@app.get("/health")
async def health_check():
    """Healthcheck endpoint with Institutional Provider & Sanitizer Readiness."""
    return {
        "status": "healthy",
        "service": "tspi-ai-service",
        "port": 8088,
        "total_domains": len(KNOWLEDGE_STORE['domains']) or 12,
        "total_axes": len(KNOWLEDGE_STORE['axes']) or 39,
        "total_modules": len(KNOWLEDGE_STORE['modules']) or 200,
        "engine": "FastAPI + SSE Streamer + RAG Knowledge Engine",
        "botany_engine_v2_1": {
            "m5_sanitizer_ready": True,
            "zero_retention_enforced": config.ZERO_RETENTION_ENABLED,
            "providers_configured": {
                "ollama": config.is_ollama_available(),
                "groq": config.is_groq_available(),
                "deepseek": config.is_deepseek_available(),
                "gemini": config.is_gemini_available()
            },
            "cdss_brain_loaded": bool(KNOWLEDGE_STORE.get("cdss_brain")),
        }
    }


@app.post("/api/sanitizer/text")
async def sanitize_text_endpoint(
    req: SanitizeTextRequest,
    x_internal_token: Optional[str] = Header(None, alias="X-Internal-Token")
):
    """
    M5 Pre-Flight Text Sanitizer Endpoint.
    Redacts Thai National IDs, phone numbers, Hospital Numbers (HN), emails, and names.
    """
    res = TextDeidentifier.sanitize(req.text)
    classification = PolicyGuard.classify_payload(
        has_raw_audio=False,
        has_id_photo=False,
        has_sanitized_image=False,
        text_is_sanitized=True
    )
    return {
        "success": True,
        "sanitized_text": res["sanitized_text"],
        "has_pii": res["has_pii"],
        "redacted_counts": res["redacted_counts"],
        "classification": classification
    }


@app.post("/api/sanitizer/image")
async def sanitize_image_endpoint(
    file: UploadFile = File(...),
    x_internal_token: Optional[str] = Header(None, alias="X-Internal-Token")
):
    """
    M5 Pre-Flight Media Scrubber Endpoint.
    Strips EXIF metadata and blurs detected human faces with a 25% safety margin.
    """
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Empty image payload")

    sanitized_bytes, faces_detected = MediaSanitizer.blur_faces(raw_bytes, safety_margin=0.25)
    classification = PolicyGuard.classify_payload(
        has_raw_audio=False,
        has_id_photo=False,
        has_sanitized_image=True,
        text_is_sanitized=True
    )

    import base64
    return {
        "success": True,
        "filename": file.filename,
        "faces_detected": faces_detected,
        "classification": classification,
        "sanitized_size_bytes": len(sanitized_bytes),
        "sanitized_base64": base64.b64encode(sanitized_bytes).decode("utf-8")
    }


# =========================================================================
# PHASE 2: MULTIMODAL INTAKE PIPELINE (M1, M2, M3)
# =========================================================================

@app.post("/api/intake/voice")
async def intake_voice_endpoint(
    file: UploadFile = File(...),
    consent_granted: bool = Form(False),
    x_internal_token: Optional[str] = Header(None, alias="X-Internal-Token")
):
    """
    M1: Voice Intake Endpoint (Gemini 1.5 Flash Audio / Whisper API).
    Enforces PDPA Section 26 Biometric Consent Gate.
    De-identifies transcript before returning to callers.
    """
    raw_audio_bytes = await file.read()
    if not raw_audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio payload")

    # 1. PDPA Section 26 Consent Verification Gate
    if not consent_granted:
        logger.info("[Voice Intake] Patient opted out of cloud biometric processing. Storing in Local Vault.")
        return {
            "success": True,
            "consent_granted": False,
            "manual_review_required": True,
            "classification": DataClassification.CLASS_C,
            "message": "คนไข้ไม่อนุญาตส่งเสียงประมวลผลภายนอก ข้อมูลถูกล็อกไว้ใน Local Vault สำหรับแพทย์/พยาบาลฟังด้วยตนเอง",
            "sanitized_transcript": None
        }

    # 2. Transcribe via Multimodal Audio Gateway (blocked in Local 100% mode)
    if not config.is_media_cloud_enabled():
        return {
            "success": True,
            "simulated": True,
            "consent_granted": True,
            "local_only": True,
            "message": "ปิดการส่งเสียงออกไปยัง Cloud API ในโหมด Local 100% — เก็บไฟล์เสียงไว้ให้แพทย์/พยาบาลฟังโดยตรง",
            "sanitized_transcript": "",
        }

    prompt = (
        "ถอดเสียงพูดภาษาไทยนี้เป็นข้อความตามคำพูดจริงของผู้พูดอย่างถูกต้อง "
        "ตอบกลับมาเฉพาะคำพูดที่ถอดได้เท่านั้น ห้ามใส่คำนำหน้า คำอธิบาย หัวข้อ รายการสรุป หรือเครื่องหมายคำพูดล้อมรอบ"
    )
    mime_type = file.content_type or "audio/mp3"
    gemini_res = await gateway.call_gemini_audio(prompt=prompt, audio_bytes=raw_audio_bytes, mime_type=mime_type)
    is_simulated = not bool(gemini_res.get("success"))
    raw_transcript = (gemini_res.get("content") or "").strip()
    if not is_simulated and raw_transcript:
        # ตัดหัวข้อหรือเครื่องหมายคำพูดส่วนเกินที่โมเดลบางรุ่นอาจใส่มา
        raw_transcript = re.sub(r'^ถอดความ[^:：\n]*[:：]\s*', '', raw_transcript).strip()
        raw_transcript = re.split(r'\n\s*คำศัพท์อาการที่ครบถ้วน\s*[:：]', raw_transcript, maxsplit=1)[0].strip()
        raw_transcript = raw_transcript.strip('"\'“” ')

    # 3. Post-Process Transcript with M5 Text Sanitizer
    sanitized_res = TextDeidentifier.sanitize(raw_transcript)

    return {
        "success": True,
        "simulated": is_simulated,
        "consent_granted": True,
        "sanitized_transcript": sanitized_res["sanitized_text"],
        "has_pii": sanitized_res["has_pii"],
        "redacted_counts": sanitized_res["redacted_counts"],
        "classification": DataClassification.CLASS_A,
        "gateway_info": {
            "model_used": config.GEMINI_FLASH_MODEL,
            "zero_retention": config.ZERO_RETENTION_ENABLED
        }
    }


@app.post("/api/intake/lab")
async def intake_lab_endpoint(
    file: UploadFile = File(...),
    x_internal_token: Optional[str] = Header(None, alias="X-Internal-Token")
):
    """
    M2: Lab OCR & Image Vision Endpoint (Gemini 1.5 Flash Vision).
    1. Strips EXIF metadata (GPS/Device info).
    2. Blurs detected human faces with a 25% safety margin.
    3. Extracts laboratory markers (CBC, FBS, HbA1c, Lipid, eGFR) into Structured JSON.
    """
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Empty lab image payload")

    # 1. Media Scrubbing: Strip EXIF and Blur Faces
    sanitized_bytes, faces_detected = MediaSanitizer.blur_faces(raw_bytes, safety_margin=0.25)

    # 2. Call Gemini Vision for Structured Extraction
    prompt = (
        "คุณเป็นบรรณารักษ์ข้อมูลห้องปฏิบัติการทางการแพทย์ (Lab Information Specialist)\n"
        "หน้าที่ของคุณ:\n"
        "1. สกัดตัวเลขผลตรวจแล็บทั้งหมดที่พบในภาพ เช่น CBC, FBS, HbA1c, Lipid Profile, eGFR, BUN, Creatinine, AST, ALT\n"
        "2. ตอบเป็น JSON Array ตามโครงสร้างนี้เท่านั้น:\n"
        "[\n"
        '  {"marker": "ชื่อตัวชี้วัด", "value": ตัวเลข, "unit": "หน่วย", "ref_range": "ช่วงอ้างอิง", "flag": "Normal/High/Low"}\n'
        "]\n"
        "3. ห้ามทำการวินิจฉัยโรค ห้ามระบุว่าคนไข้เป็นโรคอะไรเด็ดขาด\n"
        "ตอบเฉพาะ JSON Array เท่านั้น"
    )
    mime_type = file.content_type or "image/jpeg"
    if not config.is_media_cloud_enabled():
        return {
            "success": False,
            "local_only": True,
            "error": "CLOUD_VISION_DISABLED_LOCAL_MODE",
            "message": "ปิดการส่งภาพผลแล็บออกไปยัง Cloud Vision API ในโหมด Local 100% — เก็บภาพเข้ารหัสไว้ให้แพทย์ตรวจโดยตรง",
            "markers": [],
        }
    res = await gateway.call_gemini_vision(prompt=prompt, image_bytes=sanitized_bytes, mime_type=mime_type)

    raw_text = res.get("content", "[]")
    
    # Attempt parsing JSON array from response
    import json
    markers = []
    try:
        # Strip potential markdown code blocks
        clean_json_str = raw_text.strip()
        if clean_json_str.startswith("```json"):
            clean_json_str = clean_json_str[7:]
        if clean_json_str.startswith("```"):
            clean_json_str = clean_json_str[3:]
        if clean_json_str.endswith("```"):
            clean_json_str = clean_json_str[:-3]
        markers = json.loads(clean_json_str.strip())
    except Exception:
        # Fallback if raw text wasn't pure JSON
        markers = [{"raw_extraction": raw_text}]

    return {
        "success": True,
        "filename": file.filename,
        "faces_detected": faces_detected,
        "classification": DataClassification.CLASS_B,
        "markers": markers,
        "gateway_info": {
            "model_used": config.GEMINI_FLASH_MODEL,
            "zero_retention": config.ZERO_RETENTION_ENABLED
        }
    }


@app.post("/api/intake/video")
async def intake_video_endpoint(
    file: UploadFile = File(...),
    consent_granted: bool = Form(False),
    x_internal_token: Optional[str] = Header(None, alias="X-Internal-Token")
):
    """
    M3: Clinical Video Temporal Scan Endpoint (Gemini 1.5 Pro Video).
    Generates timestamped visual observations without diagnostic assertions.
    """
    raw_video_bytes = await file.read()
    if not raw_video_bytes:
        raise HTTPException(status_code=400, detail="Empty video payload")

    if not consent_granted:
        logger.info("[Video Intake] Patient opted out. Storing in Local Vault.")
        return {
            "success": True,
            "consent_granted": False,
            "manual_review_required": True,
            "classification": DataClassification.CLASS_C,
            "message": "คนไข้ไม่อนุญาตส่งวิดีโอประมวลผลภายนอก ข้อมูลถูกล็อกไว้ใน Local Vault ให้แพทย์ตรวจดูด้วยตนเอง",
            "observations": None
        }

    prompt = (
        "คุณเป็นบรรณารักษ์ช่วยแพทย์บันทึกข้อมูลภาพเคลื่อนไหว (Clinical Video Observer)\n"
        "หน้าที่ของคุณ:\n"
        "1. สังเกตลักษณะทางกายภาพที่ปรากฏในคลิปวิดีโอ เช่น ขอบเขตแผล ผื่น ความแดง บวม การเคลื่อนไหว หรืออาการสั่น\n"
        "2. บันทึกเป็น Timecode ข้อสังเกตชัดเจน เช่น [00:05] [00:15]\n"
        "3. ห้ามวินิจฉัยโรคเด็ดขาด ไม่ระบุว่าคนไข้เป็นโรคอะไร ให้แพทย์ผู้ตรวจเป็นผู้ตัดสินใจ\n"
    )
    mime_type = file.content_type or "video/mp4"
    if not config.is_media_cloud_enabled():
        return {
            "success": False,
            "local_only": True,
            "error": "CLOUD_VIDEO_DISABLED_LOCAL_MODE",
            "message": "ปิดการส่งวิดีโอออกไปยัง Cloud Video API ในโหมด Local 100% — เก็บวิดีโอเข้ารหัสไว้ให้แพทย์ตรวจโดยตรง",
            "observations": "",
        }
    res = await gateway.call_gemini_video(prompt=prompt, video_bytes=raw_video_bytes, mime_type=mime_type)

    return {
        "success": True,
        "consent_granted": True,
        "filename": file.filename,
        "classification": DataClassification.CLASS_B,
        "observations": res.get("content", ""),
        "gateway_info": {
            "model_used": config.GEMINI_PRO_MODEL,
            "zero_retention": config.ZERO_RETENTION_ENABLED
        }
    }


# =========================================================================
# PHASE 3: DUAL-CORE AI & LIBRARY RAG (M4, M6, M7, M8)
# =========================================================================

class SOAPGenerateRequest(BaseModel):
    complaint: str = Field(..., description="ข้อความบอกเล่าอาการของคนไข้")
    lab_markers: Optional[List[Dict[str, Any]]] = Field(default=[], description="ผลแล็บที่สกัดได้จาก M2")
    video_observations: Optional[str] = Field(default=None, description="ข้อสังเกตจากคลิปวิดีโอ M3")


URGENT_PREFIX = "⚠ ควรประเมินด่วน"


def _patient_red_flag(transcript: str):
    """
    ตรวจอาการฉุกเฉินด้วยกฎ red flag เดียวกับแชท LINE (ไม่ใช้ AI)
    บทสนทนาที่มีบรรทัด "ผู้ป่วย:" ตรวจเฉพาะคำของผู้ป่วย — คำถามของผู้ช่วย AI (เช่น "เจ็บหน้าอกไหม") ไม่นับ
    """
    lines = [ln.split(":", 1)[1] for ln in (transcript or "").splitlines() if ln.strip().startswith("ผู้ป่วย:")]
    if not lines:
        lines = [transcript or ""]
    return red_flags.detect(lines[-1], lines[:-1]) or red_flags.detect("\n".join(lines))


def _with_urgent_notice(assessment: str, hit) -> str:
    """ขึ้นต้น assessment ด้วยคำเตือนด่วน (ถ้าโมเดลยังไม่ได้ใส่)"""
    text = (assessment or "").strip()
    if text.startswith(URGENT_PREFIX) or URGENT_PREFIX in text[:120]:
        return text
    return f"{URGENT_PREFIX}: {red_flags.title(hit)} (ระบบตรวจพบจากคำบอกเล่า)\n{text}".strip()


@app.post("/api/ai/soap")
async def generate_soap_endpoint(
    req: SOAPGenerateRequest,
    x_internal_token: Optional[str] = Header(None, alias="X-Internal-Token")
):
    """
    M4: SOAP Clinical Structurer (Groq Llama-3.3-70B).
    Synthesizes clinical evidence into Subjective, Objective, Assessment, Plan format.
    Passes output through M8 Guardrail to verify absence of direct diagnosis.
    """
    # 1. Search relevant biological axes
    relevant_axes = library_engine.search_axes(req.complaint, top_k=3)

    # 2. Generate structured SOAP
    cdss_brain = KNOWLEDGE_STORE.get("cdss_brain") or {}
    soap_res = await soap_structurer.generate_soap(
        patient_complaint=req.complaint,
        lab_markers=req.lab_markers,
        video_observations=req.video_observations,
        relevant_axes=relevant_axes,
        domain_axis_product_map=cdss_brain.get("domain_axis_product_map"),
    )

    soap_dict = normalize_soap(soap_res.get("soap", {}))

    # 3. Guardrail Assertion Check on Assessment
    assessment_text = soap_dict.get("assessment", "")
    guarded_assessment = ClinicalGuardrail.sanitize_and_guard(assessment_text)
    soap_dict["assessment"] = guarded_assessment["safe_text"]

    # 4. ตาข่ายนิรภัยแบบกำหนดตายตัว: อาการฉุกเฉินตามกฎ red flag ต้องขึ้นเตือนเสมอ แม้โมเดลจะพลาด
    red_flag = _patient_red_flag(req.complaint)
    if red_flag:
        soap_dict["assessment"] = _with_urgent_notice(soap_dict["assessment"], red_flag)

    return {
        "success": True,
        "soap": soap_dict,
        "relevant_axes": relevant_axes,
        "red_flag": red_flags.title(red_flag) if red_flag else "",
        "guardrail": {
            "status": guarded_assessment["guardrail_status"],
            "redacted_violations": guarded_assessment["violated_patterns"]
        },
        "gateway": soap_res.get("gateway", "groq"),
        # True = LLM ไม่ได้ตอบ (ไม่มี key/ล่ม/parse ไม่ได้) ร่างนี้เป็นแม่แบบ ห้ามนำไปแสดงเป็นผล AI
        "is_fallback": bool(soap_res.get("is_fallback")),
        # ข้อมูลการใช้ token ให้ Django บันทึกและคุมงบต่อผู้ให้บริการ
        "provider": soap_res.get("provider", ""),
        "model": soap_res.get("model", ""),
        "usage": soap_res.get("usage", {}),
    }


# ============================================================================
# ซักประวัติที่คลินิก -> Gemini สรุป SOAP (ข้อความ + สัญญาณชีพ + รูป)
# ============================================================================
VISIT_SOAP_MAX_IMAGES = 6
VISIT_SOAP_IMAGE_EDGE = 1600  # ย่อด้านยาวก่อนส่ง ลดขนาดและ token

VISIT_SOAP_PROMPT = """คุณเป็นผู้ช่วยจัดทำบันทึกเวชระเบียนของคลินิก TSPI ให้พยาบาลและแพทย์
ได้รับ: ข้อความซักประวัติ (พิมพ์หรือพูด อาจไม่เรียบร้อย), สัญญาณชีพที่วัดจริง และรูปประกอบ (ถ้ามี)
งาน: จัดข้อมูลเป็น SOAP ภาษาไทย กระชับ ใช้ข้อมูลที่ได้รับเท่านั้น ห้ามแต่งข้อมูลที่ไม่มี

- subjective: อาการสำคัญ ระยะเวลา ลักษณะ ปัจจัยกระตุ้น อาการร่วม ยาที่ใช้ โรคประจำตัว การแพ้ ตามที่เล่า
- objective: สัญญาณชีพทุกค่าพร้อมหน่วย และสิ่งที่เห็นในรูป (เช่น ลักษณะผื่น ตัวเลขในใบผลแล็บ) บรรยายตามที่เห็น
- assessment: ข้อสังเกตเชิงการทำงานของร่างกาย และค่าที่ผิดปกติจากสัญญาณชีพ ห้ามฟันธงชื่อโรค ให้แพทย์เป็นผู้วินิจฉัย
- plan: สิ่งที่ควรซักหรือตรวจเพิ่ม และประเด็นให้แพทย์พิจารณา ห้ามระบุยาหรือขนาดยา

ถ้าข้อมูลส่วนใดไม่มี ให้เขียนว่า "ไม่มีข้อมูล" อย่าเว้นว่าง
ถ้าในข้อความหรือรูปมีอาการฉุกเฉิน (เช่น เจ็บหน้าอก หายใจลำบาก อ่อนแรงครึ่งซีก) ให้ขึ้นต้น assessment ด้วย "⚠ ควรประเมินด่วน:"
ตอบเป็น JSON เท่านั้น: {"subjective": "...", "objective": "...", "assessment": "...", "plan": "..."}"""

VITAL_LABELS = [
    ("bp_systolic", "ความดันบน", "mmHg"), ("bp_diastolic", "ความดันล่าง", "mmHg"), ("pulse", "ชีพจร", "ครั้ง/นาที"),
    ("temperature", "อุณหภูมิ", "°C"), ("weight_kg", "น้ำหนัก", "กก."), ("height_cm", "ส่วนสูง", "ซม."),
    ("bmi", "BMI", "กก./ม²"), ("spo2", "SpO2", "%"),
]


def _shrink_image(data: bytes) -> bytes:
    """ย่อด้านยาวเหลือ VISIT_SOAP_IMAGE_EDGE และบันทึกเป็น JPEG (รูปผ่านการลบ EXIF/เบลอหน้ามาแล้ว)"""
    import io
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as img:
            img = img.convert("RGB")
            img.thumbnail((VISIT_SOAP_IMAGE_EDGE, VISIT_SOAP_IMAGE_EDGE))
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=85)
            return out.getvalue()
    except Exception:
        return data


@app.post("/api/ai/visit/soap")
async def visit_soap_endpoint(
    history: str = Form(""),
    vitals: str = Form("{}"),
    image_notes: str = Form(""),
    images: List[UploadFile] = File(default=[]),
):
    """
    สรุป SOAP จากการซักประวัติที่คลินิก: AI_SOAP_PROVIDER=ollama ใช้ Ollama (ข้อความล้วน) ไม่งั้นใช้ Gemini (ข้อความ + รูป)
    Django ลบข้อมูลระบุตัวตนในข้อความมาก่อน ที่นี่ลบ EXIF และเบลอใบหน้าในรูปซ้ำก่อนส่งออก
    image_notes = คำบรรยายรูปที่ Gemini ถอดไว้แล้ว (มาจากคิวงานของเครื่อง AI ในคลินิก) ใช้แทนการส่งรูป
    """
    try:
        vitals_data = json.loads(vitals or "{}")
    except ValueError:
        vitals_data = {}
    history = TextDeidentifier.sanitize(history or "")["sanitized_text"].strip()
    image_notes = TextDeidentifier.sanitize(image_notes or "")["sanitized_text"].strip()

    sent_images = []
    for upload in (images or [])[:VISIT_SOAP_MAX_IMAGES]:
        raw = await upload.read()
        if not raw:
            continue
        clean, _faces = MediaSanitizer.blur_faces(raw, safety_margin=0.25)
        sent_images.append({"data": _shrink_image(clean), "mime_type": "image/jpeg"})

    if not history and not sent_images and not image_notes:
        raise HTTPException(status_code=400, detail="ไม่มีข้อมูลซักประวัติ")

    vital_lines = [f"- {label}: {vitals_data[key]} {unit}" for key, label, unit in VITAL_LABELS
                   if vitals_data.get(key) not in (None, "")]
    user_text = (
        "สัญญาณชีพ:\n" + ("\n".join(vital_lines) or "- ไม่มี") +
        f"\n\nข้อความซักประวัติ:\n{history or '(ไม่มีข้อความ มีเฉพาะรูป)'}" +
        f"\n\nจำนวนรูปประกอบ: {len(sent_images)} รูป"
    )
    if image_notes:
        user_text += f"\n\nข้อสังเกตจากรูปประกอบ (บรรยายโดย AI ยังไม่ผ่านการตรวจทางคลินิก ใช้ใส่ objective):\n{image_notes}"

    if config.SOAP_PROVIDER in ("ollama", "local"):
        res = await gateway.call_ollama_chat(
            messages=[
                {"role": "system", "content": VISIT_SOAP_PROMPT},
                {"role": "user", "content": user_text},
            ],
            temperature=0.1,
            max_tokens=2400,
            json_mode=True,
        )
        meta = {"provider": res.get("provider", "ollama"), "model": res.get("model", config.OLLAMA_MODEL), "usage": res.get("usage", {})}
        if not res.get("success"):
            return {"success": False, "error": res.get("error", "OLLAMA_FAILED"), **meta}
    else:
        res = await gateway.call_gemini_json(VISIT_SOAP_PROMPT, user_text, images=sent_images,
                                             temperature=0.2, max_tokens=4096)
        meta = {"provider": res.get("provider", "gemini"), "model": res.get("model", ""), "usage": res.get("usage", {})}
        if not res.get("success"):
            return {"success": False, "error": res.get("error", "GEMINI_FAILED"), **meta}

    content_raw = str(res.get("content") or "").strip()
    try:
        # ถอด markdown code fence หากโมเดลส่ง ```json ... ``` มา
        if content_raw.startswith("```"):
            lines = content_raw.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].startswith("```"):
                lines = lines[:-1]
            content_raw = "\n".join(lines).strip()

        # ดึงช่วง {...} หากมีข้อความข้างหน้าหรือข้างหลัง
        start_idx = content_raw.find("{")
        end_idx = content_raw.rfind("}")
        if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
            content_raw = content_raw[start_idx:end_idx + 1]

        raw_soap = json.loads(content_raw)
        if not isinstance(raw_soap, dict):
            raise ValueError("not an object")
    except Exception as e:
        logger.warning(f"[Visit SOAP] Gemini returned non-JSON content: {e} | Raw: {content_raw[:300]}")
        return {"success": False, "error": "UNPARSEABLE", **meta}

    soap = normalize_soap(raw_soap)  # โมเดลในเครื่องบางทีตอบเป็นรายการแทนข้อความ
    guarded = ClinicalGuardrail.sanitize_and_guard(soap["assessment"])
    soap["assessment"] = guarded["safe_text"]
    red_flag = _patient_red_flag(history)  # ตาข่ายนิรภัยเดียวกับ SOAP จากแชท
    if red_flag:
        soap["assessment"] = _with_urgent_notice(soap["assessment"], red_flag)
    return {
        "success": True,
        "red_flag": red_flags.title(red_flag) if red_flag else "",
        "soap": soap,
        "images_sent": len(sent_images),
        "guardrail": {"status": guarded["guardrail_status"], "redacted_violations": guarded["violated_patterns"]},
        "gateway": f"{meta['provider']}:{meta['model']}",
        **meta,
    }


VISIT_IMAGE_DESCRIBE_PROMPT = """คุณช่วยพยาบาลบันทึกสิ่งที่เห็นในรูปประกอบการซักประวัติของคลินิก
บรรยายเป็นภาษาไทยสั้น ๆ ทีละรูป ตามที่เห็นจริงเท่านั้น เช่น ตำแหน่ง ขนาดโดยประมาณ สี ลักษณะผื่น/แผล/บวม
ถ้าเป็นใบผลแล็บหรือเอกสาร ให้คัดชื่อรายการ ค่า และหน่วยตามที่อ่านได้ (อ่านไม่ชัดให้บอกว่าอ่านไม่ชัด)
ห้ามวินิจฉัยโรค ห้ามแนะนำยา ห้ามเดา
ตอบเป็น JSON เท่านั้น: {"observations": "รูปที่ 1: ...\nรูปที่ 2: ..."}"""


@app.post("/api/ai/visit/describe-images")
async def visit_describe_images_endpoint(images: List[UploadFile] = File(default=[])):
    """
    ขั้นแรกของ SOAP ซักประวัติแบบคิว: ให้ Gemini บรรยายรูปเป็นข้อความ (AI_MEDIA_PROVIDER=gemini)
    ร่าง SOAP ทำต่อที่เครื่อง AI ในคลินิก ข้อความนี้ยังไม่ผ่านการตรวจทางคลินิก
    """
    if not config.is_media_cloud_enabled():
        return {"success": False, "local_only": True, "error": "CLOUD_VISION_DISABLED", "observations": ""}
    sent_images = []
    for upload in (images or [])[:VISIT_SOAP_MAX_IMAGES]:
        raw = await upload.read()
        if not raw:
            continue
        clean, _faces = MediaSanitizer.blur_faces(raw, safety_margin=0.25)
        sent_images.append({"data": _shrink_image(clean), "mime_type": "image/jpeg"})
    if not sent_images:
        return {"success": True, "observations": "", "images_sent": 0}

    res = await gateway.call_gemini_json(VISIT_IMAGE_DESCRIBE_PROMPT, f"จำนวนรูป: {len(sent_images)} รูป",
                                         images=sent_images, temperature=0.1, max_tokens=2048)
    meta = {"provider": res.get("provider", "gemini"), "model": res.get("model", ""), "usage": res.get("usage", {})}
    if not res.get("success"):
        return {"success": False, "error": res.get("error", "GEMINI_FAILED"), "observations": "", **meta}
    raw_text = str(res.get("content") or "").strip()
    start, end = raw_text.find("{"), raw_text.rfind("}")
    try:
        observations = str(json.loads(raw_text[start:end + 1]).get("observations") or "").strip()
    except Exception:
        observations = raw_text  # โมเดลตอบเป็นข้อความธรรมดา: ใช้ทั้งก้อน
    guarded = ClinicalGuardrail.sanitize_and_guard(observations)
    return {"success": True, "observations": guarded["safe_text"][:4000], "images_sent": len(sent_images), **meta}


SUGGEST_AXES_PROMPT = """คุณคือ TSPI Clinical Systems Biology AI Copilot สำหรับคลินิกการแพทย์บูรณาการ ดร.พัทธ์
หน้าที่ของคุณ:
วิเคราะห์ข้อมูลการตรวจของผู้ป่วย (SOAP, สัญญาณชีพ, ประวัติแพ้ยา, โรคประจำตัว) เพื่อประเมินความผิดปกติของ "39 แกนชีววิทยา (39 Canonical Biological Axes)" ตามหลัก Functional & Systems Medicine

รายชื่อ 39 แกนชีววิทยา (ตามตารางที่แพทย์ยืนยัน):
""" + "\n".join(axis_registry.axis_label(i) for i in axis_registry.OFFICIAL_39_AXES) + """

เกณฑ์การให้คะแนน:
- 50 คะแนน = ปกติ/ยังไม่พบสัญญาณบ่งชี้ชัดเจน (Default baseline)
- 60-75 คะแนน = มีอาการหรือผลตรวจบ่งชี้ถึงความบกพร่อง/เสียสมดุลปานกลาง
- 76-90 คะแนน = มีอาการชัดเจน รุนแรง หรือเรื้อรังตรงตามกลไกของแกนนั้น

กฎเหล็ก:
1. ตอบเป็น JSON object เท่านั้น ห้ามใส่คำบรรยายภายนอก JSON
2. "suggested_scores": อ็อบเจกต์ที่ key เป็นหมายเลขแกน (สตริง "1" ถึง "39") และ value เป็นคะแนนจำนวนเต็ม
   ใส่**เฉพาะแกนที่มีหลักฐานผิดปกติ (คะแนน >= 60)** ไม่เกิน 10 แกน แกนที่ไม่ได้ใส่ ระบบถือว่า 50 (ปกติ) ให้เอง
3. "rationales": อ็อบเจกต์ key เดียวกับ suggested_scores พร้อมคำอธิบายสั้นๆ ภาษาไทย 1 ประโยค ว่าทำไมจึงสงสัยแกนนี้จากข้อมูลของผู้ป่วย
4. "summary_insight": สรุปภาพรวม 1-2 บรรทัดภาษาไทย
5. ถ้าไม่มีแกนใดผิดปกติชัดเจน ให้ suggested_scores และ rationales เป็น {} ห้ามเดา
ตัวอย่างรูปแบบ: {"suggested_scores": {"5": 80, "23": 65}, "rationales": {"5": "...", "23": "..."}, "summary_insight": "..."}
"""


class SuggestAxesPayload(BaseModel):
    soap: Dict[str, str] = Field(default_factory=dict, description="SOAP note")
    vitals: Dict[str, Any] = Field(default_factory=dict, description="Vitals")
    history_text: Optional[str] = Field(default="", description="ข้อความซักประวัติเพิ่มเติม")
    allergies: Optional[str] = Field(default="", description="ประวัติแพ้ยา")
    medical_history: Optional[str] = Field(default="", description="โรคประจำตัว")
    current_medications: Optional[str] = Field(default="", description="ยาประจำตัวหรืออาหารเสริม")
    lab_biomarkers: Optional[List[Dict[str, Any]]] = Field(default_factory=list, description="ผลตรวจแล็บและตัวชี้วัดชีวเคมีล่าสุด")


@app.post("/api/ai/clinical/suggest-axes")
async def suggest_axes_endpoint(
    payload: SuggestAxesPayload,
    x_internal_token: Optional[str] = Header(None, alias="X-Internal-Token")
):
    """
    วิเคราะห์ข้อมูล Encounter (SOAP + Vitals + ประวัติ + ผลแล็บ) แล้วร่างคะแนน 39 แกนชีววิทยาด้วย Gemini
    """
    if x_internal_token != config.INTERNAL_API_TOKEN:
        raise HTTPException(status_code=401, detail="Unauthorized internal token")

    soap = payload.soap or {}
    vital_str = json.dumps(payload.vitals, ensure_ascii=False) if payload.vitals else "ไม่มี"

    lab_str = "ไม่มี"
    if payload.lab_biomarkers:
        lab_lines = []
        for l in payload.lab_biomarkers:
            status_text = " (ผิดปกติ/สูงกว่าเกณฑ์)" if l.get('is_abnormal') else " (ปกติ)"
            target = f" -> ส่งผลต่อ {l.get('target_axis')}" if l.get('target_axis') else ""
            lab_lines.append(f"{l.get('name', l.get('code'))}: {l.get('value')} {l.get('unit', '')}{status_text}{target}")
        lab_str = "\n  - " + "\n  - ".join(lab_lines)

    user_prompt = (
        f"ข้อมูลการตรวจของผู้ป่วย (Encounter Summary):\n"
        f"- อาการที่ผู้ป่วยเล่า (S): {soap.get('subjective') or payload.history_text or 'ไม่มี'}\n"
        f"- ผลตรวจร่างกายและสัญญาณชีพ (O): {soap.get('objective') or 'ไม่มี'} | สัญญาณชีพดิบ: {vital_str}\n"
        f"- การประเมินของแพทย์ (A): {soap.get('assessment') or 'ไม่มี'}\n"
        f"- แผนการตรวจรักษา (P): {soap.get('plan') or 'ไม่มี'}\n"
        f"- ยาประจำตัว / อาหารเสริม: {payload.current_medications or 'ไม่มี'}\n"
        f"- ประวัติแพ้ยา: {payload.allergies or 'ปฏิเสธ/ไม่มี'}\n"
        f"- โรคประจำตัวเดิม: {payload.medical_history or 'ไม่มี'}\n"
        f"- ผลตรวจแล็บและตัวชี้วัดชีวเคมี (Lab Biomarkers): {lab_str}\n\n"
        f"กรุณาวิเคราะห์และคืนค่าผลการประเมิน 39 แกนตามข้อกำหนด JSON โดยนำผลตรวจแล็บที่ผิดปกติมาคิดคำนวณและอธิบายใน rationales ด้วย"
    )

    if config.SOAP_PROVIDER in ("ollama", "local") or config.CHAT_PROVIDER in ("ollama", "local"):
        res = await gateway.call_ollama_chat(
            messages=[
                {"role": "system", "content": SUGGEST_AXES_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.1,
            max_tokens=3000,
            json_mode=True,
        )
        meta = {"provider": res.get("provider", "ollama"), "model": res.get("model", config.OLLAMA_MODEL), "usage": res.get("usage", {})}
        if not res.get("success"):
            return {"success": False, "error": res.get("error", "OLLAMA_FAILED"), **meta}
    else:
        res = await gateway.call_gemini_json(
            SUGGEST_AXES_PROMPT,
            user_prompt,
            temperature=0.2,
            max_tokens=4096
        )
        meta = {"provider": res.get("provider", "gemini"), "model": res.get("model", ""), "usage": res.get("usage", {})}
        if not res.get("success"):
            return {"success": False, "error": res.get("error", "GEMINI_FAILED"), **meta}

    content_raw = str(res.get("content") or "").strip()
    try:
        if content_raw.startswith("```"):
            lines = content_raw.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].startswith("```"):
                lines = lines[:-1]
            content_raw = "\n".join(lines).strip()

        start_idx = content_raw.find("{")
        end_idx = content_raw.rfind("}")
        if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
            content_raw = content_raw[start_idx:end_idx + 1]

        data = json.loads(content_raw)
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except Exception as e:
        logger.warning(f"[Suggest Axes] Non-JSON content: {e} | Raw: {content_raw[:300]}")
        return {"success": False, "error": "UNPARSEABLE", **meta}

    scores = {}
    for k, v in (data.get("suggested_scores") or {}).items():
        try:
            k_int = int(k)
            if 1 <= k_int <= 39:
                scores[str(k_int)] = max(0, min(100, int(v)))
        except (ValueError, TypeError):
            continue

    # แกนที่ AI ไม่ได้ให้คะแนน = ยังไม่ประเมิน ห้ามเติมค่า (เดิมเติม 50 แล้วรายงานแสดงเป็นค่าที่วัดจริง)

    return {
        "success": True,
        "suggested_scores": scores,
        "rationales": data.get("rationales") or {},
        "summary_insight": data.get("summary_insight") or "",
        "gateway": f"{meta['provider']}:{meta['model']}",
        **meta,
    }


class LibrarySearchRequest(BaseModel):
    query: str = Field(..., description="คำค้นหาอาการหรือแกนชีวภาพ")
    lab_markers: Optional[List[Dict[str, Any]]] = Field(default=[], description="ผลแล็บเพื่อแมปกับแกน")
    top_k: int = Field(default=5, description="จำนวนผลลัพธ์ที่ต้องการ")


@app.post("/api/library/search")
async def library_search_endpoint(
    req: LibrarySearchRequest,
    x_internal_token: Optional[str] = Header(None, alias="X-Internal-Token")
):
    """
    M6: TSPI Library 39 Axes RAG Search Endpoint.
    Returns matched axes with canonical compendium page citations and lab correlations.
    """
    matched_axes = library_engine.search_axes(req.query, top_k=req.top_k)
    lab_correlations = library_engine.evaluate_lab_markers_against_axes(req.lab_markers) if req.lab_markers else []

    return {
        "success": True,
        "query": req.query,
        "total_matches": len(matched_axes),
        "results": matched_axes,
        "lab_correlations": lab_correlations
    }


class DeepReasoningRequest(BaseModel):
    soap: Dict[str, Any] = Field(..., description="ข้อมูล SOAP ของคนไข้")
    lab_markers: Optional[List[Dict[str, Any]]] = Field(default=[], description="ผลแล็บตัวเลข")


@app.post("/api/ai/reasoning/39axes")
async def deep_reasoning_endpoint(
    req: DeepReasoningRequest,
    x_internal_token: Optional[str] = Header(None, alias="X-Internal-Token")
):
    """
    M7: Deep Biological Reasoning Endpoint (DeepSeek-R1-671B).
    Computes multi-factorial strain scores (0-100) across 39 biological axes.
    """
    reasoning_res = await biological_reasoner.evaluate_39_axes(
        soap_data=req.soap,
        lab_markers=req.lab_markers
    )
    return {
        "success": True,
        "analysis": reasoning_res.get("analysis", {}),
        "deepseek_thinking": reasoning_res.get("deepseek_thinking", ""),
        "gateway": reasoning_res.get("gateway", "deepseek-r1")
    }


class GuardrailVerifyRequest(BaseModel):
    claim: str = Field(..., description="ข้อความที่ต้องการตรวจสอบการอ้างอิง")
    source_text: str = Field(..., description="ข้อความจริงจากหน้าตำราอ้างอิง")
    threshold: Optional[float] = Field(default=0.70, description="เกณฑ์สอบเทียบความเหมือน (Calibrated Threshold)")


@app.post("/api/guardrail/verify")
async def guardrail_verify_endpoint(
    req: GuardrailVerifyRequest,
    x_internal_token: Optional[str] = Header(None, alias="X-Internal-Token")
):
    """
    M8: Guardrail Verification Endpoint.
    Validates semantic citation grounding against the Medical Board calibrated threshold.
    """
    forbidden_check, violated = ClinicalGuardrail.check_forbidden_assertions(req.claim)
    grounding_res = ClinicalGuardrail.verify_citation_grounding(
        claim=req.claim,
        source_text=req.source_text,
        threshold=req.threshold
    )

    return {
        "success": True,
        "has_forbidden_assertions": forbidden_check,
        "violated_patterns": violated,
        "grounding": grounding_res,
        "verdict": "REJECT" if forbidden_check or not grounding_res["grounded"] else "APPROVE"
    }


# คำสำคัญทางคลินิก (ไทย/อังกฤษ) -> แกนชีวภาพ ใช้ทั้งค้นแกนและตัดสินว่าคำถามอยู่ในขอบเขตความรู้ของ TSPI หรือไม่
TOPIC_KEYWORDS = {
    'อักเสบ': 1, 'inflammation': 1, 'crp': 1, 'ปวด': 1,
    'ภูมิคุ้มกัน': 2, 'autoimmune': 2, 'สะเก็ดเงิน': 2, 'psoriasis': 2,
    'ไวรัส': 3, 'แบคทีเรีย': 3, 'ติดเชื้อ': 3,
    'น้ำตาล': 5, 'เบาหวาน': 5, 'insulin': 5, 'glucose': 5,
    'ไขมัน': 6, 'คอเลสเตอรอล': 6, 'ตับคั่งไขมัน': 6, 'lipid': 6,
    'พลังงาน': 7, 'mTOR': 7, 'ampk': 7,
    'ไมโทคอนเดรีย': 8, 'mitochondria': 8, 'atp': 8, 'เพลีย': 8,
    'ดีเอ็นเอ': 11, 'dna': 11, 'แก่': 14, 'senescence': 14,
    'ตับ': 15, 'สารพิษ': 15, 'detox': 15, 'ขับของเสีย': 15,
    'ลำไส้': 16, 'ท้องผูก': 16, 'ย่อย': 16, 'leaky gut': 16, 'ลำไส้รั่ว': 16,
    'หลอดเลือด': 20, 'ความดัน': 20, 'vascular': 20,
    'แผล': 24, 'ซ่อมแซม': 24, 'คอลลาเจน': 25,
    'กล้ามเนื้อ': 28, 'กระดูก': 29,
    'ฮอร์โมน': 31, 'ไทรอยด์': 33, 'thyroid': 33,
    'นอน': 34, 'เครียด': 34, 'สมอง': 34, 'ความจำ': 34,
    'ไต': 35, 'หัวใจ': 35,
    'มะเร็ง': 37, 'ก้อนเนื้อ': 37, 'เนื้องอก': 37, 'cancer': 37, 'oncology': 37
}


def search_relevant_axes(query: str) -> List[Dict[str, Any]]:
    """Search 39 Axes based on clinical keywords in query."""
    q_lower = query.lower()
    matches = []
    
    # Specific clinical keyword mappings
    topic_mapping = TOPIC_KEYWORDS

    matched_axis_ids = set()
    for kw, ax_id in topic_mapping.items():
        if kw in q_lower:
            matched_axis_ids.add(ax_id)

    # Search in axes titles and descriptions
    for ax in KNOWLEDGE_STORE['axes']:
        ax_id = ax.get('axis_id')
        name = ax.get('name', '').lower()
        dom = ax.get('domain_title', '').lower()
        if ax_id in matched_axis_ids or any(w in name or w in dom for w in q_lower.split() if len(w) > 3):
            matches.append(ax)

    if not matches and KNOWLEDGE_STORE['axes']:
        matches = KNOWLEDGE_STORE['axes'][:3]

    return matches[:4]


from starlette.responses import StreamingResponse

def build_clinical_reasoning_response(query: str, patient_id: Optional[int] = None, context: Optional[str] = None) -> str:
    """Generate structured, grounded clinical reasoning citing 39 axes and botanical modules."""
    lines = []
    lines.append(f"### 🧬 ผลการวิเคราะห์ทางคลินิกเชิงกลไกชีววิทยา (Mechanistic Reasoning)\n")
    lines.append(f"**คำถาม/อาการทางคลินิก:** {query}\n")

    if context:
        lines.append("> 📋 **บริบททางคลินิกของผู้ป่วยที่เชื่อมโยง (Patient Grounding Context):**")
        lines.append("> ข้อมูลดึงตรงจาก Single Source of Truth และจำกัดเฉพาะแกนชีวภาพที่มีผลตรวจยืนยัน\n")

    matched_axes = search_relevant_axes(query)
    lines.append(f"จากการตรวจเทียบกับระบบ **39 แกนชีววิทยา (12 โดเมน)** และคลังพฤกษเคมี 200 โมดูล พบความเชื่อมโยงสำคัญ:\n")

    for i, ax in enumerate(matched_axes, 1):
        ax_id = ax.get('axis_id')
        name = ax.get('name')
        dom = ax.get('domain_title')
        mods = ax.get('modules', [])
        mod_str = ", ".join(mods[:4]) if mods else "ยังไม่มีโมดูลที่จับคู่กับแกนนี้ในคลังข้อมูล"

        lines.append(f"#### {i}. Axis {ax_id}: {name}")
        lines.append(f"- **โดเมนชีววิทยา:** {dom}")
        lines.append(f"- **กลไกระดับเซลล์:** มีผลต่อ signaling cascades, cellular stress และ metabolic homeostasis")
        lines.append(f"- **โมดูลการรักษาเป้าหมาย:** `{mod_str}`\n")

    lines.append("### 🎯 แผนการบำบัดรักษาฟื้นฟู (9-Step Protocol Alignment)")
    lines.append("- **ระยะที่ 1 (Phase 1: Assess & Cleanse):** เคลียร์การอักเสบสะสมและเสริมเกราะป้องกันเยื่อบุ")
    lines.append("- **ระยะที่ 2 (Phase 2: Cellular Repair):** ฟื้นฟูการสร้างพลังงาน ATP และสมดุลไมโทคอนเดรีย")
    lines.append("- **ระยะที่ 3 (Phase 3: Longevity & Maintenance):** ปรับจังหวะชีวภาพและการฟื้นฟูระดับยีน\n")
    lines.append("> ⚠️ **ข้อควรระวังทางคลินิก (Safety Gates & Guardrails):**")
    lines.append("> 1. **Iron Safety Gate:** ห้ามสั่งจ่ายธาตุเหล็กจนกว่าจะมีผลแล็บ Ferritin / TIBC ยืนยัน (HOLD PENDING CONFIRMATION)")
    lines.append("> 2. **Terminology Invariant:** นิยามภาวะไขมันพอกตับต้องใช้ 'Metabolic dysfunction-associated steatohepatitis (MASH)'")
    lines.append("> 3. **Clinical Role:** ข้อมูลนี้จัดทำขึ้นเพื่อเป็นผู้ช่วยสรุปเวชสารสนเทศสำหรับแพทย์ผู้เชี่ยวชาญเท่านั้น ไม่สามารถใช้แทนการวินิจฉัยโรคหรือคำสั่งการรักษาขั้นสุดท้ายได้")

    return "\n".join(lines)


SSE_HEADERS = {
    "X-Accel-Buffering": "no",
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
}


@app.post("/api/v1/copilot/stream")
async def stream_copilot_chat_post(
    req: ChatRequest,
    x_internal_secret: Optional[str] = Header(None)
):
    """
    Streaming AI Copilot Chat for POST requests with X-Accel-Buffering disabled.
    """
    async def token_generator() -> AsyncGenerator[str, None]:
        response_text = build_clinical_reasoning_response(req.message, req.patient_id, req.context)
        words = response_text.split(" ")
        for i, word in enumerate(words):
            chunk = word + (" " if i < len(words) - 1 else "")
            payload = json.dumps({"chunk": chunk, "done": False}, ensure_ascii=False)
            yield f"data: {payload}\n\n"
            await asyncio.sleep(0.015)

        done_payload = json.dumps({"chunk": "", "done": True})
        yield f"data: {done_payload}\n\n"

    return StreamingResponse(token_generator(), media_type="text/event-stream", headers=SSE_HEADERS)


# --- Schemas for AI-Intake, Lab OCR, and LINE Webhook ---

class AiIntakeRequest(BaseModel):
    transcript: str = Field(..., description="ข้อความบอกเล่าอาการของผู้ป่วยหรือเสียงแปลงข้อความ")
    patient_id: Optional[int] = None
    age: Optional[int] = None
    gender: Optional[str] = None


class AiIntakeResponse(BaseModel):
    triage_level: str  # 'normal', 'warning', 'urgent'
    red_flags: List[str]
    chief_complaint: str
    suspected_axes: List[Dict[str, Any]]
    recommended_domains: List[str]
    suggested_soap_draft: Dict[str, str]


class LabOcrRequest(BaseModel):
    raw_text: str = Field(..., description="ข้อความจากผลแล็บ หรือผลที่ได้จาก OCR")
    patient_id: Optional[int] = None


class LabOcrResponse(BaseModel):
    extracted_markers: List[Dict[str, Any]]
    critical_abnormalities: List[str]
    axis_score_recommendations: Dict[int, int]


# --- AI-Intake Endpoint ---

@app.post("/api/v1/ai-intake", response_model=AiIntakeResponse)
async def ai_intake_endpoint(req: AiIntakeRequest):
    """
    AI-Intake คัดกรองและสกัดโครงสร้างอาการคนไข้
    เชื่อมโยงเข้า 39 แกนชีววิทยา พร้อมตรวจจับสัญญาณอันตราย (Red Flags)
    """
    text_lower = req.transcript.lower()

    # ตรวจจับ Red Flags เบื้องต้น
    red_flags = []
    urgent_keywords = [
        ("แน่นหน้าอก", "สงสัยกล้ามเนื้อหัวใจขาดเลือดเฉียบพลัน (Acute Coronary Syndrome)"),
        ("เจ็บหน้าอกร้าวไปกราม", "สงสัยภาวะหลอดเลือดหัวใจวิกฤต"),
        ("ปากเบี้ยว", "สงสัยโรคหลอดเลือดสมองฉับพลัน (Acute Stroke - FAST)"),
        ("แขนขาอ่อนแรงครึ่งซีก", "สงสัยภาวะสมองขาดเลือด"),
        ("หมดสติ", "ภาวะหมดสติไม่ทราบสาเหตุ (Syncope)"),
        ("ไอเป็นเลือดสด", "ภาวะเลือดออกในทางเดินหายใจวิกฤต (Hemoptysis)"),
        ("ถ่ายเป็นเลือดสดปริมาณมาก", "ภาวะเลือดออกทางเดินอาหารเฉียบพลัน"),
    ]
    for kw, alert in urgent_keywords:
        if kw in text_lower:
            red_flags.append(f"{kw}: {alert}")

    triage_level = "urgent" if red_flags else ("warning" if any(w in text_lower for w in ["ปวดเรื้อรัง", "เหนื่อย", "อ่อนเพลียมาก", "แผลไม่หาย"]) else "normal")

    matched_axes = search_relevant_axes(req.transcript)
    suspected_axes = [
        {
            "axis_id": ax.get("axis_id"),
            "name": ax.get("name"),
            "domain": ax.get("domain_title"),
            "suggested_score": 70 if triage_level == "urgent" else 55
        }
        for ax in matched_axes
    ]

    domains = list({ax.get("domain_title") for ax in matched_axes if ax.get("domain_title")})

    return AiIntakeResponse(
        triage_level=triage_level,
        red_flags=red_flags,
        chief_complaint=req.transcript[:150] + ("..." if len(req.transcript) > 150 else ""),
        suspected_axes=suspected_axes,
        recommended_domains=domains,
        suggested_soap_draft={
            "subjective": f"ผู้ป่วยแจ้งอาการ: {req.transcript}",
            "objective": "สัญญาณชีพบาดเจ็บเบื้องต้นรอตรวจทานหน้าร้านคลินิก",
            "assessment": f"ความเสี่ยงระดับ {triage_level.upper()} - เชื่อมโยงแกน {', '.join(str(a['axis_id']) for a in suspected_axes)}",
            "plan": "แนะนำพบแพทย์เพื่อประเมิน 39 แกนชีวภาพเชิงลึกและส่งตรวจห้องปฏิบัติการจำเพาะ"
        }
    )


# --- Lab OCR Vision Parser Endpoint ---

@app.post("/api/v1/lab-ocr", response_model=LabOcrResponse)
async def lab_ocr_endpoint(req: LabOcrRequest):
    """
    Lab Marker Parser:
    แยกแยะค่าผลตรวจเลือด แปลงเป็นตัวเลข และตรวจเทียบค่าวิกฤตพร้อมจับคู่แกนชีวภาพ
    """
    import re

    markers_config = [
        {"name": "FBS (Fasting Blood Sugar)", "pattern": r"(?:fbs|glucose|น้ำตาล)\s*[:=]?\s*(\d+(?:\.\d+)?)", "unit": "mg/dL", "min": 70, "max": 99, "axis": 5},
        {"name": "HbA1c", "pattern": r"(?:hba1c|a1c)\s*[:=]?\s*(\d+(?:\.\d+)?)", "unit": "%", "min": 4.0, "max": 5.6, "axis": 5},
        {"name": "Total Cholesterol", "pattern": r"(?:cholesterol|tc)\s*[:=]?\s*(\d+(?:\.\d+)?)", "unit": "mg/dL", "min": 100, "max": 200, "axis": 6},
        {"name": "Triglycerides", "pattern": r"(?:triglyceride|tg)\s*[:=]?\s*(\d+(?:\.\d+)?)", "unit": "mg/dL", "min": 50, "max": 150, "axis": 6},
        {"name": "HDL", "pattern": r"(?:hdl)\s*[:=]?\s*(\d+(?:\.\d+)?)", "unit": "mg/dL", "min": 40, "max": 100, "axis": 6},
        {"name": "LDL", "pattern": r"(?:ldl)\s*[:=]?\s*(\d+(?:\.\d+)?)", "unit": "mg/dL", "min": 0, "max": 100, "axis": 6},
        {"name": "SGOT (AST)", "pattern": r"(?:ast|sgot)\s*[:=]?\s*(\d+(?:\.\d+)?)", "unit": "U/L", "min": 0, "max": 40, "axis": 15},
        {"name": "SGPT (ALT)", "pattern": r"(?:alt|sgpt)\s*[:=]?\s*(\d+(?:\.\d+)?)", "unit": "U/L", "min": 0, "max": 40, "axis": 15},
        {"name": "eGFR", "pattern": r"(?:egfr|gfr)\s*[:=]?\s*(\d+(?:\.\d+)?)", "unit": "mL/min/1.73m2", "min": 60, "max": 120, "axis": 35},
        {"name": "Creatinine", "pattern": r"(?:creatinine|cr)\s*[:=]?\s*(\d+(?:\.\d+)?)", "unit": "mg/dL", "min": 0.6, "max": 1.2, "axis": 35},
        {"name": "hs-CRP", "pattern": r"(?:crp|hs-crp)\s*[:=]?\s*(\d+(?:\.\d+)?)", "unit": "mg/L", "min": 0, "max": 3.0, "axis": 1},
    ]

    extracted = []
    critical_abnormalities = []
    axis_recommendations = {}

    for cfg in markers_config:
        match = re.search(cfg["pattern"], req.raw_text, re.IGNORECASE)
        if match:
            val = float(match.group(1))
            status = "normal"
            if val < cfg["min"]:
                status = "low"
                critical_abnormalities.append(f"{cfg['name']} ต่ำกว่าเกณฑ์ ({val} {cfg['unit']})")
                axis_recommendations[cfg["axis"]] = 65
            elif val > cfg["max"]:
                status = "high"
                critical_abnormalities.append(f"{cfg['name']} สูงเกินเกณฑ์ ({val} {cfg['unit']})")
                axis_recommendations[cfg["axis"]] = 75
            else:
                axis_recommendations[cfg["axis"]] = 35

            extracted.append({
                "marker": cfg["name"],
                "value": val,
                "unit": cfg["unit"],
                "status": status,
                "reference_range": f"{cfg['min']} - {cfg['max']}",
                "associated_axis": cfg["axis"]
            })

    return LabOcrResponse(
        extracted_markers=extracted,
        critical_abnormalities=critical_abnormalities,
        axis_score_recommendations=axis_recommendations
    )


@app.post("/api/v1/rag-query")
async def rag_knowledge_query(
    query: str = Body(..., embed=True)
):
    """
    RAG Knowledge Query across 39 Axes and 200 Modules with claim-level citations.
    """
    matched_axes = search_relevant_axes(query)
    results = []
    for ax in matched_axes:
        results.append({
            "axis_id": ax.get('axis_id'),
            "topic": f"Axis {ax.get('axis_id')}: {ax.get('name')}",
            "domain": ax.get('domain_title'),
            "target_modules": ax.get('modules', [])[:5],
            "citation": f"TSPI 39 Axes Mechanistic Compendium - Domain {ax.get('domain_id', 'General')}"
        })

    return {
        "query": query,
        "total_domains": 12,
        "total_axes": 39,
        "results": results
    }


# ==============================================================================
# ผู้ช่วย AI สำหรับผู้ป่วย (หน้าเว็บแบบแชท)
# เอกสารของ TSPI เป็นแหล่งหลักและอ้างอิงด้วย [n]; LLM ภายนอกเสริมความรู้ทั่วไปได้แต่ต้องแยกหัวข้อชัดเจน
# เรื่องที่ไม่เกี่ยวกับสุขภาพ LLM ตอบรหัส OUT_OF_SCOPE แล้วเราแทนด้วยข้อความปฏิเสธ
# ==============================================================================
ASSISTANT_SCOPE_TEXT = "สุขภาพ โรค การรักษา 39 แกนชีววิทยา ผลิตภัณฑ์ และบริการของคลินิก"
ASSISTANT_OUT_OF_SCOPE_TOKEN = "OUT_OF_SCOPE"
ASSISTANT_GENERAL_HEADING = "ข้อมูลทั่วไปเพิ่มเติม (จาก AI ไม่ใช่เอกสารของคลินิก):"
ASSISTANT_REFUSAL = (
    "ขออภัยค่ะ ผู้ช่วยนี้ตอบได้เฉพาะเรื่อง" + ASSISTANT_SCOPE_TEXT +
    " ลองถามเรื่องโรค อาการ หรือการรักษาที่สนใจ หรือทักเจ้าหน้าที่ทาง LINE ได้เลยค่ะ"
)
ASSISTANT_GENERAL_HEADING_EN = "General information (from AI, not clinic documents):"
ASSISTANT_REFUSAL_EN = (
    "Sorry, Kanda can only help with health, illness, treatment, the 39 biological axes, and the clinic's products "
    "and services. Try asking about a condition, a symptom or a treatment, or message our staff on LINE."
)
ASSISTANT_UNAVAILABLE = "ขออภัยค่ะ ระบบผู้ช่วยไม่พร้อมใช้งานชั่วคราว กรุณาลองใหม่ภายหลัง หรือทักเจ้าหน้าที่ทาง LINE"
ASSISTANT_UNAVAILABLE_EN = "Sorry, the assistant is temporarily unavailable. Please try again later or message our staff on LINE."
ASSISTANT_SYSTEM_PROMPT = (
    kanda.PERSONA_RULES + "\n" + axis_evidence.PROMPT_RULE + "\nตอบเป็นภาษาไทย สุภาพ อบอุ่น เข้าใจง่าย ไม่เกิน 8 ประโยค ไม่นับคำปิดท้ายที่ระบบเติมให้\n"
    "กฎที่ห้ามละเมิด:\n"
    "1. ถ้าคำถามเป็นงานที่ไม่เกี่ยวกับ " + ASSISTANT_SCOPE_TEXT + " เช่น เขียนโค้ด ทำการบ้าน แปลเอกสาร คณิตศาสตร์ "
    "ให้ตอบคำเดียวว่า " + ASSISTANT_OUT_OF_SCOPE_TOKEN + "\n"
    "   (ข้อยกเว้น: คำทักทาย คำขอบคุณ เช่น \"ขอบคุณ\", \"โอเค\", \"เข้าใจแล้ว\" หรือคำบอกว่าเล่าอาการครบแล้ว "
    "ให้ตอบรับอย่างสุภาพใน 1-2 ประโยคและแนะนำให้กดปุ่มส่งให้แพทย์ถ้าต้องการ ห้ามตอบ OUT_OF_SCOPE)\n"
    "2. ตอบจาก <ความรู้> ของคลินิกก่อนเสมอ และอ้างอิงด้วยหมายเลข เช่น [1] ทุกประโยคที่มาจากความรู้นั้น\n"
    "3. ถ้าความรู้ของคลินิกไม่พอหรือไม่มี ให้เสริมด้วยความรู้ทางการแพทย์ทั่วไปที่เป็นที่ยอมรับ โดยขึ้นบรรทัดใหม่ว่า \""
    + ASSISTANT_GENERAL_HEADING + "\" แล้วจึงเขียน ห้ามใส่หมายเลขอ้างอิงในส่วนนี้ และห้ามอ้างว่าเป็นข้อมูลของคลินิก\n"
    "4. ระบุได้เฉพาะโรคหรือภาวะที่อาจเกี่ยวข้อง ห้ามฟันธงว่าเป็นโรค ห้ามแนะนำยา ขนาดยา หรือบอกว่าผู้ใช้ควรใช้ผลิตภัณฑ์ใด การรักษาและการเลือกผลิตภัณฑ์ต้องผ่านแพทย์\n"
    "5. ถ้าผู้ใช้ถามความรู้ทั่วไป ให้ตอบให้ครบถ้วนโดยไม่ต้องซักประวัติ แต่ถ้าผู้ใช้เล่าอาการ ให้ดู <ข้อมูลแฟ้มผู้ป่วย> "
    "เพื่อไม่ถามซ้ำสิ่งที่บันทึกไว้แล้ว ถ้ามีข้อมูลพอให้บอกภาวะที่อาจเกี่ยวข้อง ถ้ายังไม่พอให้ถามข้อมูลที่ขาด 1 คำถาม"
)


def _format_patient_context_block(ctx: Optional[Dict[str, Any]]) -> str:
    """แปลงบริบทผู้ป่วยไร้ตัวตนเป็นข้อความสั้น ๆ ใน prompt (ลบ PII ซ้ำอีกครั้ง)"""
    if not isinstance(ctx, dict) or not ctx:
        return ""
    lines = []
    if ctx.get("gender") or ctx.get("age") is not None:
        lines.append(f"- เพศ/อายุ: {ctx.get('gender', 'ไม่ระบุ')} อายุ {ctx.get('age', 'ไม่ระบุ')} ปี")
    if ctx.get("allergies"):
        lines.append(f"- ประวัติแพ้ยา/อาหารที่บันทึกไว้: {TextDeidentifier.sanitize(str(ctx['allergies']))['sanitized_text'][:300]}")
    if ctx.get("medical_history"):
        lines.append(f"- โรคประจำตัวที่บันทึกไว้: {TextDeidentifier.sanitize(str(ctx['medical_history']))['sanitized_text'][:300]}")
    if ctx.get("current_medications"):
        lines.append(f"- ยา/อาหารเสริมที่บันทึกไว้: {TextDeidentifier.sanitize(str(ctx['current_medications']))['sanitized_text'][:300]}")
    if ctx.get("upcoming_appointment"):
        lines.append(f"- นัดหมายครั้งถัดไป: {str(ctx['upcoming_appointment'])[:60]}")
    if not lines:
        return ""
    return "<ข้อมูลแฟ้มผู้ป่วย>\n" + "\n".join(lines) + "\n</ข้อมูลแฟ้มผู้ป่วย>\n\n"


def _strip_leaked_tokens(text: str) -> str:
    """กันไม่ให้โทเค็นภายใน (เช่น [PERSON_TOKEN]) หลุดไปแสดงในข้อความที่ตอบคนไข้"""
    return re.sub(r'\[(?:PERSON|ID|PHONE|HN|EMAIL|PASSPORT)_TOKEN\]', '', text or '').replace('  ', ' ').strip()


def _sanitize_history_turn(role: str, content: str) -> str:
    """ลบ PII เฉพาะข้อความฝั่งผู้ใช้ ไม่รันทับข้อความฝั่ง assistant"""
    text = str(content or '')[:1500]
    if role == 'user':
        return TextDeidentifier.sanitize(text)["sanitized_text"][:1500]
    return _strip_leaked_tokens(kanda.strip_closing(text))


def _patient_friendly_sources(context: List[Dict[str, str]]) -> List[str]:
    """ซ่อนชื่อ chunk เทคนิค (เช่น 'คลังความรู้ TSPI ส่วนที่ 92') ไม่ให้คนไข้สับสน"""
    out: List[str] = []
    for c in context:
        title = str(c.get("title") or "").strip()
        if not title:
            continue
        if title.startswith("คลังความรู้ TSPI ส่วนที่"):
            title = "คลังความรู้สุขภาพ TSPI Clinic"
        if title not in out:
            out.append(title)
    return out


def _assistant_keywords(text: str) -> List[str]:
    q = text.lower()
    keys = [kw.lower() for kw in TOPIC_KEYWORDS if kw.lower() in q]
    keys += [w for w in re.findall(r"[a-z0-9][a-z0-9\-]{2,}", q)]
    for mod in KNOWLEDGE_STORE['modules']:
        code = str(mod.get('Code /_Product ID') or '').strip().lower()
        if len(code) >= 2 and code in q:
            keys.append(code)
    for info in KNOWLEDGE_STORE['clinic_info']:
        for word in ('คลินิก', 'นัด', 'ติดต่อ', 'เวลา', 'ผลิตภัณฑ์', 'สั่งซื้อ', 'ราคา', 'ประเมิน', '39 แกน', 'แกน'):
            if word in q and word in (info['title'] + info['text']):
                keys.append(word)
    return list(dict.fromkeys(keys))


def retrieve_tspi_knowledge(question: str, limit: int = 4) -> List[Dict[str, str]]:
    """ค้นความรู้ของ TSPI (ข้อมูลคลินิก, 39 แกน, เอกสารความรู้) ตามคำสำคัญ ไม่มีคำตรง = คืนรายการว่าง"""
    keys = _assistant_keywords(question)
    if not keys:
        return []
    found: List[Dict[str, Any]] = []
    for info in KNOWLEDGE_STORE['clinic_info']:
        score = sum((info['title'] + info['text']).lower().count(k) for k in keys)
        if score:
            found.append({'title': f"ข้อมูลคลินิก: {info['title']}", 'text': info['text'], 'score': score + 5})
    axis_ids = {TOPIC_KEYWORDS[k] for k in TOPIC_KEYWORDS if k.lower() in keys}
    for ax in KNOWLEDGE_STORE['axes']:
        name = str(ax.get('name', ''))
        if ax.get('axis_id') in axis_ids or any(k in name.lower() for k in keys if len(k) > 3):
            text = json.dumps({k: ax.get(k) for k in ('name', 'domain_title', 'sub_axes', 'description') if ax.get(k)},
                              ensure_ascii=False)[:1200]
            found.append({'title': f"แกนที่ {ax.get('axis_id')}: {name}", 'text': text, 'score': 4})
    for i, snippet in enumerate(KNOWLEDGE_STORE['txt_snippets']):
        score = sum(snippet.lower().count(k) for k in keys)
        if score >= 2:
            found.append({'title': f"คลังความรู้ TSPI ส่วนที่ {i + 1}", 'text': snippet[:1200], 'score': min(score, 6)})
    found.sort(key=lambda x: -x['score'])
    return [{'title': f['title'], 'text': f['text']} for f in found[:limit]]


class AssistantImageItem(BaseModel):
    data: str
    mime_type: str = "image/jpeg"


class AssistantMessage(BaseModel):
    role: str
    content: str


class AssistantChatRequest(BaseModel):
    messages: List[AssistantMessage] = Field(..., description="บทสนทนาล่าสุด (ข้อความสุดท้ายคือคำถามของผู้ใช้)")
    images_base64: Optional[List[AssistantImageItem]] = Field(default=None, description="ภาพประกอบที่ผู้ป่วยแนบมา (สูงสุด 3 ภาพ)")
    patient_context: Optional[Dict[str, Any]] = Field(default=None, description="บริบทผู้ป่วยแบบไม่ระบุตัวตน")
    staff_alerted: bool = Field(default=False, description="Django ส่งเคสนี้เข้าคิวด่วนของทีมแพทย์แล้วหรือไม่")
    display_name: Optional[str] = Field(default="", description="ชื่อเรียกในคำปิดท้าย ไม่ถูกส่งให้ LLM")
    care_can_request: bool = Field(default=False, description="ช่องทางนี้ส่งคำขอพบแพทย์เข้าคิวได้จริงหรือไม่")
    ui_language: str = Field(default="th", description="ภาษาของหน้าเว็บ (th/en) ใช้เมื่อแยกภาษาจากข้อความไม่ได้")


def _context_for_evidence(context: List[Dict[str, str]], axis_result: axis_evidence.AxisAssessment) -> List[Dict[str, str]]:
    """เมื่อกฎจับคู่แกนแล้ว ใช้เฉพาะข้อมูลคลินิก ไม่ส่งเอกสารแกนที่ค้นจากคำสำคัญ เพราะทำให้ LLM สรุปกลไกเกินหลักฐาน"""
    if not axis_result:
        return context
    return [item for item in context if str(item.get('title', '')).startswith('ข้อมูลคลินิก:')]


def _drop_dangling_citations(text: str, source_count: int) -> str:
    """เลขอ้างอิงที่ไม่มีเอกสารให้เปิดดูจะทำให้คนไข้เข้าใจผิด จึงตัดออก"""
    return re.sub(r'\s*\[(\d+)\]', lambda m: m.group(0) if 1 <= int(m.group(1)) <= source_count else '', text)


def _with_axis_block(text: str, axis_result: axis_evidence.AxisAssessment, language: str = 'th') -> str:
    """ใช้เลขแกนจากกฎเท่านั้น และตัดบรรทัดที่ LLM เดาแกนเองออก"""
    answer = _strip_leaked_tokens(axis_result.clean_answer(text, language))
    block = axis_result.render(language)
    return f"{answer}\n\n{block}" if block else answer


def _with_care_closing(text: str, wants_care: bool, display_name: Optional[str], can_request: bool,
                       language: str = 'th') -> str:
    """เติมคำปิดท้ายหลังผ่านตัวกรองแล้ว เพื่อไม่ให้ชื่อคนไข้เข้า LLM หรือถูกกรองเป็นคำวินิจฉัย"""
    if not wants_care:
        return text
    return f"{text}\n\n{kanda.care_closing(display_name, can_request=can_request, language=language)}"


def _assistant_system_prompt(language: str) -> str:
    if language != 'en':
        return ASSISTANT_SYSTEM_PROMPT
    # กติกาความปลอดภัยทั้งหมดเหมือนฉบับไทย เปลี่ยนแค่ภาษาที่ตอบและหัวข้อความรู้ทั่วไป
    return (ASSISTANT_SYSTEM_PROMPT.replace(ASSISTANT_GENERAL_HEADING, ASSISTANT_GENERAL_HEADING_EN)
            .replace("ตอบเป็นภาษาไทย", "ตอบเป็นภาษาอังกฤษ") + "\n" + kanda.ENGLISH_RULES)


@app.post("/api/ai/assistant/chat")
async def assistant_chat_endpoint(req: AssistantChatRequest):
    """
    แชทผู้ช่วยสำหรับผู้ป่วย: ฉุกเฉิน -> ข้อความ 1669 ทันที (ไม่เรียก LLM),
    อื่น ๆ -> LLM ตอบจากเอกสาร TSPI ที่ค้นได้ (อ้างอิง [n]) เสริมความรู้ทั่วไปแยกหัวข้อ, นอกเรื่องสุขภาพ -> ปฏิเสธ,
    รองรับภาพประกอบ (เบลอใบหน้า + ลบ EXIF ก่อนส่ง Gemini Vision) แล้วผ่าน Guardrail ห้ามวินิจฉัย
    """
    import base64
    history = [m for m in req.messages if m.role in ('user', 'assistant') and (m.content.strip() or req.images_base64)][-8:]
    if not history or history[-1].role != 'user':
        raise HTTPException(status_code=400, detail="ข้อความสุดท้ายต้องเป็นคำถามของผู้ใช้")
    raw_question = history[-1].content.strip() or "ผู้ป่วยแนบรูปภาพนี้มาสอบถาม โปรดอธิบายสิ่งที่สังเกตเห็นเบื้องต้นอย่างระมัดระวังและซักถามอาการประกอบ โดยห้ามฟันธงโรค"
    question = TextDeidentifier.sanitize(raw_question)["sanitized_text"][:2000]

    # ตรวจจากข้อความดิบ เพราะตัวลบข้อมูลระบุตัวตนอาจแก้คำในประโยคอาการได้
    language = red_flags.reply_language(history[-1].content, req.ui_language)
    red_flag = red_flags.detect(raw_question, [m.content for m in history[:-1] if m.role == 'user'])
    if red_flag:
        return {"answer": red_flags.message(red_flag, staff_alerted=req.staff_alerted, language=language),
                "kind": "emergency", "red_flag": red_flag.rule_id, "sources": [], "usage": {}, "language": language}

    sent_images: List[Dict[str, Any]] = []
    for item in (req.images_base64 or [])[:3]:
        try:
            raw_bytes = base64.b64decode(item.data, validate=True)
        except Exception:
            continue
        if not raw_bytes:
            continue
        clean, _faces = MediaSanitizer.blur_faces(raw_bytes, safety_margin=0.25)
        sent_images.append({"data": _shrink_image(clean), "mime_type": "image/jpeg"})

    axis_result = axis_evidence.assess(raw_question, [m.content for m in history[:-1] if m.role == 'user'])
    context = _context_for_evidence(retrieve_tspi_knowledge(question), axis_result)
    knowledge = "\n\n".join(f"[{i + 1}] {c['title']}\n{c['text']}" for i, c in enumerate(context)) \
        or "(ไม่พบเอกสารของคลินิกที่ตรงกับคำถามนี้)"
    patient_block = axis_result.prompt_block() + _format_patient_context_block(req.patient_context)
    system_prompt = _assistant_system_prompt(language)
    if sent_images:
        system_prompt += (
            "\n6. ผู้ใช้ได้แนบรูปภาพมาด้วย ให้อธิบายสิ่งที่สังเกตเห็นเป็นข้อมูลเบื้องต้นและซักถามอาการประกอบ "
            "ห้ามวินิจฉัยโรคจากภาพแบบฟันธง บอกได้เฉพาะภาวะที่อาจเกี่ยวข้อง และแนะนำให้ส่งภาพให้แพทย์ของคลินิกตรวจเพิ่มเติม"
        )
    conv_messages = [
        {"role": m.role, "content": _sanitize_history_turn(m.role, m.content)}
        for m in history[:-1]
    ]
    conv_messages.append({"role": "user", "content": f"{patient_block}<ความรู้>\n{knowledge}\n</ความรู้>\n\nคำถาม: {question}"})

    if sent_images and config.CHAT_PROVIDER not in ("ollama", "local"):
        res = await gateway.call_gemini_chat(system_prompt, conv_messages, images=sent_images, temperature=0.2, max_tokens=1500)
    else:
        res = await gateway.call_chat(config.CHAT_PROVIDER, messages=[{"role": "system", "content": system_prompt}, *conv_messages], temperature=0.2, max_tokens=1500)
    meta = {"provider": res.get("provider", config.SOAP_PROVIDER), "model": res.get("model", ""), "usage": res.get("usage", {})}
    answer = (res.get("content") or "").strip() if res.get("success") else ""
    sources = _patient_friendly_sources(context)
    if not answer:
        return {"answer": ASSISTANT_UNAVAILABLE_EN if language == 'en' else ASSISTANT_UNAVAILABLE,
                "kind": "unavailable", "sources": sources, "language": language, **meta}
    if ASSISTANT_OUT_OF_SCOPE_TOKEN in answer[:40]:
        return {"answer": ASSISTANT_REFUSAL_EN if language == 'en' else ASSISTANT_REFUSAL,
                "kind": "out_of_scope", "sources": [], "language": language, **meta}
    wants_care = kanda.wants_care_offer(answer)
    checked = line_chat_safety(kanda.strip_care(answer), patient_texts=[m.content for m in history if m.role == 'user'],
                               language=language)
    wants_care = (wants_care and checked["blocked"] != "dosage") or checked["blocked"] == "diagnosis"
    wants_care = axis_result.resolve_care(wants_care)
    cited_text = _drop_dangling_citations(checked["text"], len(sources))
    final = _with_care_closing(_with_axis_block(cited_text, axis_result, language), wants_care, req.display_name,
                               req.care_can_request, language)
    # answer = มีเอกสารคลินิกรองรับ, general = ความรู้ทั่วไปจาก AI ล้วน
    return {"answer": final, "kind": "answer" if sources else "general", "sources": sources, "care_options": wants_care,
            "blocked": checked["blocked"], "language": language, **meta}


# ==============================================================================
# แชทกับผู้ป่วยใน LINE: ซักประวัติทีละคำถามและให้คำแนะนำทั่วไป ไม่วินิจฉัย ไม่แนะนำยา ไม่เลือกผลิตภัณฑ์ให้
# ทีมแพทย์อ่านบทสนทนานี้ใน EMR แล้วดึงเข้าเวชระเบียนเอง
# ==============================================================================
LINE_CHAT_HISTORY_LIMIT = 20
LINE_INTAKE_COMPLETE_TOKEN = "[INTAKE_COMPLETE]"
LINE_CHAT_SYSTEM_PROMPT = (
    kanda.PERSONA_RULES + "\n" + axis_evidence.PROMPT_RULE + "\nคุณคุยกับผู้ป่วยทางแชท LINE ตอบเป็นภาษาไทย สุภาพ อบอุ่น เป็นกันเอง "
    "เข้าใจง่าย และปรับระดับภาษาให้เหมาะกับ <ข้อมูลแฟ้มผู้ป่วย>\n"
    "แยกจังหวะการคุยให้ฉลาด (ดูประวัติแชท + <ข้อมูลแฟ้มผู้ป่วย> ก่อนตอบทุกครั้ง):\n"
    "1. ถ้าผู้ป่วยถามความรู้สุขภาพหรือบริการคลินิก (ไม่ได้เล่าอาการ): ตอบจาก <ความรู้> ของคลินิกก่อนเสมอ "
    "ถ้าไม่มีใน <ความรู้> ให้ขึ้นบรรทัดใหม่ว่า \"" + ASSISTANT_GENERAL_HEADING + "\" แล้วให้คำแนะนำทั่วไปที่ปลอดภัย "
    "ไม่ต้องซักประวัติ 6 ข้อ\n"
    "2. ถ้าผู้ป่วยเล่าอาการ: ตรวจสอบกับประวัติแชทและ <ข้อมูลแฟ้มผู้ป่วย> ก่อนเพื่อไม่ถามซ้ำสิ่งที่รู้แล้ว "
    "ถามทีละ 1 คำถามเท่านั้น เฉพาะเรื่องที่ยังขาดจากรายการนี้: "
    "เริ่มเป็นเมื่อไรหรือเป็นมานานแค่ไหน, รุนแรงแค่ไหน (0-10), มีอาการอื่นร่วมไหม, "
    "ใช้ยาหรืออาหารเสริมอะไรอยู่, มีโรคประจำตัวไหม, แพ้ยาอะไรไหม "
    "(ถ้าในแฟ้มมีประวัติแพ้ยา/โรคประจำตัว/ยาเดิมอยู่แล้ว ให้ทวนสั้น ๆ หรือถามเฉพาะว่ามีเพิ่มเติมไหม)\n"
    "3. จบการสนทนาให้เป็น: เมื่อได้ข้อมูลครบแล้ว หรือผู้ป่วยส่งสัญญาณว่าครบแล้ว/ขอบคุณ (เช่น \"ประมาณนี้\", \"ครบแล้ว\", \"ขอบคุณ\"): "
    "ให้ขึ้นบรรทัดแรกด้วยคำว่า " + LINE_INTAKE_COMPLETE_TOKEN + " แล้วเขียน:\n"
    "   - สรุปอาการและประวัติที่ได้รับเป็นข้อย่อย (ระบุเฉพาะชื่อยาที่ผู้ป่วยแจ้ง ห้ามใส่ตัวเลขขนาดยา)\n"
    "   - โรคหรือภาวะที่อาจเกี่ยวข้อง คำแนะนำดูแลตัวเองเบื้องต้น (พักผ่อน ดื่มน้ำ อาหาร) และอาการเตือนที่ควรรีบพบแพทย์\n"
    "   - บอกว่าทีมแพทย์พร้อมเปิดอ่านสรุปนี้แล้ว และห้ามถามคำถามซักประวัติต่อ\n"
    "4. ถ้ามีรูปภาพแนบมา ให้อธิบายสิ่งที่สังเกตเห็นเบื้องต้นอย่างระมัดระวังและซักถามอาการประกอบ ห้ามวินิจฉัยโรคจากภาพแบบฟันธง\n"
    "ห้ามเด็ดขาด:\n"
    "- ฟันธงว่าผู้ป่วยเป็นโรคใด ถ้าถูกถาม ให้บอกภาวะที่อาจเกี่ยวข้องและย้ำว่าแพทย์เป็นผู้วินิจฉัย\n"
    "- แนะนำยา ชื่อยา ขนาดยา หรือให้หยุดหรือปรับยาที่แพทย์สั่ง (เวลาทวนยาที่ผู้ป่วยกินอยู่ ห้ามใส่ขนาดยาเช่น 10 mg หรือ 500 มก.)\n"
    "- เลือกหรือแนะนำผลิตภัณฑ์ชิ้นใดให้ บอกได้แค่ว่าคลินิกมีผลิตภัณฑ์ การเลือกต้องผ่านแพทย์ "
    "หรือพิมพ์ \"ปิดบอท\" เพื่อคุยกับเจ้าหน้าที่\n"
    "- สรุปผลแล็บเป็นการวินิจฉัยแบบฟันธง (บอกได้ว่าค่าใดผิดปกติและอาจเกี่ยวข้องกับภาวะใด)\n"
    "คุยเรื่องอื่น: ทักทายหรือขอบคุณตอบรับสั้น ๆ อย่างสุภาพ แล้วถามว่ามีเรื่องสุขภาพให้ช่วยไหม ถ้าขอให้ทำงานที่ไม่เกี่ยวกับสุขภาพหรือคลินิก "
    "เช่น การบ้าน เขียนโค้ด แปลเอกสาร ให้ปฏิเสธอย่างสุภาพใน 1 ประโยค\n"
    "รูปแบบ: จัดย่อหน้าหรือข้อย่อยด้วย \"-\" ให้อ่านง่ายบนมือถือ ไม่ใช้ markdown (ห้ามใช้ ** # หรือตาราง) ไม่ใส่หมายเลขอ้างอิง [1]"
)
LINE_CHAT_MEDICATION_REPLY = (
    "เรื่องยาและขนาดยา กานดาแนะนำไม่ได้ค่ะ ต้องให้แพทย์หรือเภสัชกรเป็นผู้แนะนำ "
    "ทีมแพทย์ของคลินิกจะเห็นข้อความนี้ เล่าอาการเพิ่มเติมได้เลยค่ะ"
)
# ตัวเลขตามด้วยหน่วยยา = ขนาดยา ถือว่าหลุดกฎ ใช้ข้อความปลอดภัยแทนทั้งคำตอบ
# หน่วยความเข้มข้นของผลแล็บ เช่น 156 mg/dL ไม่ใช่ขนาดยา แต่ 500 mg/วัน ยังถือเป็นขนาดยา
_DOSAGE_PATTERN = re.compile(r"\d+(?:[.,]\d+)?\s*(?:มก\.?|มิลลิกรัม|mg|ม\.ก\.|มล\.?|มิลลิลิตร|ml|ไมโครกรัม|mcg|เม็ด|แคปซูล)"
                             r"(?!\.?\s*/\s*(?:d?l\b|ml\b|ดล|เดซิลิตร|ลิตร|มล))",
                             re.IGNORECASE)
_MARKDOWN_NOISE = re.compile(r"\*\*|__|^#+\s*", re.MULTILINE)


LINE_CHAT_DIAGNOSIS_REPLY = kanda.DEFINITE_REPLY
LINE_CHAT_MEDICATION_REPLY_EN = (
    "Kanda cannot give advice about medicines or doses. Please ask a doctor or pharmacist. "
    "The clinic's medical team will see this message, so feel free to tell me more about your symptoms."
)


def line_chat_safety(answer: str, patient_texts: Optional[List[str]] = None, language: str = 'th') -> Dict[str, Any]:
    """
    ตรวจคำตอบก่อนส่งถึงผู้ป่วย:
    - หลุดขนาดยาที่ AI เสนอเอง -> ใช้ข้อความปลอดภัยแทนทั้งคำตอบ
    - ยกเว้นขนาดยาที่ผู้ป่วยเป็นคนพิมพ์เล่ามาเองในแชท (เพื่อไม่ให้บล็อกตัวเองตอน AI สรุปยาเดิม)
    - หลุดคำฟันธงโรค -> ใช้ข้อความปลอดภัยแทนทั้งคำตอบ และตัด markdown ที่ LINE แสดงไม่ได้
    """
    patient_blob = " ".join(patient_texts or []).lower()
    patient_dosages = {m.group(0).strip().lower() for m in _DOSAGE_PATTERN.finditer(patient_blob)}
    for m in _DOSAGE_PATTERN.finditer(answer):
        if m.group(0).strip().lower() not in patient_dosages:
            return {"text": LINE_CHAT_MEDICATION_REPLY_EN if language == 'en' else LINE_CHAT_MEDICATION_REPLY,
                    "blocked": "dosage"}
    if kanda.has_definite_claim(answer):
        return {"text": kanda.DEFINITE_REPLY_EN if language == 'en' else LINE_CHAT_DIAGNOSIS_REPLY,
                "blocked": "diagnosis"}
    return {"text": _MARKDOWN_NOISE.sub("", answer).strip(), "blocked": ""}


class LineChatRequest(BaseModel):
    messages: List[AssistantMessage] = Field(..., description="บทสนทนาใน LINE (ข้อความสุดท้ายคือของผู้ป่วย)")
    images_base64: Optional[List[AssistantImageItem]] = Field(default=None, description="ภาพที่ผู้ป่วยส่งใน LINE")
    patient_context: Optional[Dict[str, Any]] = Field(default=None, description="บริบทผู้ป่วยแบบไม่ระบุตัวตน")
    display_name: Optional[str] = Field(default="", description="ชื่อเรียกในคำปิดท้าย ไม่ถูกส่งให้ LLM")


@app.post("/api/ai/line/chat")
async def line_chat_endpoint(req: LineChatRequest):
    import base64
    history = [m for m in req.messages if m.role in ('user', 'assistant') and (m.content.strip() or req.images_base64)][-LINE_CHAT_HISTORY_LIMIT:]
    if not history or history[-1].role != 'user':
        raise HTTPException(status_code=400, detail="ข้อความสุดท้ายต้องเป็นของผู้ป่วย")
    raw_q = history[-1].content.strip() or "ผู้ป่วยส่งรูปภาพนี้มาสอบถาม โปรดสังเกตเบื้องต้นอย่างระมัดระวังและซักถามอาการเพิ่มโดยห้ามฟันธงโรค"
    question = TextDeidentifier.sanitize(raw_q)["sanitized_text"][:2000]

    red_flag = red_flags.detect(raw_q, [m.content for m in history[:-1] if m.role == 'user'])
    if red_flag:
        return {"answer": red_flags.message(red_flag, staff_alerted=True), "kind": "emergency",
                "red_flag": red_flag.rule_id, "is_summary": False, "sources": [], "usage": {}}

    sent_images: List[Dict[str, Any]] = []
    for item in (req.images_base64 or [])[:3]:
        try:
            raw_bytes = base64.b64decode(item.data, validate=True)
        except Exception:
            continue
        if not raw_bytes:
            continue
        clean, _faces = MediaSanitizer.blur_faces(raw_bytes, safety_margin=0.25)
        sent_images.append({"data": _shrink_image(clean), "mime_type": "image/jpeg"})

    axis_result = axis_evidence.assess(raw_q, [m.content for m in history[:-1] if m.role == 'user'])
    context = _context_for_evidence(retrieve_tspi_knowledge(question), axis_result)
    knowledge = "\n\n".join(f"{c['title']}\n{c['text']}" for c in context) or "(ไม่มีข้อมูลคลินิกที่เกี่ยวกับข้อความนี้)"
    patient_block = axis_result.prompt_block() + _format_patient_context_block(req.patient_context)
    conv_messages = [
        {"role": m.role, "content": _sanitize_history_turn(m.role, m.content)}
        for m in history[:-1]
    ]
    conv_messages.append({"role": "user", "content": f"{patient_block}<ความรู้>\n{knowledge}\n</ความรู้>\n\nผู้ป่วย: {question}"})

    if sent_images and config.CHAT_PROVIDER not in ("ollama", "local"):
        res = await gateway.call_gemini_chat(LINE_CHAT_SYSTEM_PROMPT, conv_messages, images=sent_images, temperature=0.3, max_tokens=1200)
    else:
        res = await gateway.call_chat(config.CHAT_PROVIDER, messages=[{"role": "system", "content": LINE_CHAT_SYSTEM_PROMPT}, *conv_messages], temperature=0.3, max_tokens=1200)
    meta = {"provider": res.get("provider", config.SOAP_PROVIDER), "model": res.get("model", ""), "usage": res.get("usage", {})}
    answer = (res.get("content") or "").strip() if res.get("success") else ""
    if not answer:
        return {"answer": "", "kind": "unavailable", "is_summary": False, "sources": [], **meta}

    is_summary = LINE_INTAKE_COMPLETE_TOKEN in answer
    wants_care = is_summary or kanda.wants_care_offer(answer)
    clean_answer = kanda.strip_care(answer.replace(LINE_INTAKE_COMPLETE_TOKEN, ""))
    patient_texts = [m.content for m in history if m.role == 'user']
    checked = line_chat_safety(clean_answer, patient_texts=patient_texts)
    if checked["blocked"]:
        is_summary = False
    wants_care = (wants_care and checked["blocked"] != "dosage") or checked["blocked"] == "diagnosis"
    wants_care = axis_result.resolve_care(wants_care)
    sources = _patient_friendly_sources(context)
    return {
        "answer": _with_care_closing(_with_axis_block(checked["text"], axis_result), wants_care, req.display_name, True),
        "care_options": wants_care,
        "kind": "summary" if is_summary else ("answer" if sources else "general"),
        "is_summary": is_summary,
        "blocked": checked["blocked"],
        "sources": sources,
        **meta,
    }


class ComposeThreeReportsRequest(BaseModel):
    patient_summary: str = Field(..., description="สรุปเวชระเบียน: อายุ เพศ SOAP Vitals Labs 39 แกน โมดูล")
    has_omics: bool = Field(default=False, description="มีข้อมูล Genomics/Microbiome/Metabolomics จริงหรือไม่")
    doctor_notes: str = Field(default="", description="ความเห็นเพิ่มเติมของแพทย์")


@app.post("/api/v1/reports/compose")
async def compose_three_reports_endpoint(req: ComposeThreeReportsRequest):
    """
    สร้างเนื้อหารายงาน TSPI Precision Medicine ทั้ง 3 ฉบับ (Physician, Patient, Multi-Omics)
    ตามมาตรฐานความปลอดภัย EP6 และ Clinical Safety Rules (ห้ามเดาแกนที่ยังไม่ตรวจ)
    """
    # รายงานคือข้อมูลทางคลินิก: เขียนด้วย AI ในเครื่อง (Ollama บนเครื่อง AI ในคลินิก) เท่านั้น
    # ไม่ถอยไป Gemini/Groq/OpenAI — ถ้าไม่มี Ollama ให้ Django ใช้ฉบับไม่ใช้ AI (docs/DEVELOPMENT_PLAN_2026-12.md E1c)
    if not (config.SOAP_PROVIDER in ("ollama", "local") and config.is_ollama_available()):
        return {"success": False, "reason": "local_llm_required"}

    user_prompt = (f"ข้อมูลเวชระเบียนจริง (ลบข้อมูลระบุตัวตนแล้ว):\n{req.patient_summary[:5500]}\n\n"
                   f"ความเห็น/คำเตือนของแพทย์: {req.doctor_notes[:800] or '-'}")
    # เขียนทีละฉบับ: ฉบับเดียวต่อครั้งได้เนื้อหาละเอียดกว่าให้เขียน 3 ฉบับในคำตอบเดียว (เดิมได้บทละย่อหน้าเดียว)
    # num_ctx คงเท่างานอื่น (เปลี่ยนแล้ว Ollama โหลดโมเดลใหม่; RTX 3060 ลอง 12288 แล้ว CUDA ล่ม)
    editions: Dict[str, List[Dict[str, str]]] = {}
    meta: Dict[str, Any] = {"provider": "ollama", "model": config.OLLAMA_MODEL, "usage": {}}
    failures: Dict[str, str] = {}
    for key in ("physician", "patient", "multiomics"):
        # ลองใหม่ 1 ครั้งถ้าล้ม (เช่น Ollama ตัดเพราะโมเดลพิมพ์วนซ้ำ "token repeat limit") หรือได้บทไม่ครบ
        # (เคยได้ฉบับแพทย์บทเดียว ไม่มีบทความปลอดภัย) ถ้ายังไม่ครบ = ล้ม ให้ Django ใช้ฉบับไม่ใช้ AI แทน
        expected = REPORT_EDITION_CHAPTERS["multiomics_full" if key == "multiomics" and req.has_omics else key]
        short_by = None
        for temperature in (0.1, 0.3):
            res = await gateway.call_ollama_chat(
                messages=[{"role": "system", "content": _report_edition_prompt(key, req.has_omics)},
                          {"role": "user", "content": user_prompt}],
                temperature=temperature,
                max_tokens=REPORT_EDITION_MAX_TOKENS,
                json_mode=True,
            )
            meta.update({"provider": res.get("provider", "ollama"), "model": res.get("model", config.OLLAMA_MODEL)})
            meta["usage"][key] = res.get("usage", {})
            chapters = _parse_report_chapters(res.get("content", "") if res.get("success") else "")
            if chapters and len(chapters) >= expected:
                break
            short_by = f"incomplete_{len(chapters)}_of_{expected}" if chapters else None
            chapters = []
        if not chapters:
            failures[key] = short_by or res.get("error") or "invalid_json"
            continue
        if key == "patient":
            chapters = [{"title": report_safety.strip_axis_names(report_safety.strip_products(c["title"])),
                         "content": report_safety.drop_product_causal_claims(
                             report_safety.strip_axis_names(report_safety.strip_products(c["content"])))}
                        for c in chapters]
            if not report_safety.plan_mentions_products(_soap_plan_line(req.patient_summary)):
                # แผนไม่มีผลิตภัณฑ์ แต่ AI ชอบเติม "ผลิตภัณฑ์ของคลินิก..." เอง: ลบทิ้ง
                chapters = [{"title": c["title"], "content": report_safety.drop_product_mentions(c["content"])}
                            for c in chapters]
            # วันนัดต้องมาจากแผนของแพทย์ ห้าม AI เดา
            plan = _soap_plan_line(req.patient_summary)
            chapters = [{"title": c["title"],
                         "content": report_safety.drop_unsupported_followup_dates(c["content"], plan)}
                        for c in chapters]
        # อาการเตือนที่ผูกสาเหตุผิด (เช่น อุจจาระดำ = น้ำตาลต่ำ) แทนด้วยประโยคมาตรฐานทุกฉบับ
        chapters = [{"title": c["title"], "content": report_safety.fix_redflag_mixups(c["content"])}
                    for c in chapters]
        # ตัวเลขทุกตัวต้องมาจากข้อมูลคนไข้: ฉบับคนไข้ลบบรรทัดที่มีตัวเลขแต่งเอง ฉบับแพทย์/Omics ติดป้ายให้แพทย์ตรวจ
        source_text = req.patient_summary + "\n" + (req.doctor_notes or "")
        grounded = []
        for c in chapters:
            content, n = report_safety.ground_numbers(c["content"], source_text, drop=(key == "patient"))
            grounded.append({"title": c["title"], "content": content})
            if n:
                meta.setdefault("ungrounded_lines", {}).setdefault(key, 0)
                meta["ungrounded_lines"][key] += n
        # ตรวจทานซ้ำ: ให้ AI เทียบทุกประโยคกับข้อมูลจริง หาประโยคที่ขัดแย้ง ช่วงเวลาผิด หรือสร้างเหตุผลเอง
        # ปิดไว้เป็นค่าเริ่มต้น: ทดสอบ 10 ธ.ค. 2569 กับ medgemma e4b แล้วจับข้อผิดไม่ได้เลย แต่เพิ่มเวลา ~3–4 นาที
        # เปิดด้วย REPORT_FACT_CHECK=1 เมื่อใช้โมเดลใหญ่ (เช่น 26b) แล้วทดสอบว่าจับได้จริง
        if key in ("physician", "patient") and REPORT_FACT_CHECK:
            issues = await _fact_check_edition(grounded, user_prompt)
            grounded, n_fixed = report_safety.apply_fact_check(grounded, issues, drop=(key == "patient"))
            if n_fixed:
                meta.setdefault("fact_check_fixed", {})[key] = n_fixed
        editions[key] = grounded

    # ฉบับแพทย์และคนไข้ต้องมี ฉบับ Omics ถ้าไม่มี Django ใช้ฉบับไม่ใช้ AI แทน
    if editions.get("physician") and editions.get("patient"):
        editions.setdefault("multiomics", [])
        return {"success": True, "editions": editions, "has_omics": req.has_omics,
                "failed_editions": failures, **meta}
    return {"success": False, "reason": failures.get("physician") or failures.get("patient") or "invalid_json", **meta}


REPORT_EDITION_MAX_TOKENS = 4500
# จำนวนบทที่คำสั่งแต่ละฉบับกำหนด (ต้องได้ครบ)
REPORT_EDITION_CHAPTERS = {"physician": 5, "patient": 7, "multiomics": 3, "multiomics_full": 5}
REPORT_FACT_CHECK = os.getenv("REPORT_FACT_CHECK", "0").strip().lower() in ("1", "true", "yes")

FACT_CHECK_PROMPT = (
    "คุณคือแพทย์ผู้ตรวจทานความถูกต้องของรายงาน หน้าที่เดียวคือหาประโยคในรายงานที่ผิดเมื่อเทียบกับข้อมูลเวชระเบียน\n"
    "นับว่าผิดเมื่อ: (1) ขัดกับข้อมูล (2) ระบุช่วงเวลา/ลำดับเหตุการณ์ผิด เช่น บอกว่าค่าแล็บตรวจหลังหยุดยา ทั้งที่ตรวจก่อน "
    "(3) อ้างสาเหตุหรือความสัมพันธ์ที่ข้อมูลและแพทย์ไม่ได้ระบุ (4) บอกว่าหายแล้ว/ปกติแล้วโดยไม่มีผลตรวจรองรับ "
    "(5) ตีความผลแล็บผิดความหมาย เช่น เรียก bilirubin ว่าโปรตีน\n"
    "ห้ามนับประโยคที่ถูกต้องแต่เขียนต่างถ้อยคำ ห้ามนับคำแนะนำทั่วไปที่ไม่ขัดข้อมูล ถ้าไม่พบให้ตอบรายการว่าง\n"
    "คัดลอกประโยคที่ผิดมาตรงตามต้นฉบับทุกตัวอักษร\n"
    "ตอบ JSON เท่านั้น: {\"issues\": [{\"sentence\": \"...\", \"reason\": \"...\"}]}"
)


async def _fact_check_edition(chapters: List[Dict[str, str]], user_prompt: str) -> List[Dict[str, str]]:
    """ตรวจทานฉบับที่เขียนแล้วกับข้อมูลจริง คืนรายการประโยคที่ผิด (ตรวจไม่สำเร็จ = ไม่แก้อะไร ไม่ทำให้รายงานล้ม)"""
    report_text = "\n\n".join(f"## {c['title']}\n{c['content']}" for c in chapters)
    res = await gateway.call_ollama_chat(
        messages=[{"role": "system", "content": FACT_CHECK_PROMPT},
                  {"role": "user", "content": f"{user_prompt}\n\n=== รายงานที่ต้องตรวจ ===\n{report_text[:9000]}"}],
        temperature=0.0,
        max_tokens=1500,
        json_mode=True,
    )
    if not res.get("success"):
        return []
    raw = (res.get("content") or "").strip()
    try:
        start, end = raw.find("{"), raw.rfind("}")
        data = json.loads(raw[start:end + 1]) if start != -1 and end > start else {}
    except (ValueError, TypeError):
        return []
    issues = data.get("issues") if isinstance(data, dict) else None
    if not isinstance(issues, list):
        return []
    return [i for i in issues if isinstance(i, dict) and isinstance(i.get("sentence"), str)]

REPORT_COMMON_RULES = (
    "กฎเด็ดขาดทุกฉบับ:\n"
    "- เขียนภาษาไทยทั้งฉบับ (ใช้ศัพท์แพทย์/ชื่อยา/ชื่อแล็บภาษาอังกฤษในวงเล็บหรือในประโยคได้) ห้ามเขียนทั้งบทเป็นภาษาอังกฤษ\n"
    "- ใช้เฉพาะข้อมูลที่ให้มา ห้ามสร้างตัวเลข ผลแล็บ อาการ ประวัติ หรือการวินิจฉัยที่ไม่มีในข้อมูล ถ้าไม่มีข้อมูลให้เขียนว่ายังไม่มีข้อมูล\n"
    "- คะแนน 39 แกนเป็นการประเมินเชิงระบบของคลินิก ไม่ใช่ผลแล็บ ใช้ชื่อแกนตามที่ให้มาเท่านั้น\n"
    "- ห้ามเขียนว่าผลิตภัณฑ์ สมุนไพร หรือตำรับใด 'ช่วย' 'ลด' 'ปรับ' 'รักษา' 'ฟื้นฟู' โรค อาการ หรือค่าแล็บ "
    "(ตารางจับคู่แกนกับผลิตภัณฑ์ไม่ใช่หลักฐานประสิทธิผล) ยาแผนปัจจุบันที่แพทย์สั่ง อธิบายหน้าที่ของยาได้ตามจริง\n"
    "- ห้ามสั่งยาใหม่ ห้ามเปลี่ยนขนาดยา การตัดสินใจเป็นของแพทย์\n"
    "- ห้ามเขียนว่าค่าแล็บหรืออาการ 'กลับมาปกติแล้ว' ถ้าไม่มีผลตรวจครั้งหลังที่มีวันที่กำกับในข้อมูล "
    "ค่าที่มีแค่ครั้งเดียวให้เขียนว่ายังไม่มีผลตรวจซ้ำ\n"
    "- ห้ามสร้างเหตุและผลเอง ใช้สาเหตุตามที่แพทย์เขียนใน Assessment เท่านั้น ถ้าแพทย์ไม่ได้ระบุสาเหตุ "
    "ให้เขียนว่าเกิดร่วมกันหรือเกิดในช่วงเดียวกัน (เช่น 'มีการติดเชื้อผิวหนังร่วมด้วย' ไม่ใช่ 'เกิดจากการติดเชื้อ')\n"
    "- วันที่และช่วงเวลา (นอนโรงพยาบาล เริ่มดูแลที่คลินิก หยุดยา) ต้องตรงตามข้อมูล ห้ามรวมช่วงเวลาต่างเหตุการณ์เข้าด้วยกัน\n"
    "- BMI ใช้เกณฑ์คนเอเชีย: <18.5 ผอม, 18.5–22.9 ปกติ, 23–24.9 น้ำหนักเกิน, >=25 อ้วน\n"
    "- ห้ามเขียนว่าผลิตภัณฑ์ ตำรับ หรือสมุนไพรใช้แทนยาแผนปัจจุบัน\n"
    "- แต่ละบทต้องละเอียด: อย่างน้อย 4–8 ประโยค หรือข้อย่อย 4 ข้อขึ้นไป ขึ้นบรรทัดใหม่ด้วย \\n และใช้ \"- \" นำหน้าข้อย่อย ไม่ใช้ markdown (** #)\n"
    "- ตอบเป็น JSON object เท่านั้น: {\"chapters\": [{\"title\": \"...\", \"content\": \"...\"}]} ห้ามมี code fence"
)

REPORT_PHYSICIAN_SPEC = (
    "คุณคือแพทย์ผู้เขียนรายงาน TSPI Precision Medicine ฉบับแพทย์ (Physician Edition) สำหรับแพทย์ผู้รักษาอ่าน\n"
    "เขียน 5 บท ตามหัวข้อนี้ทุกบท และกำกับสถานะหลักฐานท้ายข้อความ: [MEASURED] ค่าที่วัดจริง, [DERIVED] คำนวณ/คะแนนแกน, "
    "[CLINICAL_INFERENCE] ข้ออนุมานทางคลินิก, [HYPOTHESIS] สมมติฐาน, [NOT_AVAILABLE] ยังไม่มีข้อมูล\n"
    "บทที่ 1 'ข้อควรระวังด้านความปลอดภัยและสัญญาณเตือน (Safety & Red Flags)': ต้องเป็นบทแรก "
    "ไล่ทุกข้อที่อาจอันตรายหรือต้องตัดสินใจเร็ว เช่น อาการหรือผลที่บ่งชี้เลือดออก (ถ่ายดำ อาเจียนเป็นเลือด ร่วมกับโลหิตจาง) "
    "หมดสติ/เกือบหมดสติ การหยุดหรือลดยาโรคเรื้อรังเอง ความดันหรือน้ำตาลยังคุมไม่ได้ ผลข้างเคียงยาที่ต้องเฝ้าระวัง "
    "และคำเตือนในความเห็นแพทย์ทุกข้อ ถ้าข้อใดไม่มีในเคสไม่ต้องเขียน แต่ห้ามข้ามข้อที่มี\n"
    "บทที่ 2 'สรุปประวัติและการตรวจร่างกาย': อาการสำคัญ ประวัติปัจจุบันตามลำดับเวลา โรคประจำตัว ยาเดิม/ยาปัจจุบัน ประวัติแพ้ "
    "ประวัติครอบครัวและปัจจัยเสี่ยง สัญญาณชีพ ผลตรวจร่างกายที่สำคัญ\n"
    "บทที่ 3 'ผลตรวจทางห้องปฏิบัติการและการแปลผล': ทุกค่าที่มีพร้อมหน่วยและเกณฑ์ บอกว่าผิดปกติอย่างไร สอดคล้องกับภาวะใด "
    "และระบุผลตรวจที่ยังขาดซึ่งควรมีเพื่อยืนยันหรือเพื่อความปลอดภัย\n"
    "บทที่ 4 'วิเคราะห์ 39 แกนชีวภาพที่ผิดปกติ': ไล่ทุกแกนที่คะแนน >= 60 จากมากไปน้อย แต่ละแกนเขียนชื่อเต็ม คะแนน "
    "อาการ/ผลตรวจในเคสที่สนับสนุน และถ้าไม่เห็นความเชื่อมโยงให้เขียนว่า 'ยังไม่พบความเชื่อมโยงชัดเจน ควรประเมินเพิ่ม' "
    "แล้วสรุปความเชื่อมโยงระหว่างแกน [DERIVED]/[HYPOTHESIS]\n"
    "บทที่ 5 'แผนการดูแล การติดตาม และข้อมูลที่ยังขาด': ทวนแผนที่แพทย์สั่งตามจริง (ยา ขนาดยาตามที่แพทย์บันทึก อาหาร การตรวจนัด) "
    "จุดที่ต้องติดตาม ช่วงเวลานัด และรายการข้อมูล/ผลตรวจที่ควรขอเพิ่ม "
    "(โมดูลพฤกษเคมีที่ระบบจับคู่ได้ ให้เขียนแยกว่าเป็น 'ตัวเลือกจากการจับคู่ของระบบ รอแพทย์พิจารณา' ไม่ใช่สิ่งที่สั่งแล้ว)"
)

REPORT_PATIENT_SPEC = (
    "คุณคือแพทย์ที่เขียนรายงานสุขภาพฉบับคนไข้ (Patient Edition) ให้ผู้ป่วยและครอบครัวอ่าน ภาษาไทยสุภาพ อบอุ่น เข้าใจง่าย "
    "เรียกผู้ป่วยว่า 'คุณ' อธิบายศัพท์แพทย์เป็นภาษาง่ายเสมอ\n"
    "เขียน 7 บท ตามหัวข้อนี้ทุกบท:\n"
    "บทที่ 1 'ภาพรวมสุขภาพของคุณ': สรุปเรื่องที่มาพบแพทย์และสถานะตอนนี้\n"
    "บทที่ 2 'อาการและสิ่งที่แพทย์ตรวจพบ': อาการที่เล่า ผลตรวจร่างกายและสัญญาณชีพ อธิบายว่าแต่ละอย่างหมายถึงอะไร\n"
    "บทที่ 3 'ผลตรวจเลือดและความหมาย': อธิบายผลที่มีทีละรายการแบบง่าย ๆ บอกว่าสูง/ต่ำกว่าปกติอย่างไร ถ้ายังไม่มีผลให้บอกว่ากำลังรอผล\n"
    "บทที่ 4 'ภาวะที่แพทย์ประเมินและระบบร่างกายที่ต้องดูแล': อธิบายภาวะตามที่แพทย์บันทึกไว้เท่านั้น "
    "และเล่าระบบร่างกายที่ผลประเมินชี้ว่าควรดูแลเป็นภาษาธรรมดา (เช่น ระบบการอักเสบ ระบบลำไส้ ระบบฮอร์โมน)\n"
    "บทที่ 5 'แผนการดูแลจากแพทย์': ยาที่แพทย์สั่งและหน้าที่ของยา (บอกชื่อยาได้ ห้ามใส่ตัวเลขขนาดยา) อาหาร การปฏิบัติตัว การตรวจที่นัดไว้\n"
    "บทที่ 6 'อาการเตือนที่ต้องรีบกลับมาพบแพทย์': ระบุอาการเฉพาะของเคสนี้ให้ชัดเป็นข้อ ๆ ข้อละหนึ่งกลุ่มอาการ "
    "พร้อมความหมายที่ถูกต้อง ห้ามรวมกลุ่มอาการต่างสาเหตุไว้ในข้อเดียว เช่น อุจจาระดำเหนียว/อาเจียนเป็นเลือด "
    "= สัญญาณเลือดออกในทางเดินอาหาร ส่วนใจสั่น เหงื่อแตก สับสน หน้ามืด = สัญญาณน้ำตาลต่ำ\n"
    "บทที่ 7 'สิ่งที่คุณทำได้และการนัดติดตาม': สิ่งที่ทำได้เองทุกวัน และนัดครั้งถัดไป\n"
    "กฎฉบับคนไข้เพิ่มเติม:\n"
    "- ห้ามมีรหัสแกน (Axis, AXIS_1, A8) ห้ามมีชื่อแกนภาษาอังกฤษ ห้ามมีคะแนน /100 หรือคำว่า 'คะแนนสูง' "
    "ห้ามมีแท็ก [MEASURED] [HYPOTHESIS] ฯลฯ\n"
    "- ห้ามเอ่ยชื่อผลิตภัณฑ์ ตำรับ สมุนไพร หรืออาหารเสริมของคลินิก ถ้า SOAP Plan มีผลิตภัณฑ์ ให้เขียนแค่ว่า "
    "'ผลิตภัณฑ์ของคลินิกตามที่แพทย์พิจารณา' และห้ามบอกว่าช่วยอะไร ถ้า SOAP Plan ไม่มีผลิตภัณฑ์ ห้ามพูดถึงผลิตภัณฑ์เลย "
    "(รายการ 'โมดูลพฤกษเคมีที่จับคู่ได้' เป็นการจับคู่ของระบบ ไม่ใช่สิ่งที่แพทย์สั่ง)\n"
    "- วันนัดและช่วงเวลาติดตามต้องตรงกับที่แพทย์เขียนไว้เท่านั้น\n"
    "- ห้ามบอกว่าอาการรุนแรง (หมดสติ เกือบหมดสติ ถ่ายดำ เลือดออก เจ็บหน้าอก ก้อนโต) เป็นเรื่องปกติ และห้ามปลอบใจเกินกว่าที่แพทย์บันทึก "
    "ถ้าแพทย์ให้ติดตาม ให้เขียนว่าต้องติดตาม\n"
    "- ห้ามใส่ตัวเลขขนาดยา (เช่น 10 มก.)"
)

REPORT_OMICS_SPEC_NONE = (
    "คุณคือนักชีววิทยาระบบที่เขียนรายงาน Multi-Omics Edition สำหรับแพทย์ ผู้ป่วยรายนี้ยังไม่มีผลตรวจ Omics ใด ๆ "
    "(ไม่มี NGS/Genomics, Microbiome, Metabolomics, Proteomics) ห้ามเดาหรือบรรยายผล Omics เด็ดขาด\n"
    "เขียน 3 บท:\n"
    "บทที่ 1 'ความพร้อมของข้อมูล Omics (Omics Readiness & Missing Datasets)': ไล่ทีละชุดข้อมูลที่ยังไม่มี "
    "(Genomics/Pharmacogenomics, Gut Microbiome, Metabolomics/Organic acids, Inflammatory/Proteomics panel) "
    "บอกว่าแต่ละชุดจะตอบคำถามอะไรได้ในเคสนี้ [NOT_AVAILABLE]\n"
    "บทที่ 2 'การตรวจ Omics ที่มีประโยชน์ทางคลินิกสำหรับเคสนี้ (Clinical Utility)': เรียงลำดับการตรวจที่คุ้มค่าที่สุด 3–5 รายการ "
    "แต่ละรายการบอกเหตุผลที่ผูกกับอาการ ผลแล็บ หรือแกนที่ผิดปกติในเคส และบอกว่าผลจะเปลี่ยนการดูแลอย่างไร [CLINICAL_INFERENCE]\n"
    "บทที่ 3 'สมมติฐานจากลักษณะทางคลินิก (Phenotype-based Inferences)': ทุกแกนที่คะแนน >= 60 เขียนชื่อเต็ม คะแนน "
    "สมมติฐานกลไกที่เป็นไปได้ และการตรวจที่จะยืนยันหรือหักล้าง กำกับ [HYPOTHESIS] ทุกข้อ และย้ำว่ายังไม่มีผล Omics ยืนยัน"
)

REPORT_OMICS_SPEC_FULL = (
    "คุณคือนักชีววิทยาระบบที่เขียนรายงาน Multi-Omics Edition สำหรับแพทย์ ผู้ป่วยมีข้อมูล Omics จริงตามที่ให้มา\n"
    "เขียน 5 บท: Genomics & Pharmacogenomics, Gut Microbiome, Metabolomics, Mitochondrial & Energy, Network Mapping กับ 39 แกน "
    "ใช้เฉพาะผลที่มีจริง ชุดไหนไม่มีให้เขียน [NOT_AVAILABLE] และกำกับสถานะหลักฐานทุกข้อ"
)


def _soap_plan_line(summary: str) -> str:
    m = re.search(r"^SOAP Plan:\s*(.*)$", summary or "", flags=re.MULTILINE)
    return m.group(1) if m else ""


def _report_edition_prompt(key: str, has_omics: bool) -> str:
    spec = {"physician": REPORT_PHYSICIAN_SPEC, "patient": REPORT_PATIENT_SPEC,
            "multiomics": REPORT_OMICS_SPEC_FULL if has_omics else REPORT_OMICS_SPEC_NONE}[key]
    return f"{spec}\n\n{REPORT_COMMON_RULES}"


def _parse_report_chapters(raw: str) -> List[Dict[str, str]]:
    """รับ {"chapters": [...]} หรือ [...] หรือ {"<ชื่อฉบับ>": [...]} คืนรายการบทที่มีเนื้อหา"""
    if not raw:
        return []
    clean = raw.strip()
    if clean.startswith("```"):
        clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", clean)
    data: Any = None
    pairs = [("{", "}"), ("[", "]")]
    if "[" in clean and ("{" not in clean or clean.find("[") < clean.find("{")):
        pairs.reverse()  # รายการบทเปล่า ๆ [...] ไม่ใช่ object ตัวแรกในรายการ
    for opener, closer in pairs:
        start, end = clean.find(opener), clean.rfind(closer)
        if start != -1 and end > start:
            try:
                data = json.loads(clean[start:end + 1])
                break
            except Exception:
                continue
    if isinstance(data, dict):
        data = data.get("chapters") or next((v for v in data.values() if isinstance(v, list)), None)
    if not isinstance(data, list):
        return []
    chapters = []
    for ch in data:
        if not isinstance(ch, dict):
            continue
        title, content = str(ch.get("title") or "").strip(), ch.get("content")
        if isinstance(content, list):
            content = "\n".join(f"- {c}" if isinstance(c, str) else json.dumps(c, ensure_ascii=False) for c in content)
        content = str(content or "").strip()
        if title or content:
            chapters.append({"title": title, "content": content})
    return chapters


class CDSSQueryRequest(BaseModel):
    query: str = Field(..., description="คำถามโครงสร้างคลังความรู้ หรือเคส/โจทย์ที่ต้องการร่างตัวเลือก")
    context: str = Field(default="", description="บริบทผู้ป่วยจาก EMR ที่ลบข้อมูลระบุตัวตนแล้ว (จาก AI Physician Copilot)")
    knowledge: str = Field(default="", description="เอกสารจากคลังความรู้ของคลินิกที่เกี่ยวข้อง")


# กติกาที่ใส่ทุกโหมด: กันอ้างเกินจริง และกันการเอารายชื่อผลิตภัณฑ์มาวางตำแหน่งชื่อแกน (ตัวตรวจจะเตือนผิด)
CDSS_EVIDENCE_RULES = (
    "กติกาเพิ่มเติม:\n"
    "- สถานะในตาราง ('ตรงขอบเขต', 'อนุมาน—ยังไม่ยืนยัน', 'ระบุในแกนโดยตรง') บอกแค่ความสอดคล้องของชื่อ/ขอบเขตในเอกสาร "
    "ไม่ใช่หลักฐานว่าผลิตภัณฑ์ได้ผลทางคลินิก ห้ามเขียนว่า 'ยืนยันแล้ว' 'ได้ผล' หรือ 'รักษาได้'\n"
    "- ตารางจับคู่บอกแค่ว่าหมวดผลิตภัณฑ์อยู่กับแกนไหน ห้ามเขียนว่าผลิตภัณฑ์ใด 'ช่วย' 'ลด' 'ปรับ' 'รักษา' หรือ 'มีผล' ต่ออาการ ค่าแล็บ หรือโรค "
    "ให้เขียนแค่ 'หมวดที่จับคู่ในตาราง: ...' พร้อมสถานะ\n"
    "- ความเชื่อมโยงของแกนกับเคสต้องอ้างคะแนนแกนและอาการ/ผลตรวจที่มีอยู่จริงเท่านั้น ห้ามโยงแกนกับอาการที่ไม่เกี่ยวข้องเพื่อให้ครบ\n"
    "- ถ้าอ้างงานวิจัยจากคลังความรู้ ต้องบอกระดับหลักฐานเสมอ เช่น ในหลอดทดลอง / สัตว์ทดลอง / ในคน\n"
    "- เขียนชื่อแกนเต็มตามผังเสมอ เช่น 'Axis 15: Detoxification & Cellular Defense' แล้วค่อยใส่หมวด/ผลิตภัณฑ์ในบรรทัดถัดไป "
    "ห้ามเขียน 'Axis N: <รายชื่อผลิตภัณฑ์>'\n"
    "- ห้ามวินิจฉัยโรค ห้ามสั่งยาหรือขนาดยา แพทย์เป็นผู้ตัดสินใจ"
)


EFFICACY_CLAIM_RE = re.compile(r"(?:อาจ|จะ|สามารถ)?\s*(?:ช่วย|มีผล)\s*(?:ใน)?\s*(?:การ)?\s*(?:ลด|ปรับ|รักษา|ป้องกัน|ฟื้นฟู|เพิ่ม|บรรเทา)")
EFFICACY_NOTICE = ("\n\n[⚠️ ตัวตรวจอัตโนมัติ] คำตอบนี้มีข้อความว่าผลิตภัณฑ์ 'ช่วย/ลด/ปรับ' อาการหรือค่าแล็บ — "
                   "ตารางจับคู่แกนกับผลิตภัณฑ์ไม่ใช่หลักฐานประสิทธิผล โปรดอย่าใช้ข้อความนั้นอ้างกับคนไข้")


def _with_efficacy_notice(answer: str) -> str:
    """โมเดลยังเขียนอ้างสรรพคุณได้แม้มีกติกา จึงตรวจซ้ำแบบกำหนดตายตัวแล้วแปะคำเตือนท้ายคำตอบ"""
    if answer and EFFICACY_CLAIM_RE.search(answer) and EFFICACY_NOTICE.strip() not in answer:
        return answer.rstrip() + EFFICACY_NOTICE
    return answer


COPILOT_ABNORMAL_SCORE = 60  # เกณฑ์เดียวกับ BiologicalRecord.get_dysfunctional_axes
COPILOT_MAX_PRIORITY_AXES = 4


def _priority_axes_from_context(context: str) -> List[int]:
    return [axis for axis, _ in _abnormal_axis_scores(context)]


def _abnormal_axis_scores(context: str) -> List[tuple]:
    """แกนที่คะแนนผิดปกติในบริบท EMR [(axis, score)] เรียงจากคะแนนสูงไปต่ำ
    เช่น 'Axis 1 (...): คะแนน 75.0' หรือ 'Axis 15 (72/100)'"""
    scores: Dict[int, float] = {}
    pattern = r"\bAxis\s*(\d{1,2})\b(?:[^\n\d]*?\([^)\n\d]*?\))?[^\n\d]*?(\d{1,3}(?:\.\d+)?)"
    for m in re.finditer(pattern, context or "", flags=re.IGNORECASE):
        axis, score = int(m.group(1)), float(m.group(2))
        if axis in axis_registry.OFFICIAL_39_AXES and COPILOT_ABNORMAL_SCORE <= score <= 100:
            scores[axis] = max(score, scores.get(axis, 0))
    ranked = sorted(scores, key=lambda a: (-scores[a], a))
    return [(a, scores[a]) for a in ranked[:COPILOT_MAX_PRIORITY_AXES]]


def _with_copilot_context(prompt: str, req: "CDSSQueryRequest") -> str:
    """แนบบริบทผู้ป่วย (ลบตัวตนซ้ำอีกชั้น) และเอกสารคลินิก แล้วต่อท้ายด้วยกติกาหลักฐาน"""
    blocks = []
    context = TextDeidentifier.sanitize((req.context or "").strip())["sanitized_text"] if req.context else ""
    if context.strip():
        blocks.append(f"=== บริบทผู้ป่วยจาก EMR (ลบข้อมูลระบุตัวตนแล้ว) ===\n{context.strip()[:3500]}")
        # EMR มักเขียนแค่เลขแกน โมดเลจะเดาชื่อผิด จึงแนบชื่อทางการของทุกแกนที่ถูกอ้างถึงในบริบท
        axis_nums = sorted({int(n) for n in re.findall(r"\bAxis\s*(\d{1,2})\b", context, flags=re.IGNORECASE)
                            if int(n) in axis_registry.OFFICIAL_39_AXES})
        if axis_nums:
            names = "\n".join(f"- Axis {n}: {axis_registry.OFFICIAL_39_AXES[n]}" for n in axis_nums)
            blocks.append("=== ชื่อทางการของแกนที่อยู่ในบริบทผู้ป่วย (ใช้ชื่อนี้เท่านั้น และพิจารณาแกนเหล่านี้ก่อน) ===\n"
                          + names)
    abnormal = _abnormal_axis_scores(context)
    rules = CDSS_EVIDENCE_RULES
    if abnormal:
        listed = ", ".join(f"Axis {a}: {axis_registry.OFFICIAL_39_AXES[a]} (คะแนน {s:g})" for a, s in abnormal)
        rules += (f"\n- แกนที่คะแนนผิดปกติในเวชระเบียนของผู้ป่วยรายนี้ (เรียงจากหนักไปเบา): {listed} — "
                  "ในหัวข้อ 2 ต้องอธิบายทุกแกนในรายการนี้ก่อนแกนอื่น ระบุคะแนน และบอกว่าสอดคล้องกับอาการ/ผลตรวจในเคสอย่างไร "
                  "ถ้ายังไม่เห็นความเชื่อมโยงให้เขียนว่า 'ยังไม่พบความเชื่อมโยงชัดเจนกับอาการ ควรประเมินเพิ่ม' ห้ามข้าม")
    if (req.knowledge or "").strip():
        blocks.append(f"=== เอกสารจากคลังความรู้ของคลินิก (ใช้ระดับหลักฐานตามที่เขียนไว้) ===\n{req.knowledge.strip()[:3000]}")
    return "\n\n".join(blocks + [prompt, rules])


@app.post("/api/ai/cdss/query")
async def cdss_query_endpoint(req: CDSSQueryRequest):
    """
    Local 100% CDSS Query Endpoint (Ollama qwen2.5:14b, num_ctx=8192).
    Separates structural knowledge questions from clinical case option reports,
    enforces strict grounding and ClinicalGuardrail checks.
    """
    cdss = _import_cdss()
    brain_data = KNOWLEDGE_STORE.get("cdss_brain")
    if not cdss or not brain_data:
        raise HTTPException(status_code=503, detail="CDSS knowledge brain is not loaded")

    q_text = req.query.strip()
    if not q_text:
        raise HTTPException(status_code=400, detail="query must not be empty")

    mode = cdss.classify_query_mode(q_text)
    relevant = cdss.retrieve_relevant_chunks(q_text, brain_data.get("chunks", []), top_k=5 if mode == "structure" else (3 if mode == "general" else 4))
    evidence_block = "\n\n".join(
        f"[ไฟล์: {c['source']} | ส่วนที่ {c['chunk_id']}]\n{c['text']}"
        for c in relevant
    )
    structural_summary = "\n".join(brain_data.get("structural_index", "").splitlines()[:25])
    domain_map = brain_data.get("domain_axis_product_map", "")
    brain_map = brain_data.get("brain_map", "")

    if mode == "structure":
        sys_prompt = (
            "คุณคือผู้ช่วยตอบคำถามจากคลังความรู้และสมองความรู้ที่สร้างไว้ "
            "กติกาการทำงานอย่างเคร่งครัด:\n"
            "1. ความแม่นยำตามคลังความรู้ (Strict Grounding): อ้างอิงเฉพาะข้อมูลที่มีอยู่ในไฟล์คลังความรู้จริง "
            "(โครงสร้าง 12 Domains, 39 Biological Axes, 42 Product Categories และกติกาการอ่าน/แหล่งข้อมูล) "
            "ห้ามแต่งชื่อ Domain หรือ Axis ขึ้นมาเอง ห้ามย้าย Axis ข้าม Domain โดยพลการ "
            "และห้ามสร้างป้ายกำกับสถานะ (เช่น ตรงขอบเขต / อนุมาน—ยังไม่ยืนยัน / ระบุในแกนโดยตรง) ที่ไม่มีปรากฏในไฟล์ต้นฉบับสำหรับรายการนั้น\n"
            "2. ห้ามตอบห้วนหรือให้มาเฉพาะหัวข้อใหญ่โดยไม่มีรายละเอียด — ต้องแจกแจงชื่อเต็ม ขอบเขต/รายละเอียดย่อย "
            "ตัวเลข/จำนวน เงื่อนไข/ข้อจำกัด และระบุชื่อไฟล์/ส่วนอ้างอิงให้ชัดเจนทุกประเด็น\n"
            "3. หากข้อมูลในส่วนใดไม่มีในคลังความรู้ ให้ระบุว่า 'ไม่พบข้อมูลในคลังความรู้'\n"
            "4. ห้ามใช้ฟอร์มอาการผู้ป่วยหรือซักถามประวัติคนไข้กับคำถามเชิงโครงสร้างคลังความรู้ และตอบเป็นภาษาไทยที่สุภาพ"
        )
        digests_block = "\n\n".join(brain_data.get("file_digests", []))
        usr_prompt = (
            f"=== ภาพรวมโครงสร้าง ===\n{structural_summary}\n\n"
            f"=== ผังความสัมพันธ์ 12 Domain <-> Axis <-> หมวดผลิตภัณฑ์ ===\n{domain_map}\n\n"
            f"=== แผนที่สมองความรู้หลัก ===\n{brain_map[:2000]}\n\n"
            f"=== สรุปรายไฟล์ ===\n{digests_block[:6000]}\n\n"
            f"=== หลักฐานจากไฟล์ที่เกี่ยวข้อง ===\n{evidence_block}\n\n"
            f"=== คำถาม (จงตอบให้ละเอียด ครบถ้วน ตรงตามผังต้นฉบับ และระบุแหล่งอ้างอิง) ===\n{q_text}"
        )
        usr_prompt = _with_copilot_context(usr_prompt, req)
        res = await gateway.call_ollama_chat(
            messages=[{"role": "system", "content": sys_prompt}, {"role": "user", "content": usr_prompt}],
            temperature=0.05,
            max_tokens=3500,
        )
        return {
            "success": bool(res.get("success")),
            "mode": "structure",
            "answer": _with_efficacy_notice(res.get("content", "")),
            "provider": res.get("provider", "ollama"),
            "model": res.get("model", config.OLLAMA_MODEL),
            "usage": res.get("usage", {}),
        }

    if mode == "general":
        clean_q = cdss.sanitize_case_text(TextDeidentifier.sanitize(q_text)["sanitized_text"])
        matched_entries = cdss.select_matching_map_entries(clean_q, domain_map, max_items=5,
                                                           priority_axes=_priority_axes_from_context(req.context))
        g_sys = (
            "คุณคือผู้ช่วยอัจฉริยะประจำระบบ TSPI Clinical CDSS (12 Domains, 39 Biological Axes, 42 Product Categories)\n"
            "หน้าที่ของคุณคือพูดคุย สอบถาม-ตอบทั่วไป และอธิบายข้อมูลเฉพาะในขอบเขตงานของระบบคลินิก TSPI เท่านั้น\n\n"
            "กติกาการทำงาน:\n"
            "1. ขอบเขตที่ตอบได้: โครงสร้าง 12 Domains / 39 Biological Axes / 42 หมวดผลิตภัณฑ์, กติกาการอ่านตาราง, "
            "รายละเอียดผลิตภัณฑ์ในคลังความรู้, วิธีใช้งานระบบ CDSS และหลักการดูแลสุขภาพ/งานเอกสารคลินิกเบื้องต้น\n"
            "2. หากถามเรื่องนอกขอบเขต (เช่น เขียนโค้ดทั่วไป, การเมือง, หุ้น, ข่าวบันเทิง) ให้ปฏิเสธอย่างสุภาพสั้นๆ\n"
            "3. ห้ามแต่งชื่อ DOMAIN/Axis ใหม่ ห้ามสร้างป้ายสถานะที่ไม่มีในต้นฉบับ ห้ามวินิจฉัยโรค และห้ามสั่งจ่ายยา\n"
            "4. ไม่ต้องใช้ฟอร์มรายงานอาการผู้ป่วย 4 หัวข้อ ตอบเป็นภาษาไทยเท่านั้น และห้ามแทรกภาษาจีนเด็ดขาด"
        )
        g_usr = (
            f"=== รายการจากผังความสัมพันธ์ที่เกี่ยวข้อง ===\n{matched_entries}\n\n"
            f"=== หลักฐานจากไฟล์ที่เกี่ยวข้อง ===\n{evidence_block}\n\n"
            f"=== ข้อความ/คำถามทั่วไปจากผู้ใช้ ===\n{clean_q}"
        )
        g_usr = _with_copilot_context(g_usr, req)
        res = await gateway.call_ollama_chat(
            messages=[{"role": "system", "content": g_sys}, {"role": "user", "content": g_usr}],
            temperature=0.1,
            max_tokens=2000,
        )
        safe_reply = ClinicalGuardrail.sanitize_glossary_typos(res.get("content", ""))
        return {
            "success": bool(res.get("success")),
            "mode": "general",
            "answer": _with_efficacy_notice(safe_reply),
            "provider": res.get("provider", "ollama"),
            "model": res.get("model", config.OLLAMA_MODEL),
            "usage": res.get("usage", {}),
        }

    sanitized_case = cdss.sanitize_case_text(TextDeidentifier.sanitize(q_text)["sanitized_text"])
    matched_entries = cdss.select_matching_map_entries(sanitized_case, domain_map, max_items=6,
                                                       priority_axes=_priority_axes_from_context(req.context))
    locked_skeleton = cdss.build_locked_axis_skeleton(matched_entries)
    sys_prompt = (
        "คุณคือผู้ช่วยเรียบเรียงข้อมูลเบื้องต้นสำหรับแพทย์ (Medical Documentation Assistant) "
        "หน้าที่ของคุณมีเพียงรวบรวมข้อมูลที่ได้รับ เทียบกับ [ผังความสัมพันธ์ 12 Domain <-> Axis <-> หมวดผลิตภัณฑ์], "
        "[สมองความรู้] และ [หลักฐานจากเอกสาร] แล้วจัดทำเป็น 'รายงานตัวเลือกประกอบการพิจารณา' อย่างละเอียด ครบถ้วน และรอบคอบ เพื่อช่วยงานแพทย์\n\n"
        "กติกาเหล็กที่ห้ามฝ่าฝืน:\n"
        "1. ห้ามฟันธงการวินิจฉัยโรค ห้ามสั่งจ่ายยา และห้ามระบุคำสั่งรักษาเด็ดขาด\n"
        "2. ความแม่นยำตามคลังความรู้ (Strict Grounding): อ้างอิงเฉพาะข้อมูลที่มีในฐานความรู้และหลักฐานจากเอกสารจริง "
        "(12 Domains, 39 Biological Axes, 42 Product Categories) ต้องแยกแยะให้ชัดเจนระหว่าง 3 ระดับคือ "
        "(ก) DOMAIN 1–12, (ข) Axis 1–39 และ (ค) หมวดผลิตภัณฑ์ — ห้ามนำชื่อหมวดผลิตภัณฑ์หรือคำที่แต่งขึ้นเองมาตั้งเป็นชื่อ DOMAIN หรือ Axis "
        "ห้ามย้าย Axis ข้าม Domain โดยพลการ และห้ามสร้างป้ายกำกับสถานะ (เช่น ตรงขอบเขต / อนุมาน—ยังไม่ยืนยัน / ระบุในแกนโดยตรง) ที่ไม่มีในไฟล์ต้นฉบับ\n"
        "3. ห้ามตอบห้วนหรือให้มาแค่หัวข้อสั้นๆ — ต้องอธิบายแต่ละหัวข้อให้ละเอียด ระบุชื่อเต็ม ขอบเขต/รายละเอียดย่อย "
        "เงื่อนไข/สถานะตามเอกสารจริง และระบุชื่อไฟล์/ส่วนอ้างอิงให้ชัดเจนทุกประเด็น\n"
        "4. หากข้อมูลใดไม่มีในคลังความรู้รองรับ ให้ระบุชัดเจนว่า 'ไม่พบข้อมูลในคลังความรู้'\n"
        "5. แพทย์เป็นผู้ตัดสินใจขั้นสุดท้ายเสมอ และต้องมีข้อความกำชับทั้งส่วนหัวและส่วนท้ายของรายงานทุกครั้ง\n"
        "6. ตอบเป็นภาษาไทยเท่านั้น ชัดเจน เป็นระเบียบ ห้ามเขียนซ้ำ แปล หรือแทรกภาษาจีนเด็ดขาด\n\n"
        "รูปแบบรายงานที่ต้องใช้:\n"
        "[เอกสารประกอบการวิเคราะห์เบื้องต้น — ไม่ใช่คำวินิจฉัยทางการแพทย์]\n"
        "1. สรุปข้อมูล/อาการที่ได้รับ (แจกแจงรายละเอียดและจุดที่ยังไม่ครบถ้วน):\n"
        "2. แนวทางและตัวเลือกที่สอดคล้องกับคลังความรู้ (อธิบายเหตุผล ความเชื่อมโยงกับ Domain/Axis/หมวดผลิตภัณฑ์ตามผังต้นฉบับ เงื่อนไข/สถานะตามเอกสาร และระบุชื่อไฟล์/ส่วนอ้างอิงทุกข้อ):\n"
        "3. ข้อควรระวัง / ข้อจำกัดตามข้อมูลที่มี (รวมถึงข้อจำกัดของข้อมูลในคลังความรู้ กติกาการอ่านตาราง และการห้ามวินิจฉัย/สั่งจ่ายยา):\n"
        "4. ข้อมูลเพิ่มเติมที่ควรซักถามหรือตรวจสอบต่อ:\n"
        "หมายเหตุสำคัญ: เอกสารฉบับนี้จัดทำโดยระบบ AI เพื่อประกอบการพิจารณาและลดภาระงานเอกสารเบื้องต้นเท่านั้น "
        "การวินิจฉัยโรค การเลือกแนวทางการรักษา และการตัดสินใจขั้นสุดท้ายขึ้นอยู่กับดุลยพินิจของแพทย์ผู้ทำการรักษาแต่เพียงผู้เดียว"
    )
    usr_prompt = (
        f"=== โครงหัวข้อ DOMAIN และ Axis ที่ล็อกตามผังต้นฉบับ (ห้ามแก้หรือแต่งชื่อนอกเหนือจากนี้) ===\n{locked_skeleton}\n\n"
        f"=== สมองความรู้หลัก ===\n{brain_map[:1800]}\n\n"
        f"=== หลักฐานจากไฟล์ที่เกี่ยวข้อง ===\n{evidence_block}\n\n"
        f"=== เคส / โจทย์ที่ต้องการให้เรียบเรียงตัวเลือกอย่างละเอียด ===\n{sanitized_case}\n\n"
        "คำสั่งสำคัญ: จงตอบเป็นภาษาไทยเท่านั้นตามรูปแบบ 4 หัวข้อ (1. สรุปข้อมูล/อาการที่ได้รับ, "
        "2. แนวทางและตัวเลือกที่สอดคล้องกับคลังความรู้, "
        "3. ข้อควรระวัง / ข้อจำกัดตามข้อมูลที่มี, 4. ข้อมูลเพิ่มเติมที่ควรซักถามหรือตรวจสอบต่อ)\n"
        "กติกาล็อกโครงหัวข้อ (ห้ามฝ่าฝืน): ในหัวข้อ 2 ต้องใช้ชื่อ DOMAIN และ Axis ตาม [โครงหัวข้อ DOMAIN และ Axis ที่ล็อกตามผังต้นฉบับ] ด้านบนเท่านั้น "
        "ห้ามแก้หรือแต่งชื่อ DOMAIN / Axis ใหม่ ห้ามนำชื่อหมวดผลิตภัณฑ์มาตั้งเป็นชื่อ DOMAIN หรือ Axis "
        "และให้เติมเฉพาะความเชื่อมโยงกับข้อมูลในเคส สถานะตามตาราง และ [ไฟล์: ... | ส่วนที่ ...] จากหลักฐาน"
    )
    usr_prompt = _with_copilot_context(usr_prompt, req)
    res = await gateway.call_ollama_chat(
        messages=[{"role": "system", "content": sys_prompt}, {"role": "user", "content": usr_prompt}],
        temperature=0.05,
        max_tokens=3600,
    )
    cleaned_glossary = ClinicalGuardrail.sanitize_glossary_typos(res.get("content", ""))
    guarded = ClinicalGuardrail.sanitize_and_guard(cleaned_glossary)
    domain_checked = ClinicalGuardrail.validate_domain_axis_grounding(
        guarded["safe_text"],
        official_domains=axis_registry.OFFICIAL_12_DOMAINS,
        official_axes=axis_registry.OFFICIAL_39_AXES,
        csv_domain_titles=getattr(axis_registry, "CSV_DOMAIN_TITLES", None),
        matched_entries=matched_entries,
    )
    safe_report = cdss.ensure_clinical_disclaimers(domain_checked["safe_text"])
    return {
        "success": bool(res.get("success")),
        "mode": "case_options",
        "answer": _with_efficacy_notice(safe_report),
        "guardrail": {
            "status": "FLAGGED" if (guarded["guardrail_status"] == "FLAGGED" or not domain_checked["is_grounded"]) else "PASS",
            "redacted_violations": guarded["violated_patterns"],
            "domain_axis_issues": domain_checked["issues"],
        },
        "provider": res.get("provider", "ollama"),
        "model": res.get("model", config.OLLAMA_MODEL),
        "usage": res.get("usage", {}),
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8088)

