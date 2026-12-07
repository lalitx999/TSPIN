"""Structural index extraction, Ollama client, and knowledge brain builder/loader."""

import csv
import io
import json
import os
import re
import urllib.error
import urllib.request
from collections import defaultdict

from .loaders import split_chunks_with_overlap

# คลังความรู้อยู่ใน repo (ai_service/cdss/knowledge/) — ตั้ง CDSS_* ใน env เพื่อชี้ไปที่อื่นได้
# เคสคนไข้ตัวอย่าง (cases/) ไม่เก็บใน repo เพราะเป็นข้อมูลผู้ป่วย
BASE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "knowledge")
DATA_FOLDER = os.getenv("CDSS_DATA_DIR", "").strip() or os.path.join(BASE_DIR, "data")
CASES_FOLDER = os.getenv("CDSS_CASES_DIR", "").strip() or os.path.join(BASE_DIR, "cases")
BRAIN_CACHE_FILE = os.getenv("CDSS_BRAIN_CACHE_FILE", "").strip() or os.path.join(BASE_DIR, "brain", "knowledge_brain.json")

OLLAMA_CHAT_URL = os.getenv("OLLAMA_CHAT_URL", "").strip() or "http://localhost:11434/api/chat"
MODEL_NAME = os.getenv("OLLAMA_MODEL", "").strip() or "qwen2.5:14b"
OLLAMA_NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "8192") or 8192)
OLLAMA_TIMEOUT = int(os.getenv("OLLAMA_TIMEOUT", "300") or 300)


def extract_structural_index(docs: list[dict]) -> str:
    """Extract DOMAINs, Axes, and key structural rules from loaded documents."""
    domains = []
    seen_domains = set()
    axes = []
    seen_axes = set()
    rules = []

    for d in docs:
        text = d["content"]

        for m in re.findall(r"DOMAIN\s*\d+\s*[:：\-–—]?\s*[^\n\r|]*", text, flags=re.IGNORECASE):
            cleaned = re.sub(r"\s+", " ", m).strip()
            key = cleaned.lower()
            if key not in seen_domains:
                seen_domains.add(key)
                domains.append(cleaned)

        for m in re.findall(r"\bAxis\s*\d+\s*[:：\-–—]?\s*[^\n\r|]*", text, flags=re.IGNORECASE):
            cleaned = re.sub(r"\s+", " ", m).strip()
            key = cleaned.lower()
            if key not in seen_axes:
                seen_axes.add(key)
                axes.append(cleaned)

        for line in text.splitlines():
            s = line.strip()
            if any(k in s for k in ["วิธีอ่าน", "ตรงขอบเขต", "อนุมาน", "แกน", "หมวด", "โดเมน"]) and len(s) <= 280:
                if ("วิธีอ่าน" in s or "แกน" in s or "หมวด" in s) and s not in rules:
                    rules.append(s)

    def domain_num(item):
        m = re.search(r"DOMAIN\s*(\d+)", item, flags=re.IGNORECASE)
        return int(m.group(1)) if m else 9999

    def axis_num(item):
        m = re.search(r"\bAxis\s*(\d+)", item, flags=re.IGNORECASE)
        return int(m.group(1)) if m else 9999

    domains.sort(key=domain_num)
    axes.sort(key=axis_num)

    lines = [
        f"จำนวนไฟล์ที่โหลด: {len(docs)} ไฟล์",
        f"จำนวน DOMAIN ที่ตรวจพบในเอกสาร: {len(domains)} รายการ",
    ]
    if domains:
        lines.append("รายชื่อ DOMAIN ทั้งหมดที่พบ:")
        for idx, dom in enumerate(domains, start=1):
            lines.append(f"  {idx}. {dom}")

    lines.append(f"\nจำนวน Axis ที่ตรวจพบในเอกสาร: {len(axes)} รายการ")
    if axes:
        lines.append("รายการ Axis ที่พบ (เรียงตามลำดับ):")
        for ax in axes:
            lines.append(f"  - {ax}")

    if rules:
        lines.append("\nข้อกำหนด / กติกา / ตัวเลขสำคัญที่พบในไฟล์:")
        for r in rules[:40]:
            lines.append(f"  - {r}")

    return "\n".join(lines)


