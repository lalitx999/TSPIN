"""Response generators for structural questions and clinical option reports."""

import re

from .brain import OLLAMA_NUM_CTX, call_ollama
from .retriever import BM25Index, expand_query, retrieve_relevant_chunks, retrieve_verified_qa

REPORT_HEADER = "[เอกสารประกอบการวิเคราะห์เบื้องต้น — ไม่ใช่คำวินิจฉัยทางการแพทย์]"
REPORT_FOOTER = (
    "หมายเหตุสำคัญ: เอกสารฉบับนี้จัดทำโดยระบบ AI เพื่อประกอบการพิจารณาและลดภาระงานเอกสารเบื้องต้นเท่านั้น "
    "การวินิจฉัยโรค การเลือกแนวทางการรักษา และการตัดสินใจขั้นสุดท้ายขึ้นอยู่กับดุลยพินิจของแพทย์ผู้ทำการรักษาแต่เพียงผู้เดียว"
)

GLOSSARY_REPLACEMENTS: dict[str, str] = {
    "มหาสมบัติ": "ตับ (ตรวจสอบข้อความต้นฉบับว่าหมายถึงตับหรือคำใดกันแน่)",
}


def sanitize_case_text(text: str) -> str:
    """Sanitize known mistranslations or garbled terms in case input/output."""
    cleaned = text or ""
    for bad_term, replacement in GLOSSARY_REPLACEMENTS.items():
        if bad_term in cleaned:
            cleaned = cleaned.replace(bad_term, replacement)
    return cleaned.strip()


def build_locked_axis_skeleton(matched_entries: str) -> str:
    """Build a locked DOMAIN -> Axis skeleton from matched canonical entries for the LLM to fill."""
    if not (matched_entries or "").strip():
        return "ไม่พบแกนชีวภาพที่เข้าเงื่อนไขชัดเจนในผังต้นฉบับ กรุณาระบุว่า 'ไม่พบข้อมูลในคลังความรู้'"

    lines: list[str] = []
    for idx, row in enumerate(matched_entries.splitlines(), start=1):
        if "->" not in row:
            continue
        dom_part, rest = row.split("->", 1)
        dom_str = dom_part.strip()
        if "<->" in rest:
            ax_str, prod_str = rest.split("<->", 1)
        else:
            ax_str, prod_str = rest, "ระบุตามตารางต้นฉบับ"
        lines.append(
            f"{idx}. **{dom_str}** -> **{ax_str.strip()}**\n"
            f"   - หมวด/สถานะตามตารางต้นฉบับ: {prod_str.strip()}\n"
            f"   - [เติมเฉพาะความเชื่อมโยงกับอาการ/ผลตรวจในเคส ข้อควรระวัง และ [ไฟล์: ... | ส่วนที่ ...]]"
        )
    return "\n".join(lines) if lines else matched_entries


def _normalize_label(text: str) -> str:
    return re.sub(r"[^a-z0-9ก-๙]+", " ", (text or "").lower()).strip()


def parse_canonical_map(domain_axis_product_map: str) -> tuple[dict[int, str], dict[int, str], list[tuple[str, str]]]:
    """Parse canonical DOMAIN 1-12, Axis 1-39, and (domain_header, axis_line) entries."""
    domains: dict[int, str] = {}
    axes: dict[int, str] = {}
    entries: list[tuple[str, str]] = []
    current_dom = ""

    for raw_line in (domain_axis_product_map or "").splitlines():
        line = raw_line.strip()
        dm = re.match(r"^DOMAIN\s*(\d+)\s*[:：\-]\s*(.+?):?$", line, flags=re.IGNORECASE)
        if dm:
            d_num = int(dm.group(1))
            d_name = dm.group(2).rstrip(":").strip()
            domains[d_num] = d_name
            current_dom = f"DOMAIN {d_num}: {d_name}"
            continue
        am = re.match(r"^[-\*]?\s*Axis\s*(\d+)\s*[:：\-]\s*(.+?)\s*<->", line, flags=re.IGNORECASE)
        if am:
            a_num = int(am.group(1))
            a_name = am.group(2).strip()
            axes[a_num] = a_name
            entries.append((current_dom, line.lstrip("- ").strip()))
    return domains, axes, entries


