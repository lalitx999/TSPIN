"""
Query classification and chunk retrieval for the CDSS knowledge brain.

ภาษาไทยไม่มีเว้นวรรคระหว่างคำ ตัวค้นเดิม (ตัดคำด้วย regex) จึงได้ทั้งประโยคเป็น "คำ" เดียวและค้นแทบไม่เจอ
ตัวค้นใหม่ใช้ BM25 บน n-gram ตัวอักษร (ข้อความไทยตัดเป็นชิ้นละ 3 ตัวอักษร คำอังกฤษ/ตัวเลขใช้ทั้งคำ)
ไม่ต้องลงไลบรารีตัดคำ วัดผลด้วย ai_service/cdss/retrieval_eval.py
"""

import math
import re
from collections import Counter

THAI_RUN = re.compile(r"[ก-๛]+")
LATIN_WORD = re.compile(r"[a-z0-9]+")
NGRAM = 3
BM25_K1 = 1.5
BM25_B = 0.75
SOURCE_WEIGHT = 0.3  # ชื่อไฟล์ช่วยนิดหน่อย (เช่น ถาม "วิธีอ่าน" -> ไฟล์วิธีอ่าน)

_INDEX_CACHE: dict = {}

# คลังความรู้เขียนชื่อแกน/โมดูลเป็นภาษาอังกฤษ แต่หมอมักถามเป็นไทย: เติมศัพท์อังกฤษให้คำค้นเมื่อพบคำไทยเหล่านี้
THAI_ENGLISH_TERMS: dict[str, str] = {
    "ไวรัส": "antiviral viral",
    "แบคทีเรีย": "antibacterial bacterial",
    "เชื้อรา": "antifungal fungal",
    "ภูมิคุ้มกัน": "immune",
    "ติดเชื้อ": "infection immune",
    "อักเสบ": "inflammation inflammatory",
    "น้ำตาล": "glucose insulin",
    "อินซูลิน": "insulin",
    "เบาหวาน": "glucose insulin",
    "ไขมัน": "lipid",
    "ไทรอยด์": "thyroid",
    "ต่อมหมวกไต": "adrenal",
    "ลำไส้เล็ก": "small intestinal absorption",
    "ลำไส้ใหญ่": "colon",
    "ลำไส้": "gut intestinal",
    "น้ำดี": "bile",
    "ตับอ่อน": "pancreatic",
    "ตับ": "liver hepatic",
    "ไต": "kidney renal",
    "จุลินทรีย์": "microbiome",
    "ไบโอฟิล์ม": "biofilm",
    "เยื่อบุ": "mucosal",
    "หลอดเลือด": "vascular endothelial",
    "ลิ่มเลือด": "thrombosis",
    "เกล็ดเลือด": "platelet",
    "ความดัน": "blood pressure arterial",
    "พังผืด": "fibrosis",
    "เซลล์เสื่อม": "senescence",
    "เซลล์ชรา": "senescence aging",
    "มะเร็ง": "tumor oncology",
    "แพร่กระจาย": "metastatic",
    "กล้ามเนื้อ": "muscle",
    "กระดูก": "bone",
    "ข้อต่อ": "joint",
    "ฮอร์โมน": "hormone",
    "วัยทอง": "menopausal",
    "สมอง": "neuro brain",
    "นอน": "sleep",
    "ไมโทคอนเดรีย": "mitochondrial",
    "อนุมูลอิสระ": "antioxidant redox",
    "สารพิษ": "detoxification",
}


def expand_query(query: str) -> str:
    """เติมศัพท์ภาษาอังกฤษที่ตรงกับคำไทยในคำถาม (ช่วยค้นข้ามภาษา)"""
    extra = [eng for thai, eng in THAI_ENGLISH_TERMS.items() if thai in (query or "")]
    return f"{query} {' '.join(extra)}" if extra else (query or "")


def tokenize(text: str) -> list[str]:
    """ข้อความไทย -> n-gram ตัวอักษร (ช่วงสั้นกว่า n ใช้ทั้งช่วง) คำอังกฤษ/ตัวเลข -> ทั้งคำ (ยาว ≥ 2)"""
    lowered = (text or "").lower()
    tokens: list[str] = []
    for match in THAI_RUN.finditer(lowered):
        run = match.group(0)
        if len(run) < NGRAM:
            if len(run) >= 2:
                tokens.append(run)
            continue
        tokens.extend(run[i:i + NGRAM] for i in range(len(run) - NGRAM + 1))
    tokens.extend(w for w in LATIN_WORD.findall(lowered) if len(w) >= 2)
    return tokens


