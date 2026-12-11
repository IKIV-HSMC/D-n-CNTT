"""
Trích xuất văn bản từ 3 định dạng: PDF, DOCX, PPTX.
Chạy trong BackgroundTasks của FastAPI – mọi lỗi đều được bắt và ghi vào DB.
"""
import re
import io
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import pdfplumber
from docx import Document as DocxDocument
from pptx import Presentation
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.models.document import Document, DocumentStatus
from app.core.database import AsyncSessionLocal
from app.services.text_cleaner import clean_academic_text

# Các loại placeholder không phải nội dung bài học trong PowerPoint:
# SLIDE_NUMBER (13), HEADER (14), FOOTER (15), DATE (16)
_PPTX_NON_CONTENT_PLACEHOLDER_TYPES = frozenset({13, 14, 15, 16})
_PPTX_NOISE_SHAPE_NAME_RE = re.compile(
    r"^(?:date|footer|slide\s*number|header|number\s*placeholder)\b",
    re.IGNORECASE,
)
_GENERIC_TABLE_HEADERS = frozenset({
    ("question", "answer"),
    ("characteristic", "description"),
    ("term", "definition"),
    ("khái niệm", "giải thích"),
    ("thuật ngữ", "định nghĩa"),
    ("stt", "nội dung"),
})


# ── Text normalization ────────────────────────────────────────────────────────