def extract_domain_axis_product_map(docs: list[dict]) -> str:
    """Extract exact 12 Domain <-> Axis <-> Product Category map from source CSVs."""
    axis_to_domain: dict[str, str] = {}
    axis_to_products: defaultdict[str, list[str]] = defaultdict(list)

    for d in docs:
        if d.get("ext") != ".csv":
            continue
        for row in csv.reader(io.StringIO(d["content"])):
            if len(row) < 2:
                continue
            col0 = row[0].strip()
            if not re.match(r"^Axis\s*\d+", col0, flags=re.IGNORECASE):
                continue
            axis_name = re.sub(r"\s+", " ", col0)
            col1 = row[1].strip()

            dom_match = re.search(r"(DOMAIN\s*\d+[^\n\r]*)", col1, flags=re.IGNORECASE)
            if dom_match:
                axis_to_domain[axis_name] = re.sub(r"\s+", " ", dom_match.group(1).strip())
            elif col1:
                lines = [ln.strip() for ln in col1.splitlines() if ln.strip()]
                cat_title = lines[0] if lines else ""
                status_lines = [ln for ln in lines if ln.startswith("สถานะ:")]
                entry = cat_title + (f" [{status_lines[0]}]" if status_lines else "")
                if entry and entry not in axis_to_products[axis_name]:
                    axis_to_products[axis_name].append(entry)

    if not axis_to_domain and not axis_to_products:
        return ""

    domain_axes: defaultdict[str, list[str]] = defaultdict(list)
    for ax, dom in axis_to_domain.items():
        domain_axes[dom].append(ax)

    # Include any axis that appeared in product mapping even if no domain was matched
    unassigned = [ax for ax in axis_to_products if ax not in axis_to_domain]
    if unassigned:
        domain_axes["ไม่ระบุ DOMAIN ในไฟล์ต้นฉบับ"].extend(unassigned)

    def _num_key(text: str, pattern: str) -> int:
        m = re.search(pattern, text, flags=re.IGNORECASE)
        return int(m.group(1)) if m else 9999

    out_lines = [
        f"ผังความสัมพันธ์ {len(domain_axes)} Domain <-> {len(axis_to_domain)} Axis <-> หมวดผลิตภัณฑ์ (สกัดตรงจากไฟล์ต้นฉบับ):",
    ]
    for dom in sorted(domain_axes.keys(), key=lambda x: _num_key(x, r"DOMAIN\s*(\d+)")):
        out_lines.append(f"{dom}:")
        for ax in sorted(domain_axes[dom], key=lambda x: _num_key(x, r"Axis\s*(\d+)")):
            prods = "; ".join(axis_to_products.get(ax, [])) or "ไม่มีหมวดผลิตภัณฑ์จับคู่ในไฟล์"
            out_lines.append(f"  - {ax} <-> {prods}")

    return "\n".join(out_lines)


def canonicalize_domain_axis_map(map_text: str) -> str:
    """
    ใช้ชื่อ DOMAIN/Axis จากทะเบียนที่แพทย์ยืนยัน (ai_service/axis_registry.py) เป็นชื่อหลักแหล่งเดียว
    ส่วนหมวดผลิตภัณฑ์และสถานะ (ตรงขอบเขต / อนุมาน—ยังไม่ยืนยัน ฯลฯ) คงตามตาราง CSV เดิม
    """
    from ai_service import axis_registry as registry

    out = []
    for line in (map_text or "").splitlines():
        header = line.startswith("ผังความสัมพันธ์")  # \b ใช้กับวรรณยุกต์/การันต์ไทยท้ายคำไม่ได้
        dom = re.match(r"^DOMAIN\s*(\d+)\s*[:：\-]", line, flags=re.IGNORECASE)
        axis = re.match(r"^(\s*-\s*)Axis\s*(\d+)\s*[:：\-]\s*.+?\s*<->(.*)$", line, flags=re.IGNORECASE)
        if header:
            out.append("ผังความสัมพันธ์ 12 Domain <-> 39 Axis <-> หมวดผลิตภัณฑ์ "
                       f"(ชื่อโดเมน/แกนตามทะเบียนที่แพทย์ยืนยัน {registry.REGISTRY_VERSION}; หมวดผลิตภัณฑ์และสถานะจากตาราง CSV):")
        elif dom and int(dom.group(1)) in registry.OFFICIAL_12_DOMAINS:
            num = int(dom.group(1))
            out.append(f"DOMAIN {num}: {registry.OFFICIAL_12_DOMAINS[num]}:")
        elif axis and int(axis.group(2)) in registry.OFFICIAL_39_AXES:
            num = int(axis.group(2))
            out.append(f"{axis.group(1)}Axis {num}: {registry.OFFICIAL_39_AXES[num]} <->{axis.group(3)}")
        else:
            out.append(line)
    return "\n".join(out)


def _with_canonical_map(brain: dict) -> dict:
    """เก็บผังจาก CSV ไว้อ้างอิง และให้ผังหลักใช้ชื่อตามทะเบียน (ทำในหน่วยความจำ ไม่แก้ไฟล์แคช)"""
    raw = brain.get("domain_axis_product_map_csv") or brain.get("domain_axis_product_map", "")
    brain["domain_axis_product_map_csv"] = raw
    brain["domain_axis_product_map"] = canonicalize_domain_axis_map(raw)
    return brain