_CLINICAL_AXIS_KEYWORDS: dict[int, tuple[str, ...]] = {
    1: ("สะเก็ดเงิน", "psoriasis", "ผื่น", "อักเสบ", "inflammation", "crp", "hs-crp", "esr", "il-6", "บวม"),
    2: ("สะเก็ดเงิน", "psoriasis", "ภูมิคุ้มกัน", "immune", "autoimmune", "แพ้ภูมิ"),
    3: ("ติดเชื้อ", "ไวรัส", "แบคทีเรีย", "ไข้", "pathogen", "viral", "bacteria"),
    5: ("เบาหวาน", "น้ำตาล", "fbs", "hba1c", "glucose", "insulin", "อินซูลิน", "ปัสสาวะบ่อย"),
    6: ("ไขมัน", "ไขมันพอกตับ", "fatty liver", "mash", "cholesterol", "triglyceride", "ldl", "hdl", "lipid"),
    15: ("ตับ", "เอนไซม์ตับ", "ไขมันพอกตับ", "sgot", "sgpt", "ast", "alt", "lft", "detox", "สารพิษ", "ผลข้างเคียงยา"),
    16: ("ย่อย", "ท้องอืด", "ท้องผูก", "ท้องเสีย", "digestive"),
    17: ("ไมโครไบโอม", "microbiome", "จุลินทรีย์"),
    18: ("ลำไส้รั่ว", "leaky gut", "mucosal"),
    20: ("หลอดเลือด", "endothelial", "plaque", "atherosclerotic", "บวมน้ำ", "เส้นเลือด"),
    21: ("หลอดเลือดฝอย", "microcirculation", "บวมน้ำ", "edema"),
    22: ("ลิ่มเลือด", "แข็งตัวของเลือด", "thrombosis", "hemostasis"),
    23: ("ความดัน", "hypertension", "bp", "mmhg", "arterial", "หลอดเลือดแดง"),
    24: ("แผล", "ซ่อมแซมเนื้อเยื่อ", "wound"),
    26: ("โลหิตจาง", "ซีด", "anemia", "hb", "hct", "cbc", "ไขกระดูก", "เม็ดเลือด"),
    27: ("น้ำตาลสะสม", "glycation", "age", "hba1c"),
    28: ("กล้ามเนื้อ", "sarcopenia", "muscle"),
    29: ("กระดูก", "osteoporosis", "bone"),
    30: ("ข้อ", "เอ็น", "joint", "connective"),
    34: ("นอน", "เครียด", "สมอง", "อ่อนเพลีย", "sleep", "stress", "neuro"),
    35: ("ตับ", "ไต", "ปอด", "หัวใจ", "egfr", "creatinine", "organ", "อวัยวะ"),
    37: ("มะเร็ง", "เนื้องอก", "ก้อนเนื้อ", "cancer", "tumor"),
}

_STOP_TOKENS = {
    "สุขภาพ", "สมดุล", "ดูแล", "ระบบ", "เซลล์", "ร่างกาย", "อาการ", "ผู้ป่วย", "คนไข้",
    "health", "balance", "care", "system", "cellular", "function",
}


