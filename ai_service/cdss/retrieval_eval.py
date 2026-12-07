"""
ชุดคำถามทดสอบตัวค้นคลังความรู้ CDSS (แผน ธ.ค. 2026 งาน E2a)

แต่ละข้อ = (คำถามแบบที่หมอ/พยาบาลพิมพ์จริง, ข้อความที่ต้องอยู่ในท่อนที่ถูก)
ท่อนที่ "ถูก" คือท่อนใดก็ได้ที่มีข้อความนั้น (คำตอบอาจอยู่ได้มากกว่าหนึ่งท่อน)

รัน: python -m ai_service.cdss.retrieval_eval
"""

from typing import Callable, Dict, List, Tuple

EVAL_SET: List[Tuple[str, str]] = [
    # จับคู่แกน ↔ หมวดผลิตภัณฑ์ (ถามเป็นภาษาไทย)
    ("แกนไหนเกี่ยวกับสมดุลน้ำตาลในเลือดและอินซูลิน", "สมดุลน้ำตาลในเลือดและอินซูลิน"),
    ("ผลิตภัณฑ์หมวดต้านอนุมูลอิสระมีอะไรบ้าง", "การต้านอนุมูลอิสระและสมดุลรีดอกซ์"),
    ("หมวดดูแลเซลล์ชราเชื่อมกับแกนอะไร", "การดูแลเซลล์ชราและผลกระทบต่อร่างกาย"),
    ("สุขภาพหญิงวัยทองอยู่ในแกนไหน", "สุขภาพหญิงวัยทอง"),
    ("ความดันโลหิตและหลอดเลือดแดงใช้หมวดผลิตภัณฑ์อะไร", "ความดันโลหิตและสุขภาพหลอดเลือดแ"),
    ("หมวดการแข็งตัวของเลือดและการห้ามเลือดมีผลิตภัณฑ์อะไร", "สมดุลการแข็งตัวของเลือดและการห้ามเลือด"),
    ("ข้อต่อ เอ็น เนื้อเยื่อเกี่ยวพัน ใช้หมวดไหน", "สุขภาพข้อต่อ เอ็น และเนื้อเยื่อเกี่ยวพัน"),
    ("ริดสีดวงทวารกับหลอดเลือดโป่งพองอยู่หมวดอะไร", "ริดสีดวงทวารและภาวะหลอดเลือดโป่งพอง"),
    ("กล้ามเนื้อปวดตึงอักเสบ ฟื้นตัวช้า ดูแกนไหน", "ความแข็งแรงกล้ามเนื้อ"),
    ("การกำจัดสารพิษและของเสียเชื่อมกับแกนลำไส้ใหญ่ไหม", "การกำจัดสารพิษและของเ"),
    ("สุขภาพไตและตับอยู่ในแกนไหน", "kidney/ liver health"),
    ("การรับรู้สารอาหารและสมดุลการเติบโตซ่อมแซมเซลล์", "การรับรู้สารอาหารและสมดุลการเติบโต"),
    ("ซ่อมแซมผนังหลอดเลือด endothelial", "Blood Vessel Lining"),
    # กติกา/วิธีอ่านตาราง
    ("วิธีอ่านตารางจับคู่ ห้ามแยกคำเป็น SKU ใช่ไหม", "ไม่แยกคำเป็น SKU"),
    ("แหล่งข้อมูลของ 39 แกน 12 โดเมนมาจากไหน", "กุญแจ 3 ดอก"),
    ("สถานะอนุมานยังไม่ยืนยันหมายถึงอะไร เรื่องทางเดินปัสสาวะ", "ต้องยืนยันขอบเขตทางเดินปัสสาวะ"),
    ("มีทั้งหมดกี่หมวดผลิตภัณฑ์ กี่บรรทัด", "42 หมวด 359 บรรทัดผลิตภัณฑ์"),
    ("ตารางจับคู่แกนกับผลิตภัณฑ์มีกี่แถว", "57 แถวจับคู่"),
    ("ข้อความโมดูลจากเอกสารแกนมีกี่ย่อหน้า", "80 ย่อหน้าต้นฉบับ"),
    # โมดูลตามแกน / โดเมน (ชื่ออังกฤษผสมไทย)
    ("แกนภูมิคุ้มกันต้านไวรัสและแบคทีเรีย", "Antiviral Defense"),
    ("Lipid Lipotoxicity ไขมันเป็นพิษอยู่โดเมนอะไร", "Axis 6: Lipid–Lipotoxicity DOMAIN 2"),
    ("เซลล์เสื่อม senescence SASP ใช้โมดูลอะไร", "Axis 14: Senescence & SASP DOMAIN 3"),
    ("ดูดซึมลำไส้เล็ก น้ำดี ตับอ่อน", "Pancreatic–Bile Function"),
    ("ไบโอฟิล์มลำไส้ใหญ่ เยื่อบุ", "Axis 19: Colon Biofilm & Mucosal Burden DOMAIN 5"),
    ("ลิ่มเลือด เกล็ดเลือด thrombosis", "Platelet Activati"),
    ("พังผืด fibrosis ECM", "Axis 25: Fibrosis & ECM Remodeling"),
    ("ต่อมลูกหมาก สมรรถภาพทางเพศชาย", "สมรรถภาพทางเพศชาย"),
    ("กระเพาะอาหาร ถุงน้ำดี มีโมดูลอะไร", "ถุงน้ำดี"),
    ("มะเร็ง การแพร่กระจาย tumor microenvironment", "Axis 38: Tumor Microenvironment"),
    ("ไทรอยด์เป็นพิษ hyperthyroid ใช้อะไร", "Hyperthyroid"),
]