def _normalize(text: str) -> str:
    """Chuẩn hóa văn bản: bỏ ký tự điều khiển, bảo toàn thụt lề danh sách bullet, chuẩn hóa khoảng trắng."""
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    out_lines: list[str] = []
    for raw_line in text.splitlines():
        m_indent = re.match(r"^( {2,8})(?=[-*•◦▪➢►+]\s)", raw_line)
        if m_indent:
            prefix = "  " * min(4, len(m_indent.group(1)) // 2)
            rest = re.sub(r"[ \t]+", " ", raw_line[len(m_indent.group(1)):]).strip()
            out_lines.append(f"{prefix}{rest}" if rest else "")
        else:
            out_lines.append(re.sub(r"[ \t]+", " ", raw_line).strip())
    joined = "\n".join(out_lines)
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    return joined.strip()


def _format_table_rows(rows_cells: list[list[str]]) -> list[str]:
    """Chuyển bảng 2 cột hoặc nhiều cột thành cấu trúc 'Khái niệm: Thuộc tính...' thân thiện với thuật toán cây."""
    if not rows_cells:
        return []
    out: list[str] = []
    header: list[str] | None = None
    first = rows_cells[0]
    if len(first) == 2 and tuple(c.lower() for c in first) in _GENERIC_TABLE_HEADERS:
        rows_cells = rows_cells[1:]
    elif len(first) >= 3 and all(len(c) <= 40 and not c.endswith(".") for c in first):
        header = first
        rows_cells = rows_cells[1:]

    for cells in rows_cells:
        if not cells:
            continue
        if len(cells) == 1:
            out.append(cells[0])
        elif len(cells) == 2:
            out.append(f"- {cells[0]}: {cells[1]}")
        else:
            key = cells[0]
            if header and len(header) == len(cells):
                details = "; ".join(f"{header[i]}: {cells[i]}" for i in range(1, len(cells)) if cells[i])
            else:
                details = "; ".join(c for c in cells[1:] if c)
            if details:
                out.append(f"- {key}: {details}")
    return out


# ── Extractors ────────────────────────────────────────────────────────────────

def _extract_pdf_structured_page(page, body_font_size: float, base_x0: float) -> str:
    """Phân tích kích cỡ font, độ đậm (Bold) và tọa độ lề trái x0 để khôi phục Heading & Bullet từ PDF."""
    chars = getattr(page, "chars", None)
    if not isinstance(chars, list) or not chars or not isinstance(chars[0], dict):
        return (page.extract_text() or "").strip()

    # Gom ký tự theo dòng dựa trên tọa độ 'top' (sai số ~3pt)
    sorted_chars = sorted(chars, key=lambda c: (round(float(c.get("top", 0.0)) / 3.0), float(c.get("x0", 0.0))))
    raw_lines: list[list[dict]] = []
    current_top_bucket: int | None = None
    for ch in sorted_chars:
        txt = ch.get("text", "")
        if not isinstance(txt, str):
            continue
        bucket = round(float(ch.get("top", 0.0)) / 3.0)
        if current_top_bucket is None or abs(bucket - current_top_bucket) > 1:
            raw_lines.append([ch])
            current_top_bucket = bucket
        else:
            raw_lines[-1].append(ch)

    page_lines: list[str] = []
    for line_chars in raw_lines:
        # Khôi phục khoảng trắng giữa các từ nếu khoảng cách x0 > 1.8pt
        parts: list[str] = []
        prev_x1: float | None = None
        sizes: list[float] = []
        bold_count = 0
        visible_count = 0
        min_x0: float | None = None

        for ch in line_chars:
            t = ch.get("text", "")
            x0 = float(ch.get("x0", 0.0))
            x1 = float(ch.get("x1", x0))
            if prev_x1 is not None and (x0 - prev_x1) > 2.0 and parts and not parts[-1].endswith(" ") and not t.startswith(" "):
                parts.append(" ")
            parts.append(t)
            prev_x1 = x1
            if t.strip():
                visible_count += 1
                sz = float(ch.get("size", 0.0) or 0.0)
                if sz > 0:
                    sizes.append(sz)
                fname = str(ch.get("fontname", "")).lower()
                if any(w in fname for w in ("bold", "black", "heavy", "semibold", "-bd", "demi")):
                    bold_count += 1
                if min_x0 is None or x0 < min_x0:
                    min_x0 = x0

        line_str = re.sub(r"[ \t]+", " ", "".join(parts)).strip()
        if not line_str:
            continue

        avg_size = (sum(sizes) / len(sizes)) if sizes else body_font_size
        is_bold = visible_count > 0 and (bold_count / visible_count) >= 0.65
        indent_px = max(0.0, (min_x0 or base_x0) - base_x0)

        # Nhận diện bullet có thụt lề trong PDF
        m_bullet = re.match(r"^(?:[•◦▪➢►\*]|-(?=\s))\s*(.+)$", line_str)
        if m_bullet:
            nest = min(3, int(indent_px // 16))
            page_lines.append(f"{'  ' * nest}- {m_bullet.group(1).strip()}")
            continue

        is_short_heading_candidate = (
            2 <= len(line_str.split()) <= 16
            and len(line_str) <= 115
            and not line_str.endswith((".", ",", ";"))
        )
        if body_font_size > 0 and is_short_heading_candidate:
            if avg_size >= body_font_size * 1.26:
                page_lines.append(f"# {line_str}")
                continue
            if avg_size >= body_font_size * 1.12 or (is_bold and avg_size >= body_font_size * 0.98 and len(line_str.split()) <= 12):
                page_lines.append(f"## {line_str}")
                continue

        page_lines.append(line_str)

    return "\n".join(page_lines)


def _extract_pdf(content: bytes) -> tuple[str, int]:
    """Trích xuất text + phân cấp cấu trúc chữ (font size, bold, bullet indent) từ PDF."""
    pages: list[str] = []
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        page_count = len(pdf.pages)
        # Thống kê cỡ chữ phổ biến nhất (body font size) và lề trái chuẩn trên toàn tài liệu
        all_sizes: list[float] = []
        all_x0: list[float] = []
        has_char_stream = False
        for p in pdf.pages[:15]:
            p_chars = getattr(p, "chars", None)
            if isinstance(p_chars, list) and p_chars and isinstance(p_chars[0], dict):
                has_char_stream = True
                for ch in p_chars:
                    if str(ch.get("text", "")).strip():
                        sz = round(float(ch.get("size", 0.0) or 0.0), 1)
                        if sz > 0:
                            all_sizes.append(sz)
                        all_x0.append(round(float(ch.get("x0", 0.0)), 1))

        body_size = 0.0
        base_x0 = 0.0
        if has_char_stream and all_sizes:
            from collections import Counter as _Counter
            body_size = _Counter(all_sizes).most_common(1)[0][0]
            sorted_x0 = sorted(all_x0)
            base_x0 = sorted_x0[max(0, len(sorted_x0) // 10)]

        for page in pdf.pages:
            if has_char_stream and body_size > 0:
                text = _extract_pdf_structured_page(page, body_size, base_x0)
            else:
                text = page.extract_text() or ""
            if text.strip():
                pages.append(text.strip())

    full_text = _normalize("\n\n".join(pages))
    cleaned = clean_academic_text(full_text)
    return (cleaned or full_text), page_count


def _docx_paragraph_outline_prefix(para) -> str:
    """Đọc Heading style, List style và mức thụt lề XML (outlineLvl / ilvl) gốc của Word."""
    style_obj = getattr(para, "style", None)
    raw_style = getattr(style_obj, "name", "")
    style_name = raw_style.strip().lower() if isinstance(raw_style, str) else ""

    if style_name:
        if style_name in {"title", "subtitle"}:
            return "# "
        m_h = re.match(r"^(?:heading|tiêu\s*đề)\s*(\d+)$", style_name)
        if m_h:
            lvl = min(4, max(1, int(m_h.group(1))))
            return "#" * lvl + " "

    # Kiểm tra outlineLvl hoặc list ilvl trong XML của đoạn văn nếu có
    p_elem = getattr(para, "_p", None)
    if p_elem is not None and hasattr(p_elem, "xpath"):
        try:
            outline_vals = p_elem.xpath("./w:pPr/w:outlineLvl/@w:val")
            if outline_vals:
                lvl = min(4, max(1, int(outline_vals[0]) + 1))
                return "#" * lvl + " "
            ilvl_vals = p_elem.xpath("./w:pPr/w:numPr/w:ilvl/@w:val")
            if ilvl_vals:
                ilvl = min(3, max(0, int(ilvl_vals[0])))
                return f"{'  ' * ilvl}- "
        except Exception:
            pass

    if "list" in style_name or "bullet" in style_name:
        m_lvl = re.search(r"(\d+)$", style_name)
        ilvl = min(3, max(0, int(m_lvl.group(1)) - 1)) if m_lvl else 0
        return f"{'  ' * ilvl}- "

    # Nhận diện dòng tiêu đề tự định dạng bằng in đậm toàn bộ (ngắn, không kết thúc bằng dấu chấm câu)
    txt = (getattr(para, "text", "") or "").strip()
    runs = [r for r in getattr(para, "runs", []) if (getattr(r, "text", "") or "").strip()]
    if (
        runs
        and 2 <= len(txt.split()) <= 14
        and len(txt) <= 90
        and not txt.endswith((".", "!", "?", ";", ",", ":"))
        and not re.match(r"^[-*•◦▪➢►+]\s+", txt)
        and all(getattr(r, "bold", None) is True for r in runs)
    ):
        return "## "

    return ""


def _extract_docx(content: bytes) -> tuple[str, int]:
    """Trích xuất text từ DOCX bảo toàn phân cấp Heading 1..4, List level, Bảng và ranh giới đoạn văn."""
    doc = DocxDocument(io.BytesIO(content))
    items: list[tuple[str, str]] = []  # (kind: 'heading' | 'bullet' | 'para', text)

    for para in doc.paragraphs:
        txt = (para.text or "").strip()
        if not txt:
            continue
        prefix = _docx_paragraph_outline_prefix(para)
        if prefix.startswith("#"):
            txt = re.sub(r"^#{1,6}\s+", "", txt)
            items.append(("heading", f"{prefix}{txt}"))
        elif prefix.endswith("- "):
            txt = re.sub(r"^[-*•◦▪+]\s+", "", txt)
            items.append(("bullet", f"{prefix}{txt}"))
        else:
            kind = "bullet" if re.match(r"^[-*•◦▪➢►+]\s+", txt) else "para"
            items.append((kind, txt))

    for table in doc.tables:
        rows_cells: list[list[str]] = []
        for row in table.rows:
            cells = [re.sub(r"\s+", " ", cell.text).strip() for cell in row.cells if cell.text.strip()]
            if cells:
                rows_cells.append(cells)
        for tbl_line in _format_table_rows(rows_cells):
            items.append(("bullet", tbl_line))

    chunks: list[str] = []
    for idx, (kind, line_txt) in enumerate(items):
        if idx == 0:
            chunks.append(line_txt)
            continue
        prev_kind = items[idx - 1][0]
        # Hai đoạn văn xuôi liên tiếp trong Word luôn ngăn cách bằng dòng trống (\n\n);
        # trong khi Heading gắn với nội dung ngay dưới và các dòng Bullet liên tiếp giữ nguyên (\n).
        if kind == "heading" or (kind == "para" and prev_kind != "heading"):
            chunks.append("\n\n" + line_txt)
        else:
            chunks.append("\n" + line_txt)

    full_text = _normalize("".join(chunks))
    cleaned = clean_academic_text(full_text)
    return (cleaned or full_text), len(doc.paragraphs)


def _is_pptx_noise_shape(shape) -> bool:
    """Kiểm tra shape trong PPTX có phải Date / Footer / Slide Number / Header ở góc slide không."""
    raw_name = getattr(shape, "name", None)
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    if name and _PPTX_NOISE_SHAPE_NAME_RE.match(name):
        return True
    if getattr(shape, "is_placeholder", False) is True:
        try:
            ph_type = int(shape.placeholder_format.type)
            if ph_type in _PPTX_NON_CONTENT_PLACEHOLDER_TYPES:
                return True
        except Exception:
            pass
    return False


def _is_pptx_title_shape(shape, slide_title_shape) -> bool:
    if slide_title_shape is not None and shape == slide_title_shape:
        return True
    if getattr(shape, "is_placeholder", False) is True:
        try:
            # TITLE = 1, CENTER_TITLE = 3
            if int(shape.placeholder_format.type) in {1, 3}:
                return True
        except Exception:
            pass
    raw_name = getattr(shape, "name", None)
    return isinstance(raw_name, str) and raw_name.strip().lower().startswith("title")


def _iter_pptx_shapes(shapes):
    """Duyệt đệ quy tất cả shape trong slide, bao gồm cả Group Shape (sơ đồ khối nhóm)."""
    for shape in shapes:
        if _is_pptx_noise_shape(shape):
            continue
        # MSO_SHAPE_TYPE.GROUP == 6
        sub_shapes = getattr(shape, "shapes", None)
        if getattr(shape, "shape_type", None) == 6 and sub_shapes is not None:
            yield from _iter_pptx_shapes(sub_shapes)
        else:
            yield shape


def _extract_pptx(content: bytes) -> tuple[str, int]:
    """Trích xuất text từ PPTX bảo toàn Tiêu đề Slide (# ), cấp độ Bullet (para.level), Group Shape và Bảng."""
    prs = Presentation(io.BytesIO(content))
    slides_text: list[str] = []

    for slide in prs.slides:
        title_lines: list[str] = []
        body_lines: list[str] = []
        slide_title_shape = getattr(slide.shapes, "title", None) if hasattr(slide, "shapes") else None
        # Nếu mock object tự sinh MagicMock cho slide.shapes.title không nằm trong slide.shapes thì bỏ qua
        if slide_title_shape is not None and slide_title_shape not in slide.shapes:
            slide_title_shape = None

        for shape in _iter_pptx_shapes(slide.shapes):
            is_title = _is_pptx_title_shape(shape, slide_title_shape)

            if getattr(shape, "has_text_frame", False) is True:
                for para in shape.text_frame.paragraphs:
                    text = (para.text or "").strip()
                    if not text:
                        continue
                    text = re.sub(r"^\s*\[?\bSlide\s*\d+\]?\s*[:\-–.]?\s*", "", text, flags=re.IGNORECASE).strip()
                    if not text:
                        continue
                    if is_title:
                        title_lines.append(f"# {text}")
                    else:
                        raw_lvl = getattr(para, "level", 0)
                        lvl = raw_lvl if isinstance(raw_lvl, int) and 0 <= raw_lvl <= 4 else 0
                        clean_bullet = re.sub(r"^[-*•◦▪➢►+]\s+", "", text)
                        body_lines.append(f"{'  ' * lvl}- {clean_bullet}")

            if getattr(shape, "has_table", False) is True:
                rows_cells: list[list[str]] = []
                for row in shape.table.rows:
                    cells = [re.sub(r"\s+", " ", cell.text).strip() for cell in row.cells if cell.text.strip()]
                    if cells:
                        rows_cells.append(cells)
                body_lines.extend(_format_table_rows(rows_cells))

        if slide.has_notes_slide:
            notes_frame = slide.notes_slide.notes_text_frame
            if notes_frame:
                notes = (notes_frame.text or "").strip()
                if notes:
                    body_lines.append(f"- Ghi chú: {notes}")

        # Nếu slide chỉ có 1 dòng body duy nhất (không có title_shape), giữ nguyên dạng văn bản thường để tương thích
        if not title_lines and len(body_lines) == 1 and body_lines[0].startswith("- "):
            slide_parts = [body_lines[0][2:]]
        else:
            slide_parts = [*title_lines, *body_lines]

        if slide_parts:
            slides_text.append("\n".join(slide_parts))

    full_text = _normalize("\n\n".join(slides_text))
    cleaned = clean_academic_text(full_text)
    return (cleaned or full_text), len(prs.slides)


def extract_text_from_bytes(file_type: str, content: bytes) -> tuple[str, int]:
    """Extract text from an uploaded file without writing it to disk."""
    if file_type == "pdf":
        return _extract_pdf(content)
    if file_type == "docx":
        return _extract_docx(content)
    if file_type == "pptx":
        return _extract_pptx(content)
    raise ValueError(f"Loại file không hỗ trợ: {file_type}")


def _save_extracted_json(
    file_path: str,
    doc_uuid: str,
    file_type: str,
    page_count: int,
    text: str,
    original_filename: Optional[str] = None,
) -> Path:
    """Ghi kết quả trích xuất ra file JSON trong thư mục storage."""
    json_path = Path(file_path).with_suffix(".json")
    json_path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "document_id": str(doc_uuid),
        "original_filename": original_filename or Path(file_path).name,
        "stored_filename": Path(file_path).name,
        "file_type": file_type,
        "page_count": page_count,
        "status": DocumentStatus.extracted.value,
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "extracted_text": text,
    }
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return json_path


# ── Background task entry point ───────────────────────────────────────────────

async def extract_text_background(
    document_id: str,
    file_path: str,
    file_type: str,
    original_filename: Optional[str] = None,
) -> None:
    """
    Được gọi từ FastAPI BackgroundTasks sau khi upload thành công.
    Đọc file từ disk, trích xuất text, cập nhật DB và xuất file JSON trong storage.
    """
    doc_uuid = uuid.UUID(str(document_id)) if isinstance(document_id, str) else document_id
    async with AsyncSessionLocal() as db:
        try:
            # Cập nhật status -> extracting
            await _update_status(db, doc_uuid, DocumentStatus.extracting)

            # Đọc file và trích xuất trên threadpool để không khóa cứng asyncio event loop
            def _read_and_extract() -> tuple[str, int]:
                raw_bytes = Path(file_path).read_bytes()
                return extract_text_from_bytes(file_type, raw_bytes)

            text, page_count = await run_in_threadpool(_read_and_extract)

            # Kiểm tra file có text không (PDF scan)
            if not text or len(text.strip()) < 10:
                await _update_failed(
                    db,
                    doc_uuid,
                    "Tài liệu không chứa văn bản có thể trích xuất (có thể là file scan ảnh)",
                )
                return

            # Cập nhật status -> extracted
            await db.execute(
                update(Document)
                .where(Document.id == doc_uuid)
                .values(
                    status=DocumentStatus.extracted,
                    extracted_text=text,
                    page_count=page_count,
                    error_message=None,
                )
            )
            await db.commit()

            # Ghi kết quả trích xuất ra file JSON trong storage
            try:
                _save_extracted_json(
                    file_path=file_path,
                    doc_uuid=str(doc_uuid),
                    file_type=file_type,
                    page_count=page_count,
                    text=text,
                    original_filename=original_filename,
                )
            except Exception:
                pass

        except Exception as exc:  # noqa: BLE001
            await _update_failed(db, doc_uuid, str(exc))


async def _update_status(
    db: AsyncSession, doc_uuid: uuid.UUID, status: DocumentStatus
) -> None:
    await db.execute(
        update(Document).where(Document.id == doc_uuid).values(status=status)
    )
    await db.commit()


async def _update_failed(
    db: AsyncSession, doc_uuid: uuid.UUID, error_message: str
) -> None:
    await db.execute(
        update(Document)
        .where(Document.id == doc_uuid)
        .values(status=DocumentStatus.failed, error_message=error_message)
    )
    await db.commit()