def select_matching_map_entries(query_text: str, domain_axis_product_map: str, max_items: int = 8,
                                priority_axes=()) -> str:
    """Select canonical Domain/Axis/Product lines matching the clinical context of the query.
    priority_axes: แกนที่ผิดปกติจริงของคนไข้ (เรียงจากหนักไปเบา) มาก่อนแกนที่แค่คำในคำถามตรง"""
    priority = {int(a): rank for rank, a in enumerate(priority_axes or ())}
    _, _, entries = parse_canonical_map(domain_axis_product_map)
    if not entries:
        return ""
    q_lower = (query_text or "").lower()
    # ความใกล้เคียงของข้อความ: BM25 n-gram (ภาษาไทยไม่มีเว้นวรรค ตัดคำแบบเดิมจึงแทบไม่เคยตรง)
    text_scores = BM25Index([f"{dom} {ax_line}" for dom, ax_line in entries]).scores(expand_query(query_text))

    scored = []
    for (dom, ax_line), text_score in zip(entries, text_scores):
        am = re.match(r"^Axis\s*(\d+)\b", ax_line, flags=re.IGNORECASE)
        axis_num = int(am.group(1)) if am else 0
        score = 0.0

        # 1. High-weight bilingual clinical concept match
        for kw in _CLINICAL_AXIS_KEYWORDS.get(axis_num, ()):
            if kw in q_lower:
                score += 6

        # 2. Text similarity against Domain / Axis / Product text (น้ำหนักรองจากคำสำคัญทางคลินิก)
        score += min(text_score, 6.0)

        # 3. แกนที่คะแนนผิดปกติในเวชระเบียน: อยู่บนสุดเสมอ ตามลำดับความหนัก
        if axis_num in priority:
            score += 100 - priority[axis_num]

        if score > 0.5:
            scored.append((score, axis_num, dom, ax_line))

    scored.sort(key=lambda x: (-x[0], x[1]))
    chosen = scored[:max_items] if scored else [(0, 0, d, a) for d, a in entries[:min(5, len(entries))]]
    return "\n".join(f"{dom} -> {ax_line}" for _, _, dom, ax_line in chosen)


def validate_domain_axis_grounding(
    report_text: str,
    domain_axis_product_map: str,
    matched_entries: str = "",
) -> str:
    """
    Deterministic post-check ensuring cited DOMAIN 1-12 and Axis 1-39 match the official registry.
    ใช้ชื่อจากทะเบียนที่แพทย์ยืนยัน (axis_registry) แหล่งเดียว และตรวจด้วยตัวเดียวกับ ClinicalGuardrail
    domain_axis_product_map ใช้แค่เช็กว่ามีผังโหลดอยู่ (ไม่มีผัง = ไม่ตรวจ เหมือนเดิม)
    """
    if not (domain_axis_product_map or "").strip():
        return report_text
    from ai_service import axis_registry
    from ai_service.guardrail import ClinicalGuardrail  # import ตอนใช้: guardrail import cdss อยู่แล้ว
    return ClinicalGuardrail.validate_domain_axis_grounding(
        report_text,
        official_domains=axis_registry.OFFICIAL_12_DOMAINS,
        official_axes=axis_registry.OFFICIAL_39_AXES,
        matched_entries=matched_entries,
    )["safe_text"]


def ensure_clinical_disclaimers(text: str) -> str:
    """Guarantee mandatory header and footer disclaimers on clinical case reports."""
    out = (text or "").strip()
    if "ไม่ใช่คำวินิจฉัยทางการแพทย์" not in out[:250]:
        out = f"{REPORT_HEADER}\n\n{out}" if out else REPORT_HEADER
    if "ดุลยพินิจของแพทย์" not in out[-350:]:
        out = f"{out}\n\n{REPORT_FOOTER}"
    return out


def _get_verified_qa_block(query: str, max_chars: int = 1200) -> str:
    """Load matching verified Q&A review examples if review dataset exists."""
    from .trainer import load_review_dataset

    pairs = load_review_dataset()
    matched = retrieve_verified_qa(query, pairs, top_k=2)
    if not matched:
        return ""
    blocks = []
    for idx, p in enumerate(matched, start=1):
        blocks.append(f"[คู่ทบทวนที่ {idx}]\nถาม: {p['instruction']}\nตอบ: {p['output'][:500]}")
    return "\n\n".join(blocks)[:max_chars]


