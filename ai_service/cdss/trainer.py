"""Offline knowledge review & Q&A pairing generator (100% local via Ollama)."""

import json
import os
import random
import re

from .brain import BRAIN_CACHE_FILE, OLLAMA_NUM_CTX, call_ollama
from .responder import (
    parse_canonical_map,
    sanitize_case_text,
    validate_domain_axis_grounding,
)

REVIEW_DATASET_FILE = (
    os.getenv("CDSS_REVIEW_DATASET_FILE", "").strip()
    or os.path.join(os.path.dirname(BRAIN_CACHE_FILE), "tspi_review_dataset.jsonl")
)


def load_review_dataset(dataset_file: str = REVIEW_DATASET_FILE) -> list[dict]:
    """Load verified Q&A pairs from a JSONL review dataset if it exists."""
    if not dataset_file or not os.path.exists(dataset_file):
        return []
    items: list[dict] = []
    with open(dataset_file, "r", encoding="utf-8") as f:
        for line in f:
            raw = line.strip()
            if not raw:
                continue
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict) and obj.get("instruction") and obj.get("output"):
                    items.append(obj)
            except json.JSONDecodeError:
                continue
    return items


def _parse_qa_json(raw_text: str) -> dict | None:
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```json"):
        cleaned = cleaned[7:]
    elif cleaned.startswith("```"):
        cleaned = cleaned[3:]
    if cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start:end + 1]
    try:
        data = json.loads(cleaned)
        if isinstance(data, dict) and data.get("instruction") and data.get("output"):
            return data
    except json.JSONDecodeError:
        return None
    return None


def generate_review_pair(
    source_label: str,
    source_text: str,
    domain_axis_product_map: str,
) -> dict | None:
    """Generate one strictly grounded Thai Q&A review pair from a map entry or chunk."""
    sys_prompt = (
        "คุณคือผู้สร้างชุดคำถาม-คำตอบเพื่อทบทวนคลังความรู้ TSPI (12 Domains, 39 Biological Axes, 42 Product Categories)\n"
        "กติกาเหล็ก:\n"
        "1. ใช้ข้อมูลจาก [ข้อมูลอ้างอิง] ด้านล่างเท่านั้น ห้ามแต่งชื่อ DOMAIN หรือ Axis ใหม่ ห้ามย้าย Axis ข้าม Domain\n"
        "2. ห้ามสร้างป้ายสถานะที่ไม่มีในข้อมูลอ้างอิง ห้ามฟันธงการวินิจฉัยโรค และห้ามสั่งจ่ายยา/คำสั่งรักษา\n"
        "3. ตอบเป็นภาษาไทยเท่านั้น ห้ามมีอักษรหรือเครื่องหมายวรรคตอนภาษาจีนเด็ดขาด\n"
        "4. ตอบกลับเป็น JSON Object เท่านั้น ในรูปแบบ:\n"
        '{"instruction": "คำถามทบทวนที่ชัดเจน", "output": "คำตอบภาษาไทยที่ละเอียด ครบถ้วน และอ้างอิงตรงตามต้นฉบับ"}'
    )
    usr_prompt = (
        f"=== แหล่งอ้างอิง: {source_label} ===\n{source_text[:1800]}\n\n"
        "จงสร้าง 1 คู่คำถาม-คำตอบภาษาไทยที่ถูกต้องตรงตามต้นฉบับ 100% เพื่อใช้ทบทวนความรู้:"
    )

    raw = call_ollama(
        messages=[
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": usr_prompt},
        ],
        num_ctx=OLLAMA_NUM_CTX,
        temperature=0.1,
        max_tokens=1400,
    )
    parsed = _parse_qa_json(raw)
    if not parsed:
        return None

    question = sanitize_case_text(str(parsed["instruction"]))
    answer = sanitize_case_text(str(parsed["output"]))

    # Reject if stray CJK remains or too short
    if re.search(r"[\u4e00-\u9fff，。、；：「」『』【】《》]", question + answer):
        return None
    if len(question) < 12 or len(answer) < 50:
        return None

    # Enforce strict Domain/Axis grounding; reject drifted pairs so dataset stays clean
    checked = validate_domain_axis_grounding(answer, domain_axis_product_map)
    if "[⚠️ หมายเหตุตรวจสอบความถูกต้องตามผังคลังความรู้" in checked:
        return None

    return {
        "instruction": question,
        "input": "",
        "output": answer,
        "source": source_label,
        "grounded": True,
    }