class BM25Index:
    """ดัชนี BM25 ของรายการเอกสาร (สร้างครั้งเดียวต่อชุด chunk แล้วใช้ซ้ำ)"""

    def __init__(self, documents: list[str]):
        self.doc_tokens = [Counter(tokenize(d)) for d in documents]
        self.doc_len = [sum(c.values()) for c in self.doc_tokens]
        self.avg_len = (sum(self.doc_len) / len(self.doc_len)) if self.doc_len else 0.0
        df: Counter = Counter()
        for counts in self.doc_tokens:
            df.update(counts.keys())
        n = len(documents)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def scores(self, query: str) -> list[float]:
        q_terms = Counter(tokenize(query))
        out = []
        for counts, length in zip(self.doc_tokens, self.doc_len):
            norm = BM25_K1 * (1 - BM25_B + BM25_B * (length / self.avg_len if self.avg_len else 0))
            score = 0.0
            for term, q_count in q_terms.items():
                tf = counts.get(term)
                if tf:
                    score += self.idf.get(term, 0.0) * (tf * (BM25_K1 + 1)) / (tf + norm) * q_count
            out.append(score)
        return out


def _index_for(chunks: list[dict]) -> tuple:
    key = (id(chunks), len(chunks))
    cached = _INDEX_CACHE.get(key)
    if cached is None:
        cached = (BM25Index([c.get("text", "") for c in chunks]),
                  BM25Index([c.get("source", "") for c in chunks]))
        _INDEX_CACHE.clear()  # เก็บแค่ชุดล่าสุด (สมองความรู้มีชุดเดียว)
        _INDEX_CACHE[key] = cached
    return cached


def retrieve_relevant_chunks(query: str, chunks: list[dict], top_k: int = 6) -> list[dict]:
    """คืน top-k ท่อนที่เกี่ยวข้องที่สุดด้วย BM25 n-gram (ไม่เจอเลย -> คืนท่อนแรก ๆ เหมือนเดิม)"""
    if not chunks:
        return []
    text_index, source_index = _index_for(chunks)
    text_scores = text_index.scores(expand_query(query))
    source_scores = source_index.scores(query)
    ranked = sorted(
        ((t + SOURCE_WEIGHT * s, i) for i, (t, s) in enumerate(zip(text_scores, source_scores))),
        key=lambda x: (-x[0], x[1]),
    )
    hits = [chunks[i] for score, i in ranked if score > 0][:top_k]
    return hits or chunks[:min(top_k, len(chunks))]


def retrieve_relevant_chunks_keyword(query: str, chunks: list[dict], top_k: int = 6) -> list[dict]:
    """ตัวค้นเดิม (เก็บไว้เทียบผลใน retrieval_eval เท่านั้น)"""
    tokens = [t for t in re.findall(r"[ก-๙a-zA-Z0-9\-_]+", query.lower()) if len(t) >= 2]
    scored = []
    for ch in chunks:
        txt_lower = ch["text"].lower()
        src_lower = ch["source"].lower()
        score = 0
        for tok in tokens:
            if tok in txt_lower:
                score += 3
            if tok in src_lower:
                score += 2
        if score > 0:
            scored.append((score, ch))
    scored.sort(key=lambda x: x[0], reverse=True)
    if scored:
        return [item[1] for item in scored[:top_k]]
    return chunks[:min(top_k, len(chunks))]


def classify_query_mode(text: str) -> str:
    """Classify query into 'case', 'structure', or 'general' (in-scope chat)."""
    t = text.strip().lower()
    fact_patterns = [
        r"มีกี่", r"จำนวนเท่าไหร่", r"กี่โดเมน", r"กี่แกน", r"กี่หมวด", r"กี่ไฟล์",
        r"วิธีอ่าน", r"โครงสร้าง", r"กติกา", r"แหล่งข้อมูล", r"สรุป", r"สารบัญ",
        r"ประกอบด้วย", r"แกนที่\s*\d*", r"โดเมนที่\s*\d*", r"หมวดที่\s*\d*",
        r"\baxis\s*\d+", r"\bdomain\s*\d+",
    ]
    clinical_case_markers = [
        "ผู้ป่วย", "คนไข้", "อายุ", "เพศ", "อาการ", "ปวด", "ไข้", "ประวัติ",
        "ผลแล็บ", "lab", "fbs", "hba1c", "ความดัน", "เคส", "โจทย์",
        "สะเก็ดเงิน", "เบาหวาน", "โลหิตจาง", "บวมน้ำ", "ผื่น", "mg/dl", "mmhg",
    ]
    has_clinical = any(m in t for m in clinical_case_markers)
    has_fact = any(re.search(p, t) for p in fact_patterns)
    if has_clinical:
        return "case"
    if has_fact:
        return "structure"
    return "general"


def is_structure_or_fact_question(text: str) -> bool:
    """Distinguish structural/knowledge-base questions from clinical case or general queries."""
    return classify_query_mode(text) == "structure"


def retrieve_verified_qa(query: str, qa_pairs: list[dict], top_k: int = 2) -> list[dict]:
    """Q&A ที่ตรวจแล้วจากชุดทบทวน — ใช้ BM25 n-gram เดียวกับการค้นท่อน"""
    if not qa_pairs:
        return []
    index = BM25Index([f"{p.get('instruction', '')} {p.get('output', '')}" for p in qa_pairs])
    ranked = sorted(((s, i) for i, s in enumerate(index.scores(query or ""))), key=lambda x: (-x[0], x[1]))
    return [qa_pairs[i] for score, i in ranked if score > 0][:top_k]