def answer_knowledge_question(question: str, brain_data: dict) -> str:
    """Answer structural or knowledge-base questions using the brain and evidence chunks."""
    relevant = retrieve_relevant_chunks(question, brain_data["chunks"], top_k=5)
    evidence_block = "\n\n".join(
        f"[ไฟล์: {c['source']} | ส่วนที่ {c['chunk_id']}]\n{c['text']}"
        for c in relevant
    )
    digests_block = "\n\n".join(brain_data.get("file_digests", []))
    domain_axis_product_map = brain_data.get("domain_axis_product_map", "")
    # Keep structural_index concise when domain_axis_product_map already lists all 12 Domains & 39 Axes
    structural_summary = "\n".join(brain_data.get("structural_index", "").splitlines()[:25])
    verified_qa = _get_verified_qa_block(question)
    verified_section = f"=== ตัวอย่างคู่ทบทวนที่ผ่านการตรวจสอบแล้ว ===\n{verified_qa}\n\n" if verified_qa else ""

    q_sys = (
        "คุณคือผู้ช่วยตอบคำถามจากคลังความรู้และสมองความรู้ที่สร้างไว้ "
        "กติกาการทำงานอย่างเคร่งครัด:\n"
        "1. ความแม่นยำตามคลังความรู้ (Strict Grounding): อ้างอิงเฉพาะข้อมูลที่มีอยู่ในไฟล์คลังความรู้จริง "
        "(โครงสร้าง 12 Domains, 39 Biological Axes, 42 Product Categories และกติกาการอ่าน/แหล่งข้อมูล) "
        "ห้ามแต่งชื่อ Domain หรือ Axis ขึ้นมาเอง ห้ามย้าย Axis ข้าม Domain โดยพลการ "
        "และห้ามสร้างป้ายกำกับสถานะ (เช่น ตรงขอบเขต / อนุมาน—ยังไม่ยืนยัน / ระบุในแกนโดยตรง) ที่ไม่มีปรากฏในไฟล์ต้นฉบับสำหรับรายการนั้น\n"
        "2. ห้ามตอบห้วนหรือให้มาเฉพาะหัวข้อใหญ่โดยไม่มีรายละเอียด — ต้องแจกแจงชื่อเต็ม ขอบเขต/รายละเอียดย่อย "
        "ตัวเลข/จำนวน เงื่อนไข/ข้อจำกัด และระบุชื่อไฟล์/ส่วนอ้างอิงให้ชัดเจนทุกประเด็น\n"
        "3. ห้ามแต่งข้อมูลหรืออนุมานเกินจริง หากข้อมูลในส่วนใดไม่มีในคลังความรู้หรือต้องตรวจยืนยันในต้นฉบับ ให้ระบุว่า 'ไม่พบข้อมูลในคลังความรู้' หรือระบุให้ตรวจยืนยันอย่างชัดเจน\n"
        "4. ห้ามใช้ฟอร์มอาการผู้ป่วยหรือซักถามประวัติคนไข้กับคำถามเชิงโครงสร้างคลังความรู้\n"
        "5. ตอบเป็นภาษาไทยเท่านั้น ห้ามเขียนซ้ำ แปล หรือแทรกภาษาจีนเด็ดขาด"
    )

    q_usr = (
        f"=== ภาพรวมโครงสร้าง ===\n{structural_summary}\n\n"
        f"=== ผังความสัมพันธ์ 12 Domain <-> Axis <-> หมวดผลิตภัณฑ์ ===\n{domain_axis_product_map}\n\n"
        f"=== แผนที่สมองความรู้หลัก ===\n{brain_data['brain_map']}\n\n"
        f"=== สรุปรายไฟล์ ===\n{digests_block[:6000]}\n\n"
        f"=== หลักฐานจากไฟล์ที่เกี่ยวข้อง ===\n{evidence_block}\n\n"
        f"{verified_section}"
        f"=== คำถาม (จงตอบให้ละเอียด ครบถ้วน ตรงตามผังต้นฉบับ และระบุแหล่งอ้างอิง) ===\n{question}"
    )

    return call_ollama(
        messages=[
            {"role": "system", "content": q_sys},
            {"role": "user", "content": q_usr},
        ],
        num_ctx=OLLAMA_NUM_CTX,
        temperature=0.05,
        max_tokens=3500,
    )