def run_review_batch(
    brain_data: dict,
    target_count: int = 10,
    dataset_file: str = REVIEW_DATASET_FILE,
) -> list[dict]:
    """Generate a batch of verified Q&A review pairs and append them to JSONL."""
    domain_map = brain_data.get("domain_axis_product_map", "")
    _, _, map_entries = parse_canonical_map(domain_map)
    chunks = brain_data.get("chunks", [])

    candidates: list[tuple[str, str]] = []
    for dom, ax_line in map_entries:
        candidates.append(("ผัง 12 Domain <-> 39 Axis <-> หมวดผลิตภัณฑ์", f"{dom}\n  - {ax_line}"))
    for ch in chunks:
        if len(ch.get("text", "").strip()) >= 80:
            candidates.append((f"{ch['source']} | ส่วนที่ {ch['chunk_id']}", ch["text"]))

    if not candidates:
        print("❌ ไม่พบข้อมูลสำหรับสร้างชุดทบทวนความรู้")
        return []

    existing = load_review_dataset(dataset_file)
    existing_questions = {item.get("instruction", "").strip() for item in existing}

    new_pairs: list[dict] = []
    attempts = 0
    max_attempts = max(target_count * 3, 10)
    random.shuffle(candidates)

    print(f"\n🧠 กำลังสร้างชุดทบทวนความรู้แบบจับคู่ (เป้าหมาย {target_count} คู่)...")
    while len(new_pairs) < target_count and attempts < max_attempts:
        source_label, source_text = candidates[attempts % len(candidates)]
        attempts += 1
        print(f"   • [พยายาม {attempts}/{max_attempts}] ทบทวนจาก: {source_label}...")
        pair = generate_review_pair(source_label, source_text, domain_map)
        if not pair:
            print("     ↪ ข้าม (ไม่ผ่านเกณฑ์ Strict Grounding / JSON)")
            continue
        if pair["instruction"] in existing_questions:
            continue
        existing_questions.add(pair["instruction"])
        new_pairs.append(pair)
        print(f"     ✅ ผ่านเกณฑ์ ({len(new_pairs)}/{target_count})")

    if new_pairs:
        parent_dir = os.path.dirname(dataset_file)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
        with open(dataset_file, "a", encoding="utf-8") as f:
            for item in new_pairs:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")
        print(f"\n💾 บันทึกชุดทบทวนเพิ่ม {len(new_pairs)} คู่ ที่: {dataset_file}")
    else:
        print("\n⚠️ รอบนี้ยังไม่ได้คู่คำถาม-คำตอบที่ผ่านเกณฑ์")

    return new_pairs


def run_interactive_review_loop(
    brain_data: dict,
    batch_size: int = 10,
    dataset_file: str = REVIEW_DATASET_FILE,
) -> None:
    """Interactive loop for generating verified Q&A review batches."""
    print("\n" + "=" * 64)
    print("🧠 TSPI Knowledge Review & Pairing Mode (100% Offline)")
    print("=" * 64)
    existing = load_review_dataset(dataset_file)
    print(f"📊 ชุดทบทวนที่มีอยู่แล้ว: {len(existing)} คู่ ({dataset_file})")

    round_num = 1
    while True:
        print(f"\n--- รอบที่ {round_num} (เป้าหมาย +{batch_size} คู่) ---")
        run_review_batch(brain_data, target_count=batch_size, dataset_file=dataset_file)
        total_now = len(load_review_dataset(dataset_file))
        print(f"📈 รวมชุดทบทวนทั้งหมดในคลัง: {total_now} คู่")
        choice = input("\n👉 กด [Enter] เพื่อทบทวนต่ออีกรอบ หรือพิมพ์ 'exit' เพื่อกลับเมนูหลัก: ").strip().lower()
        if choice == "exit":
            print("✨ กลับสู่โหมดวิเคราะห์และตอบคำถาม...")
            break
        round_num += 1