def clean_text_output(text: str) -> str:
    """Remove stray CJK lines/characters/punctuation and collapse excessive blank lines."""
    cleaned_lines = []
    for line in (text or "").splitlines():
        has_cjk = bool(re.search(r"[\u4e00-\u9fff]", line))
        has_cjk_punct = bool(re.search(r"[，。、；：「」『』【】《》]", line))
        has_thai = bool(re.search(r"[ก-๙]", line))
        # Drop lines that are Chinese-only or CJK-punctuation-only (e.g. duplicated Chinese section)
        if (has_cjk or has_cjk_punct) and not has_thai:
            continue
        # Strip any inline CJK characters or CJK punctuation on mixed lines
        line = re.sub(r"[\u4e00-\u9fff，。、；：「」『』【】《》]", "", line)
        cleaned_lines.append(line)
    out = "\n".join(cleaned_lines)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def call_ollama(
    messages: list[dict],
    num_ctx: int = OLLAMA_NUM_CTX,
    temperature: float = 0.05,
    max_tokens: int = 3500,
    timeout: int = OLLAMA_TIMEOUT,
) -> str:
    """Call local Ollama chat API and return cleaned response text."""
    payload = {
        "model": MODEL_NAME,
        "stream": False,
        "options": {
            "num_ctx": num_ctx,
            "temperature": temperature,
            "repeat_penalty": 1.15,
            "num_predict": max_tokens,
        },
        "messages": messages,
    }
    req = urllib.request.Request(
        OLLAMA_CHAT_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
            content = raw.get("message", {}).get("content", "").strip()
            return clean_text_output(content)
    except urllib.error.URLError as e:
        raise RuntimeError(f"เชื่อมต่อ Ollama ไม่ได้ ({OLLAMA_CHAT_URL}): {e}")


def build_knowledge_brain(
    docs: list[dict],
    force_rebuild: bool = False,
    cache_file: str = BRAIN_CACHE_FILE,
) -> dict:
    """Load cached knowledge brain or build a new one from all documents."""
    if os.path.exists(cache_file) and not force_rebuild:
        with open(cache_file, "r", encoding="utf-8") as f:
            cached = json.load(f)
        updated = False
        if "structural_index" not in cached:
            cached["structural_index"] = extract_structural_index(docs)
            updated = True
        if "domain_axis_product_map" not in cached:
            cached["domain_axis_product_map"] = extract_domain_axis_product_map(docs)
            updated = True
        if updated:
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump(cached, f, ensure_ascii=False, indent=2)
        print(f"🧠 โหลด 'สมองความรู้' จาก: {cache_file}")
        return _with_canonical_map(cached)

    print("\n🧠 กำลังสร้าง 'สมองความรู้' แบบละเอียดจากทุกไฟล์ในคลังความรู้...")
    structural_index = extract_structural_index(docs)
    domain_axis_product_map = extract_domain_axis_product_map(docs)

    all_chunks = []
    file_digests = []

    for doc_idx, d in enumerate(docs, start=1):
        chunks = split_chunks_with_overlap(d["content"], chunk_size=1200, overlap=180)
        for idx, ch in enumerate(chunks, start=1):
            all_chunks.append({
                "source": d["file"],
                "chunk_id": idx,
                "text": ch,
            })

        print(f"   • [ไฟล์ {doc_idx}/{len(docs)}] สกัดสาระแบบละเอียดจาก: {d['file']} ({len(chunks)} ส่วน)...")
        file_slices = []
        slice_batch = 5
        for i in range(0, len(chunks), slice_batch):
            sub = chunks[i:i + slice_batch]
            joined_sub = "\n\n".join(f"[ส่วนที่ {i + j + 1}]\n{s}" for j, s in enumerate(sub))
            p_sys = (
                "คุณคือผู้สกัดข้อมูลโครงสร้างคลังความรู้ให้ละเอียดและครบถ้วนทุกประเด็น "
                "ห้ามย่อสั้นจนตัดรายชื่อ ตัวเลข เงื่อนไข หรือกติกาสำคัญทิ้ง "
                "ห้ามแต่งชื่อ Domain หรือ Axis ใหม่ ห้ามย้าย Axis ข้าม Domain โดยพลการ "
                "และห้ามสร้างป้ายกำกับสถานะ (เช่น ตรงขอบเขต / อนุมาน—ยังไม่ยืนยัน) ที่ไม่มีในข้อความต้นฉบับ"
            )
            p_usr = (
                f"สกัดรายละเอียดสำคัญทั้งหมด (ตัวเลขจำนวน ชื่อเต็ม รายละเอียดย่อย เงื่อนไข สถานะตามต้นฉบับ และข้อควรระวัง) "
                f"จากไฟล์ '{d['file']}' ส่วนนี้แบบครบถ้วน:\n\n{joined_sub}"
            )
            part_summary = call_ollama(
                messages=[
                    {"role": "system", "content": p_sys},
                    {"role": "user", "content": p_usr},
                ],
                num_ctx=8192,
                temperature=0.05,
                max_tokens=2200,
            )
            file_slices.append(part_summary)

        d_sys = (
            "คุณคือผู้รวบรวมสาระสำคัญของไฟล์คลังความรู้ให้ละเอียดครบถ้วนทุกมิติ "
            "ห้ามตัดทอนตัวเลข รายการ เงื่อนไข หรือกติกาสำคัญ ห้ามแต่งข้อมูลเพิ่ม "
            "และห้ามสร้างป้ายกำกับสถานะหรือย้ายหมวด/แกนโดยไม่มีหลักฐานในไฟล์ต้นฉบับ"
        )
        d_usr = (
            f"รวมบทสรุปย่อยต่อไปนี้ให้เป็น 'สรุปสาระแบบละเอียดของไฟล์: {d['file']}' "
            f"โดยคงรายละเอียดสำคัญไว้ครบถ้วนไม่ตกหล่น:\n\n" + "\n\n".join(file_slices)
        )
        combined_file_digest = call_ollama(
            messages=[
                {"role": "system", "content": d_sys},
                {"role": "user", "content": d_usr},
            ],
            num_ctx=8192,
            temperature=0.05,
            max_tokens=2800,
        )
        file_digests.append(f"=== สรุปจากไฟล์: {d['file']} ===\n{combined_file_digest}")

    print("   • กำลังประกอบ 'แผนที่สมองความรู้หลัก (Master Brain Map)' แบบละเอียด...")
    m_sys = (
        "คุณคือสถาปนิกฐานความรู้ รวมสรุปจากทุกไฟล์ สารบัญโครงสร้าง และผังความสัมพันธ์ 12 Domain <-> Axis <-> หมวดผลิตภัณฑ์ "
        "ให้เป็นแผนที่สมองความรู้หลักที่ละเอียด ครบทุกไฟล์ "
        "ห้ามย่อสั้นเหลือแค่หัวข้อลอยๆ โดยไม่มีคำอธิบายและเงื่อนไขกำกับ "
        "ห้ามแต่งชื่อ Domain/Axis ใหม่ ห้ามย้าย Axis ข้าม Domain โดยพลการ "
        "และห้ามสร้างป้ายกำกับสถานะที่ไม่มีในไฟล์ต้นฉบับ"
    )
    m_usr = (
        "สร้าง 'แผนที่สมองความรู้หลัก' แบบละเอียดจากข้อมูลต่อไปนี้ โดยอธิบายแต่ละหัวข้อให้ครบถ้วนและไม่ตัดทอนข้อมูลสำคัญ:\n"
        "1. ตัวเลขจำนวนรวมและโครงสร้างหลักทั้งหมด (ระบุจำนวน 12 Domains, 39 Biological Axes, 42 Product Categories และความสัมพันธ์ตามผังต้นฉบับ)\n"
        "2. กติกา วิธีอ่านตาราง แหล่งข้อมูล และเงื่อนไขสำคัญจากเอกสาร (อธิบายให้ครบทุกข้อไม่ตกหล่น)\n"
        "3. ภาพรวมของทุกไฟล์และหมวดหมู่/แกนหลักที่ปรากฏพร้อมขอบเขตหรือรายละเอียดสำคัญ\n"
        "4. ข้อควรระวัง ข้อจำกัด และประเด็นที่ต้องตรวจสอบยืนยันตามเอกสาร\n\n"
        f"--- สารบัญโครงสร้างที่สกัดได้ ---\n{structural_index}\n\n"
        f"--- ผังความสัมพันธ์ 12 Domain <-> Axis <-> หมวดผลิตภัณฑ์ ---\n{domain_axis_product_map}\n\n"
        + "\n\n".join(file_digests)
    )
    brain_map = call_ollama(
        messages=[
            {"role": "system", "content": m_sys},
            {"role": "user", "content": m_usr},
        ],
        num_ctx=8192,
        temperature=0.05,
        max_tokens=3600,
    )

    brain_data = {
        "files_loaded": [d["file"] for d in docs],
        "total_chunks": len(all_chunks),
        "structural_index": structural_index,
        "domain_axis_product_map": domain_axis_product_map,
        "file_digests": file_digests,
        "brain_map": brain_map,
        "chunks": all_chunks,
    }

    cache_dir = os.path.dirname(cache_file)
    if cache_dir:
        os.makedirs(cache_dir, exist_ok=True)
    with open(cache_file, "w", encoding="utf-8") as f:
        json.dump(brain_data, f, ensure_ascii=False, indent=2)

    print(f"✅ บันทึก 'สมองความรู้' สำเร็จที่: {cache_file}")
    return _with_canonical_map(brain_data)