def analyze_case_with_brain(case_text: str, brain_data: dict) -> str:
    """Draft a non-diagnostic clinical options report with mandatory header/footer disclaimers."""
    clean_case = sanitize_case_text(case_text)
    relevant = retrieve_relevant_chunks(clean_case, brain_data["chunks"], top_k=4)
    evidence_block = "\n\n".join(
        f"[ไฟล์: {c['source']} | ส่วนที่ {c['chunk_id']}]\n{c['text']}"
        for c in relevant
    )
    domain_axis_product_map = brain_data.get("domain_axis_product_map", "")
    matched_entries = select_matching_map_entries(clean_case, domain_axis_product_map, max_items=6)
    locked_skeleton = build_locked_axis_skeleton(matched_entries)

    c_sys = (
        "คุณคือผู้ช่วยเรียบเรียงข้อมูลเบื้องต้นสำหรับแพทย์ (Medical Documentation Assistant) "
        "หน้าที่ของคุณมีเพียงรวบรวมข้อมูลที่ได้รับ เทียบกับ [สารบัญโครงสร้าง], [ผังความสัมพันธ์ 12 Domain <-> Axis <-> หมวดผลิตภัณฑ์], "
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

    c_usr = (
        f"=== โครงหัวข้อ DOMAIN และ Axis ที่ล็อกตามผังต้นฉบับ (ห้ามแก้หรือแต่งชื่อนอกเหนือจากนี้) ===\n{locked_skeleton}\n\n"
        f"=== สมองความรู้หลัก ===\n{brain_data['brain_map'][:1800]}\n\n"
        f"=== หลักฐานจากไฟล์ที่เกี่ยวข้อง ===\n{evidence_block}\n\n"
        f"=== เคส / โจทย์ที่ต้องการให้เรียบเรียงตัวเลือกอย่างละเอียด ===\n{clean_case}\n\n"
        "คำสั่งสำคัญ: จงตอบเป็นภาษาไทยเท่านั้นตามรูปแบบ 4 หัวข้อ (1. สรุปข้อมูล/อาการที่ได้รับ, "
        "2. แนวทางและตัวเลือกที่สอดคล้องกับคลังความรู้, "
        "3. ข้อควรระวัง / ข้อจำกัดตามข้อมูลที่มี, 4. ข้อมูลเพิ่มเติมที่ควรซักถามหรือตรวจสอบต่อ)\n"
        "กติกาล็อกโครงหัวข้อ (ห้ามฝ่าฝืน): ในหัวข้อ 2 ต้องใช้ชื่อ DOMAIN และ Axis ตาม [โครงหัวข้อ DOMAIN และ Axis ที่ล็อกตามผังต้นฉบับ] ด้านบนเท่านั้น "
        "ห้ามแก้หรือแต่งชื่อ DOMAIN / Axis ใหม่ ห้ามนำชื่อหมวดผลิตภัณฑ์มาตั้งเป็นชื่อ DOMAIN หรือ Axis "
        "และให้เติมเฉพาะความเชื่อมโยงกับข้อมูลในเคส สถานะตามตาราง และ [ไฟล์: ... | ส่วนที่ ...] จากหลักฐาน"
    )

    raw_report = call_ollama(
        messages=[
            {"role": "system", "content": c_sys},
            {"role": "user", "content": c_usr},
        ],
        num_ctx=OLLAMA_NUM_CTX,
        temperature=0.05,
        max_tokens=3600,
    )
    clean_report = sanitize_case_text(raw_report)
    checked_report = validate_domain_axis_grounding(clean_report, domain_axis_product_map, matched_entries=matched_entries)
    return ensure_clinical_disclaimers(checked_report)


def answer_general_in_scope(query: str, brain_data: dict) -> str:
    """Handle general conversation/questions strictly within TSPI & CDSS scope."""
    clean_query = sanitize_case_text(query)
    domain_map = brain_data.get("domain_axis_product_map", "")
    matched_entries = select_matching_map_entries(clean_query, domain_map, max_items=5)
    relevant = retrieve_relevant_chunks(clean_query, brain_data.get("chunks", []), top_k=3)
    evidence_block = "\n\n".join(
        f"[ไฟล์: {c['source']} | ส่วนที่ {c['chunk_id']}]\n{c['text']}"
        for c in relevant
    )
    verified_qa = _get_verified_qa_block(clean_query, max_chars=900)
    verified_section = f"=== ตัวอย่างคู่ทบทวนที่ผ่านการตรวจสอบแล้ว ===\n{verified_qa}\n\n" if verified_qa else ""

    g_sys = (
        "คุณคือผู้ช่วยอัจฉริยะประจำระบบ TSPI Clinical CDSS (12 Domains, 39 Biological Axes, 42 Product Categories)\n"
        "หน้าที่ของคุณคือพูดคุย สอบถาม-ตอบทั่วไป และอธิบายข้อมูล **เฉพาะในขอบเขตงานของระบบคลินิก TSPI** เท่านั้น\n\n"
        "กติกาการทำงาน:\n"
        "1. ขอบเขตที่ตอบได้: โครงสร้าง 12 Domains / 39 Biological Axes / 42 หมวดผลิตภัณฑ์, กติกาการอ่านตาราง, "
        "รายละเอียดผลิตภัณฑ์ในคลังความรู้, วิธีใช้งานระบบ CDSS (คำสั่ง cases, case, map, index, brain, review/train) "
        "และหลักการดูแลสุขภาพ/งานเอกสารคลินิกเบื้องต้น\n"
        "2. หากผู้ถามถามเรื่องนอกขอบเขต (เช่น เขียนโค้ดทั่วไป, การเมือง, หุ้น, ข่าวบันเทิง, คำถามทั่วไปที่ไม่เกี่ยวกับคลินิก/TSPI) "
        "ให้ปฏิเสธอย่างสุภาพสั้นๆ และแจ้งว่าคุณช่วยได้เฉพาะเรื่องคลังความรู้ TSPI และงานเอกสารคลินิก\n"
        "3. ความแม่นยำและความปลอดภัย: ห้ามแต่งชื่อ DOMAIN/Axis ใหม่ ห้ามสร้างป้ายสถานะที่ไม่มีในต้นฉบับ "
        "ห้ามวินิจฉัยโรค และห้ามสั่งจ่ายยา/คำสั่งรักษา หากไม่มีข้อมูลในคลังความรู้ให้แจ้งว่า 'ไม่พบข้อมูลในคลังความรู้'\n"
        "4. ไม่ต้องใช้ฟอร์มรายงานอาการผู้ป่วย 4 หัวข้อกับการพูดคุยทั่วไป ตอบเป็นภาษาไทยเท่านั้นที่สุภาพ ชัดเจน และห้ามแทรกภาษาจีนเด็ดขาด"
    )
    g_usr = (
        f"=== รายการจากผังความสัมพันธ์ที่เกี่ยวข้อง ===\n{matched_entries}\n\n"
        f"=== หลักฐานจากไฟล์ที่เกี่ยวข้อง ===\n{evidence_block}\n\n"
        f"{verified_section}"
        f"=== ข้อความ/คำถามทั่วไปจากผู้ใช้ ===\n{clean_query}"
    )

    raw = call_ollama(
        messages=[
            {"role": "system", "content": g_sys},
            {"role": "user", "content": g_usr},
        ],
        num_ctx=OLLAMA_NUM_CTX,
        temperature=0.1,
        max_tokens=2000,
    )
    return sanitize_case_text(raw)
