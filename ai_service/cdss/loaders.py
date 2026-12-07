"""File loaders for multiple document formats and overlapping text chunking."""

import json
import os

TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".csv", ".json",
    ".html", ".htm", ".log", ".ini", ".cfg", ".conf",
}


def read_single_file(file_path: str) -> str:
    """Read a single knowledge file (.txt/.md/.csv/.json/.xlsx/.pdf/.docx)."""
    ext = os.path.splitext(file_path)[1].lower()

    if ext in TEXT_EXTS:
        for enc in ("utf-8-sig", "utf-8", "cp874"):
            try:
                with open(file_path, "r", encoding=enc) as f:
                    content = f.read()
                if ext == ".json":
                    data = json.loads(content)
                    return json.dumps(data, ensure_ascii=False, indent=2)
                return content
            except UnicodeDecodeError:
                continue
            except Exception as e:
                return f"[อ่าน {ext} ไม่ได้: {e}]"
        return ""

    if ext == ".xlsx":
        try:
            import openpyxl
            wb = openpyxl.load_workbook(file_path, data_only=True)
            parts = []
            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                parts.append(f"=== SHEET: {sheet_name} ===")
                for r in range(1, ws.max_row + 1):
                    row_vals = [
                        str(ws.cell(r, c).value).strip()
                        for c in range(1, ws.max_column + 1)
                        if ws.cell(r, c).value is not None and str(ws.cell(r, c).value).strip() != ""
                    ]
                    if row_vals:
                        parts.append(" | ".join(row_vals))
            return "\n".join(parts)
        except ImportError:
            return "[ข้ามไฟล์ XLSX: ยังไม่ได้ติดตั้ง openpyxl]"
        except Exception as e:
            return f"[อ่าน XLSX ไม่ได้: {e}]"

    if ext == ".pdf":
        try:
            from pypdf import PdfReader
            reader = PdfReader(file_path)
            return "\n".join((page.extract_text() or "") for page in reader.pages)
        except ImportError:
            return "[ข้ามไฟล์ PDF: ยังไม่ได้ติดตั้ง pypdf]"
        except Exception as e:
            return f"[อ่าน PDF ไม่ได้: {e}]"

    if ext == ".docx":
        try:
            import docx
            doc = docx.Document(file_path)
            parts = [p.text for p in doc.paragraphs if p.text.strip()]
            for table in doc.tables:
                for row in table.rows:
                    parts.append(" | ".join(cell.text.strip() for cell in row.cells))
            return "\n".join(parts)
        except ImportError:
            return "[ข้ามไฟล์ DOCX: ยังไม่ได้ติดตั้ง python-docx]"
        except Exception as e:
            return f"[อ่าน DOCX ไม่ได้: {e}]"

    return ""


def load_knowledge_files(folder: str) -> list[dict]:
    """Load and prioritize all supported knowledge files from a folder."""
    docs = []
    if not os.path.exists(folder):
        os.makedirs(folder, exist_ok=True)
        return docs

    all_files = []
    for root, _, files in os.walk(folder):
        for fname in sorted(files):
            ext = os.path.splitext(fname)[1].lower()
            if ext not in TEXT_EXTS and ext not in {".xlsx", ".pdf", ".docx"}:
                continue
            full_path = os.path.join(root, fname)
            rel_path = os.path.relpath(full_path, folder)
            all_files.append((rel_path, ext, full_path))

    def priority_key(item):
        name = item[0].lower()
        if "วิธีอ่าน" in name or "guide" in name or "readme" in name:
            return 0
        if "หมวด" in name:
            return 1
        if "โมดูล" in name or "แกน" in name:
            return 2
        return 3

    all_files.sort(key=lambda x: (priority_key(x), x[0]))

    for rel_path, ext, full_path in all_files:
        content = read_single_file(full_path).strip()
        if content and not content.startswith("[ข้ามไฟล์") and not content.startswith("[อ่าน "):
            docs.append({
                "file": rel_path,
                "ext": ext,
                "content": content,
            })
    return docs


def split_chunks_with_overlap(
    text: str,
    chunk_size: int = 1200,
    overlap: int = 180,
) -> list[str]:
    """Split text into overlapping chunks, preferring newline boundaries."""
    chunks = []
    start = 0
    n = len(text)
    while start < n:
        end = min(start + chunk_size, n)
        piece = text[start:end]
        if end < n:
            nl = piece.rfind("\n")
            if nl > int(chunk_size * 0.65):
                end = start + nl
                piece = text[start:end]
        cleaned = piece.strip()
        if cleaned:
            chunks.append(cleaned)
        if end >= n:
            break
        start = max(0, end - overlap)
    return chunks


CASE_EXTS = {".md", ".markdown", ".json", ".txt"}


def load_case_files(folder: str) -> list[dict]:
    """List and load sample case files (.md/.json/.txt) from the cases folder."""
    cases = []
    if not os.path.exists(folder):
        os.makedirs(folder, exist_ok=True)
        return cases

    for root, _, files in os.walk(folder):
        for fname in sorted(files):
            ext = os.path.splitext(fname)[1].lower()
            if ext not in CASE_EXTS:
                continue
            full_path = os.path.join(root, fname)
            rel_path = os.path.relpath(full_path, folder)
            content = read_single_file(full_path).strip()
            if content and not content.startswith("[อ่าน "):
                cases.append({
                    "file": rel_path,
                    "ext": ext,
                    "path": full_path,
                    "content": content,
                })
    return cases