def _flat(text: str) -> str:
    return " ".join((text or "").split())


def expected_chunk_ids(chunks: List[Dict], marker: str) -> List[int]:
    """ท่อนที่มีข้อความอ้างอิง (มองข้ามการขึ้นบรรทัด/ช่องว่างซ้ำในตาราง CSV)"""
    needle = _flat(marker)
    return [i for i, c in enumerate(chunks) if needle in _flat(c["text"])]


def evaluate(retrieve: Callable[[str, List[Dict], int], List[Dict]], chunks: List[Dict], top_k: int = 3) -> Dict:
    """คืนสัดส่วนข้อที่มีท่อนที่ถูกอยู่ใน top_k (ข้อที่หาท่อนที่ถูกไม่เจอเลยไม่นับ)"""
    hits, total, misses = 0, 0, []
    index_of = {id(c): i for i, c in enumerate(chunks)}
    for query, marker in EVAL_SET:
        expected = set(expected_chunk_ids(chunks, marker))
        if not expected:
            continue
        total += 1
        got = [index_of.get(id(c)) for c in retrieve(query, chunks, top_k)]
        if expected.intersection(got):
            hits += 1
        else:
            misses.append(query)
    return {"hit_rate": hits / total if total else 0.0, "hits": hits, "total": total, "misses": misses}


if __name__ == "__main__":
    import json
    import os
    from .brain import BRAIN_CACHE_FILE
    from .retriever import retrieve_relevant_chunks, retrieve_relevant_chunks_keyword

    with open(BRAIN_CACHE_FILE, encoding="utf-8") as f:
        chunks = json.load(f)["chunks"]
    for name, fn in (("เดิม (คำค้นทั้งก้อน)", retrieve_relevant_chunks_keyword), ("ใหม่ (BM25 n-gram)", retrieve_relevant_chunks)):
        for k in (1, 3, 5):
            r = evaluate(fn, chunks, top_k=k)
            print(f"{name:22} top-{k}: {r['hits']}/{r['total']} = {r['hit_rate']:.0%}")
        print("   พลาด:", r["misses"][:8], os.linesep)
