"""
mindmap_engine.py - Thuật toán Phân tích Bố cục Tài liệu & Thống kê TF-IDF (100% Thuật toán thuần túy, Offline, Không dùng AI/LLM)

Quy trình thuật toán 3 pha:
1. Pha Phân tích Cấu trúc Đa tầng (Structural Grammar Parser):
   - Nhận diện Heading gốc từ DOCX/PDF/PPTX (# .. ####), đề mục đánh số (CHƯƠNG, PHẦN, I., 1., 1.1., 1.1.1., a)),
     tiêu đề Slide (tự động gộp các slide tiếp nối 'cont.' / 'tiếp theo'), cây danh sách Bullet đa cấp (- /   - /     -),
     bảng dữ liệu 2 cột & nhiều cột, cặp Khái niệm: Giải thích (:/–/-) và mẫu câu định nghĩa Việt - Anh.
   - Dự phòng Văn xuôi (TF-IDF Extractive Segmentation): Nếu tài liệu không có đề mục/bullet, tự động phân đoạn,
     chấm điểm câu bằng trọng số TF-IDF × vị trí để trích xuất nhánh chủ đề và các ý chi tiết.
2. Pha Cân bằng Cây & Rút gọn Nhãn (Tree Balancing & Phrase Boundary Labeler):
   - Khử trùng lặp nhánh anh em, loại bỏ mục lá rỗng, cắt nhãn theo ranh giới hư từ (không cụt từ cuối câu).
3. Pha Sinh Flashcard Thuật toán Song ngữ (Deterministic Flashcard Synthesis):
   - Sinh thẻ Hỏi-Đáp trực tiếp, thẻ Định nghĩa khái niệm, thẻ Liệt kê cấu trúc nhánh con và thẻ Điền khuyết (Cloze TF-IDF).
"""
from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from dataclasses import dataclass, field

from app.services.text_cleaner import (
    clean_academic_text,
    extract_clean_title_hint,
    is_metadata_or_noise_line,
    is_noise_heading,
)

# ----------------------------------------------------------------- cấu hình thuật toán
MAX_CHILDREN_PER_SECTION = 10
MAX_CARDS_PER_SECTION = 8
MAX_TOTAL_NODES = 240
MAX_TOTAL_CARDS = 120
LABEL_MAX = 58

BOILER = {
    "LỜI CẢM ƠN", "LỜI CAM ĐOAN", "DANH MỤC HÌNH ẢNH", "DANH MỤC BẢNG", "MỤC LỤC",
    "DANH MỤC TỪ VIẾT TẮT", "DANH MỤC KÝ HIỆU", "LỜI MỞ ĐẦU", "NHẬN XÉT CỦA GIẢNG VIÊN",
}
END_MARKERS = {"TÀI LIỆU THAM KHẢO", "PHỤ LỤC", "REFERENCES", "BIBLIOGRAPHY"}
INSTITUTION = ("TỔNG LIÊN ĐOÀN", "TRƯỜNG", "KHOA", "THÀNH PHỐ", "BÁO CÁO", "THIẾT KẾ GIAO DIỆN")

STOP_VI = set("""
và là của các những một cho trong để với được có khi theo từ đến này đó không như về hoặc tại
bằng nhưng cũng đã sẽ rất nên mà thì vì nếu hay bởi sau trước trên dưới ra vào lại còn đang cần phải
mỗi mọi nhiều ít cả khác đều chỉ rằng thế nào gì ai đâu nơi sự việc cách phần mục
""".split())

STOP_EN = set("""
the is are was were be been being of to in and for that with as on by this which from or an a
can may should must could would will shall it its they their them these those there here where when
what how who whom whose into onto than then so such more most some any all each every other another
not no nor only also very just about over under between through during before after above below
""".split())

STOP = STOP_VI | STOP_EN

DANGLE_END_WORDS = STOP | {
    "gồm", "nhằm", "giúp", "làm", "tạo", "mang", "dùng", "sử", "áp", "thực",
    "năm", "tháng", "ngày", "thứ", "lần", "bởi", "nhờ", "qua", "vào", "cùng", "đối", "vừa",
    "including", "such", "using", "based", "related", "between", "within", "without",
}

_LEADING_DISCOURSE_RE = re.compile(
    r"^(?:"
    r"(?:Vì\s+thế|Vì\s+vậy|Do\s+đó|Tuy\s+nhiên|Ngoài\s+ra|Bên\s+cạnh\s+đó|Mặt\s+khác|"
    r"Đồng\s+thời|Đặc\s+biệt|Nhìn\s+chung|Tóm\s+lại|Thật\s+vậy|Trước\s+hết|Cuối\s+cùng|"
    r"Có\s+thể\s+(?:khẳng\s+định|nói|thấy|nhận\s+thấy)(?:\s+rằng)?|"
    r"However|Therefore|Furthermore|Moreover|In\s+addition|For\s+example|For\s+instance|"
    r"In\s+conclusion|Overall|Specifically|Consequently|Meanwhile)\s*,\s+"
    r"|"
    r"(?:Trong\s+(?:nền|bối\s+cảnh|quá\s+trình|lịch\s+sử|chương\s+trình|thời\s+kỳ|giai\s+đoạn)\b[^,]{0,48}|"
    r"Qua\s+[^,]{3,42}|Từ\s+một\s+[^,]{3,42}|Không\s+chỉ\s+[^,]{4,60}|"
    r"Not\s+only\s+[^,]{4,60}|In\s+the\s+(?:context|field|history|era)\s+of\s+[^,]{3,48})\s*,\s+"
    r")",
    re.IGNORECASE,
)

_ANAPHORIC_SUBJECTS = {
    "đây", "đó", "đấy", "ông", "bà", "anh", "chị", "nó", "họ",
    "tác giả", "nhà thơ", "nhà văn", "bài thơ", "tác phẩm", "bài viết", "đoạn trích",
    "this", "that", "it", "they", "these", "those",
}

_DASH_NARRATIVE_VERB_RE = re.compile(
    r"\b(?:đã|đang|sẽ|vừa|được|không\s+chỉ|góp\s+phần|trở\s+thành|lựa\s+chọn|"
    r"was|were|has|have|had|did)\b",
    re.IGNORECASE,
)

_MILESTONE_FACT_RE = re.compile(
    r"^(?P<subj>[A-ZÀ-ỸĐ][^,.;]{2,48}?)\s+"
    r"(?:được\s+(?:sáng\s+tác|thành\s+lập|công\s+bố|phát\s+triển|xây\s+dựng|ra\s+mắt|ban\s+hành|phổ\s+nhạc)|"
    r"còn\s+được\s+[^,.;]{2,36}?\s+phổ\s+nhạc|ra\s+đời)\b.*?\b(?P<year>(?:18|19|20)\d{2})\b"
)

CAPTION_RE = re.compile(r"^(?:Hình|Bảng|Figure|Fig\.|Table)\s+\d+\s*[\.:]", re.IGNORECASE)
MD_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$")
BULLET_LINE_RE = re.compile(r"^(?P<indent> *)(?:[-*•◦▪➢►+]|(?:\d+|[a-zA-Z])[\)])\s+(?P<body>.+)$")

# Hệ thống đánh số đề mục phân cấp (CHƯƠNG I, PHẦN 1, I., 1., 1.1., 1.1.1.)
PART_CHAPTER_RE = re.compile(
    r"^(?:CHƯƠNG|CHAPTER|PHẦN|PART|BÀI|LESSON|MODULE|UNIT)\s+(?:[IVXLCDM]+|\d+)\s*[:\.\-–]\s*(.+)$",
    re.IGNORECASE,
)
ROMAN_HEADING_RE = re.compile(r"^(?P<num>I|II|III|IV|V|VI|VII|VIII|IX|X|XI|XII)[\.\)]\s+(?P<title>[A-ZÀ-ỸĐ].{2,95})$")
DECIMAL_MULTI_RE = re.compile(r"^(?P<num>\d+(?:\.\d+){1,3})\.?\s+(?P<title>\S.{2,100})$")
DECIMAL_TOP_RE = re.compile(r"^(?P<num>\d{1,2})\.\s+(?P<title>[A-ZÀ-ỸĐ][^\.!?]{2,88})$")
QA_HEADING_RE = re.compile(r"^(?:Câu(?:\s+hỏi)?|Question|Bài(?:\s+tập)?)\s+\d+\s*[:\.]\s*(.+)$", re.IGNORECASE)

# Cặp Khái niệm : Giải thích hoặc Khái niệm – Giải thích
KV_RE = re.compile(
    r"^(?:\d+[\.\)]\s*)?(?P<k>[^:：|–—]{2,68}?)\s*(?:[:：]|\s[–—-]\s)\s*(?P<v>\S.{10,})$"
)

# Mẫu câu định nghĩa Tiếng Việt & Tiếng Anh
DEF_VI_RE = re.compile(
    r"^(?P<t>[A-ZĐÀ-Ỹ][^,.:;?!]{1,48}?)\s+(?:là|được\s+định\s+nghĩa\s+là|được\s+hiểu\s+là|chính\s+là|bao\s+gồm)\s+(?P<d>.{15,})$"
)
DEF_EN_RE = re.compile(
    r"^(?P<t>[A-Z][A-Za-z0-9\-\s/()]{1,48}?)\s+(?:is\s+(?:a|an|the)\b|are\b|refers\s+to\b|is\s+defined\s+as\b|consists\s+of\b|means\b)\s*(?P<d>.{15,})$"
)

SPECIAL = [
    (re.compile(r"^(PERSONA|Storyboard|Flow)\s*\d+", re.I), 3),
    (re.compile(r"^Cấp\s*\d+\s*:"), 3),
    (re.compile(r"^Empathy Map", re.I), 4),
]

CONT_SUFFIX_RE = re.compile(
    r"\s*(?:\(\s*(?:cont\.?|continued|tiếp(?:\s+theo)?|\d+\s*/\s*\d+)\s*\)|\[(?:cont\.?|tiếp)\])\s*$",
    re.IGNORECASE,
)
SENT_SPLIT = re.compile(r"(?<=[\.\!\?])\s+(?=[A-ZÀ-ỸĐ“\"0-9])")
TOKEN_RE = re.compile(r"[\wÀ-ỹ/\-]+", re.UNICODE)
VI_CHAR_RE = re.compile(r"[àáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ]", re.IGNORECASE)


def _is_vietnamese(text: str) -> bool:
    sample = (text or "")[:4000]
    if not sample:
        return True
    vi_count = len(VI_CHAR_RE.findall(sample))
    alpha_count = sum(1 for ch in sample if ch.isalpha())
    return alpha_count == 0 or (vi_count / max(alpha_count, 1)) >= 0.015


def _clean_heading_title(raw: str) -> str:
    s = re.sub(r"^#{1,6}\s+", "", (raw or "").strip())
    s = CONT_SUFFIX_RE.sub("", s).strip(" -–—:.")
    return re.sub(r"\s+", " ", s).strip()


# ----------------------------------------------------------------- cấu trúc cây
@dataclass
class Section:
    level: int
    title: str
    kv: list[tuple[str, str]] = field(default_factory=list)
    paras: list[str] = field(default_factory=list)
    parent: "Section | None" = None

    def raw_text(self) -> str:
        parts = [f"{k}: {v}" for k, v in self.kv] + self.paras
        return "\n".join(parts)


# ----------------------------------------------------------------- nhận diện cấp độ đề mục
def _explicit_outline_heading(line: str) -> tuple[int, str] | None:
    """Nhận diện các đề mục có dấu hiệu cấu trúc tường minh (#, CHƯƠNG, I., 1.1., 1.)."""
    s = line.strip()
    if not s:
        return None

    m_md = MD_HEADING_RE.match(s)
    if m_md:
        lvl = min(4, len(m_md.group(1)))
        title = _clean_heading_title(m_md.group(2))
        if title and not is_noise_heading(title):
            return lvl, title
        return None

    m_chap = PART_CHAPTER_RE.match(s)
    if m_chap:
        title = _clean_heading_title(m_chap.group(1))
        if title and not is_noise_heading(title):
            return 1, title

    m_qa = QA_HEADING_RE.match(s)
    if m_qa:
        q_body = m_qa.group(1).strip()
        return 1, short(s, 68) if len(q_body) > 60 else s

    m_rom = ROMAN_HEADING_RE.match(s)
    if m_rom:
        title = _clean_heading_title(m_rom.group("title"))
        if title and len(title.split()) <= 16 and not is_noise_heading(title):
            return 1, f"{m_rom.group('num')}. {title}"

    m_dec_multi = DECIMAL_MULTI_RE.match(s)
    if m_dec_multi:
        dots = m_dec_multi.group("num").count(".")
        title = _clean_heading_title(m_dec_multi.group("title"))
        # Không nhận nhầm câu văn dài hoặc số liệu (ví dụ '3.5 million users...')
        if (
            title
            and title[0].isupper()
            and len(title.split()) <= 16
            and not title.endswith(".")
            and not is_noise_heading(title)
        ):
            return min(4, dots + 1), f"{m_dec_multi.group('num')} {title}"

    m_dec_top = DECIMAL_TOP_RE.match(s)
    if m_dec_top:
        title = _clean_heading_title(m_dec_top.group("title"))
        if title and len(title.split()) <= 14 and ":" not in title and not is_noise_heading(title):
            return 1, f"{m_dec_top.group('num')}. {title}"

    return None


def heading_level(line: str) -> int:
    s = line.strip()
    if not s:
        return 0
    explicit = _explicit_outline_heading(s)
    if explicit is not None:
        return explicit[0]
    if len(s) > 110 or s.endswith((".", ";", ",", ":", "?", "!")):
        return 0
    if is_noise_heading(s):
        return 0
    if CAPTION_RE.match(s) or s[0] in "“\"(-•*◦▪➢►+":
        return 0
    for pat, lv in SPECIAL:
        if pat.match(s):
            return lv
    if KV_RE.match(s):
        return 0
    words = s.split()
    if len(words) < 2 or len(words) > 15 or not s[0].isupper():
        return 0
    if s.isupper() and len(s) >= 5:
        return 1
    return 2


def _prune_empty_leaves(sections: list[Section]) -> list[Section]:
    """Loại bỏ các mục lá rỗng (không có đoạn văn, không có KV và không làm cha của mục nào)."""
    kept = list(sections)
    changed = True
    while changed:
        changed = False
        parent_ids = {id(s.parent) for s in kept if s.parent is not None}
        next_kept = [s for s in kept if s.kv or s.paras or id(s) in parent_ids]
        if len(next_kept) != len(kept):
            kept = next_kept
            changed = True
    return kept


def _strip_leading_discourse(text: str) -> str:
    """Loại bỏ trạng ngữ chuyển tiếp / mệnh đề dẫn nhập đầu câu trước dấu phẩy để lộ chủ ngữ cốt lõi."""
    s = (text or "").strip()
    if not s:
        return ""
    m = _LEADING_DISCOURSE_RE.match(s)
    if m:
        rest = s[m.end() :].strip()
        if len(rest) >= 18:
            return (rest[0].upper() + rest[1:]) if rest[0].isalpha() else rest
    return s


def _quotes_balanced(s: str) -> bool:
    return (s.count('"') % 2 == 0) and (s.count("“") == s.count("”"))


def _balance_quotes(s: str) -> str:
    """Đảm bảo nhãn không còn dấu ngoặc kép lẻ bị cắt dở giữa cụm trích dẫn."""
    out = (s or "").strip()
    if out.count('"') % 2 == 1:
        out = out.replace('"', "")
    if out.count("“") != out.count("”"):
        out = out.replace("“", "").replace("”", "")
    return re.sub(r"\s+", " ", out).strip()


def _cap_first(s: str) -> str:
    t = (s or "").strip(" ,;–—-")
    if not t:
        return ""
    for i, ch in enumerate(t):
        if ch.isalpha():
            return t[:i] + ch.upper() + t[i + 1 :]
        if ch not in "\"'“”(":
            break
    return t


def _extract_kv_or_def(text: str) -> tuple[str, str] | None:
    """Tách cặp (Khái niệm, Giải thích) từ dấu ':', '–' hoặc mẫu câu định nghĩa Việt/Anh."""
    s = text.strip()
    if not s or s.startswith(("“", '"')):
        return None

    # Trường hợp bảng nhiều cột 'Cột 1 | Cột 2 | Cột 3' từ dữ liệu cũ
    if " | " in s:
        cols = [c.strip() for c in s.split(" | ") if c.strip()]
        if len(cols) >= 2 and 1 <= len(cols[0].split()) <= 9 and not is_noise_heading(cols[0]):
            return cols[0], "; ".join(cols[1:])
        return None

    m_kv = KV_RE.match(s)
    if m_kv:
        k = m_kv.group("k").strip()
        v = m_kv.group("v").strip()
        sep_region = s[m_kv.end("k") : m_kv.start("v")]
        is_colon = ":" in sep_region or "：" in sep_region
        if 1 <= len(k.split()) <= 10 and not is_noise_heading(k):
            if is_colon:
                if not re.search(r"\b(?:rằng|như\s+sau|ví\s+dụ|cụ\s+thể)$", k, re.IGNORECASE):
                    return k, v
            else:
                # Không nhận nhầm chú thích xen giữa 2 dấu gạch ngang 'A – giải thích phụ – B' hoặc mệnh đề tự sự có động từ
                dash_seps = len(re.findall(r"\s[–—-]\s", s))
                if dash_seps < 2 and not (len(k.split()) > 4 and _DASH_NARRATIVE_VERB_RE.search(k)):
                    return k, v

    _CLAUSE_CONJ = {
        "when", "where", "while", "because", "if", "unless", "although", "though", "since",
        "khi", "nếu", "vì", "do", "bởi", "nhưng", "mặc",
    }

    candidates = [s]
    s_stripped = _strip_leading_discourse(s)
    if s_stripped != s:
        candidates.append(s_stripped)

    for cand in candidates:
        m_vi = DEF_VI_RE.match(cand)
        if m_vi:
            term = m_vi.group("t").strip()
            t_words = [w.lower() for w in term.split()]
            if (
                1 <= len(t_words) <= 8
                and t_words[0] not in STOP_VI
                and t_words[-1] not in STOP_VI
                and term.lower() not in _ANAPHORIC_SUBJECTS
                and not (_CLAUSE_CONJ & set(t_words))
                and not is_noise_heading(term)
            ):
                return term, s

        m_en = DEF_EN_RE.match(cand)
        if m_en:
            term = m_en.group("t").strip()
            t_words = [w.lower() for w in term.split()]
            if (
                1 <= len(t_words) <= 7
                and t_words[0] not in STOP_EN
                and t_words[-1] not in STOP_EN
                and term.lower() not in _ANAPHORIC_SUBJECTS
                and not (_CLAUSE_CONJ & set(t_words))
                and not is_noise_heading(term)
            ):
                return term, s

    return None


def _ingest_content_lines(
    lines: list[str],
    parent_sec: Section,
    sections_out: list[Section],
) -> None:
    """
    Phân tích danh sách dòng bên trong một khối/mục (hỗ trợ cây Bullet thụt lề đa cấp,
    tiêu đề con đi kèm câu giải thích, cặp Khái niệm: Giải thích và đoạn văn).
    """
    bullet_section_by_indent: dict[int, Section] = {}
    current_target = parent_sec
    idx = 0

    while idx < len(lines):
        raw_line = lines[idx]
        stripped = raw_line.strip()
        if not stripped or CAPTION_RE.match(stripped) or is_metadata_or_noise_line(stripped):
            idx += 1
            continue

        # 1. Dòng Bullet có thể kèm mức thụt lề (0, 1, 2, 3)
        m_bul = BULLET_LINE_RE.match(raw_line)
        if m_bul:
            indent_lvl = min(3, len(m_bul.group("indent")) // 2)
            body = m_bul.group("body").strip()
            if not body or is_metadata_or_noise_line(body):
                idx += 1
                continue

            # Kiểm tra xem dòng tiếp theo có phải sub-bullet sâu hơn không
            next_is_deeper_bullet = False
            if idx + 1 < len(lines):
                m_next = BULLET_LINE_RE.match(lines[idx + 1])
                if m_next and (len(m_next.group("indent")) // 2) > indent_lvl:
                    next_is_deeper_bullet = True

            # Xác định mục cha theo cấp thụt lề bullet
            attach_parent = parent_sec
            for upper in range(indent_lvl - 1, -1, -1):
                if upper in bullet_section_by_indent:
                    attach_parent = bullet_section_by_indent[upper]
                    break

            kv = _extract_kv_or_def(body)
            if next_is_deeper_bullet:
                sub_title = kv[0] if kv else short(body, LABEL_MAX)
                sub_sec = Section(
                    level=min(5, attach_parent.level + 1),
                    title=sub_title,
                    parent=attach_parent,
                )
                if kv:
                    sub_sec.paras.append(kv[1])
                elif len(body) > len(sub_title):
                    sub_sec.paras.append(body)
                sections_out.append(sub_sec)
                bullet_section_by_indent[indent_lvl] = sub_sec
                # Xóa các mức sâu hơn cũ
                for k_lvl in [k for k in bullet_section_by_indent if k > indent_lvl]:
                    del bullet_section_by_indent[k_lvl]
                current_target = sub_sec
            else:
                if kv:
                    attach_parent.kv.append(kv)
                else:
                    # Nếu bullet hiện tại là tên khái niệm ngắn và dòng cùng cấp ngay sau là câu giải thích dài -> ghép thành (Khái niệm, Giải thích)
                    paired = False
                    if (
                        1 <= len(body.split()) <= 7
                        and len(body) <= 56
                        and body[0].isupper()
                        and not body.endswith((".", "!", "?", ";"))
                        and idx + 1 < len(lines)
                    ):
                        nxt_raw = lines[idx + 1]
                        m_nxt_bul = BULLET_LINE_RE.match(nxt_raw)
                        nxt_indent = (len(m_nxt_bul.group("indent")) // 2) if m_nxt_bul else indent_lvl
                        nxt_body = (m_nxt_bul.group("body") if m_nxt_bul else nxt_raw).strip()
                        if (
                            nxt_indent == indent_lvl
                            and len(nxt_body) > len(body) + 12
                            and (nxt_body.endswith((".", ";")) or len(nxt_body.split()) >= 9)
                            and _extract_kv_or_def(nxt_body) is None
                            and not is_metadata_or_noise_line(nxt_body)
                        ):
                            attach_parent.kv.append((body, nxt_body))
                            current_target = attach_parent
                            idx += 2
                            paired = True
                    if paired:
                        continue
                    attach_parent.paras.append(body)
                current_target = attach_parent
            idx += 1
            continue

        # Không còn trong chuỗi bullet -> reset map thụt lề bullet
        bullet_section_by_indent.clear()

        # 2. Dòng tiêu đề con nằm trong khối (ví dụ Slide có 'Generic products' rồi dòng sau là giải thích)
        explicit = _explicit_outline_heading(stripped)
        lv = explicit[0] if explicit else heading_level(stripped)
        clean_t = explicit[1] if explicit else _clean_heading_title(stripped)

        if lv > 0 and clean_t and not is_noise_heading(clean_t):
            # Nếu ngay dòng sau là 1 câu giải thích đơn lẻ (không phải heading/bullet), kiểm tra xem có nên gom làm KV hoặc tạo Sub-section
            sub_sec = Section(
                level=min(5, parent_sec.level + 1),
                title=clean_t,
                parent=parent_sec,
            )
            sections_out.append(sub_sec)
            current_target = sub_sec
            idx += 1
            continue

        # 3. Cặp Khái niệm: Giải thích / Định nghĩa / Câu văn thường
        kv = _extract_kv_or_def(stripped)
        if kv:
            current_target.kv.append(kv)
        elif len(stripped) >= 12:
            current_target.paras.append(stripped)
        idx += 1


def _split_prose_clauses(sentence: str) -> list[str]:
    """
    Tách câu ghép dài trong văn xuôi (>= 95 ký tự) thành các vế luận điểm độc lập
    dựa trên liên từ đẳng lập/chính phụ tiếng Việt & tiếng Anh (100% quy tắc ngữ pháp).
    """
    s = re.sub(r"\s+", " ", (sentence or "").strip())
    if len(s) < 95:
        return [s] if s else []

    # Cấu trúc tương liên 'Chủ ngữ không chỉ (là) A mà còn (là) B'
    s_disc = _strip_leading_discourse(s)
    m_corr = re.match(
        r"^(?P<subj>[^,.;]{2,42}?)\s+không\s+chỉ\s+(?:là\s+)?(?P<p1>[^.;]{10,90}?)\s+mà\s+còn\s+(?:là\s+)?(?P<p2>.{18,})$",
        s_disc,
        flags=re.IGNORECASE,
    )
    if m_corr and _quotes_balanced(m_corr.group("p1")) and _quotes_balanced(m_corr.group("p2")):
        subj = m_corr.group("subj").strip()
        p1 = m_corr.group("p1").strip(" ,;")
        p2 = m_corr.group("p2").strip()
        c1 = f"{subj} là {p1}." if not re.match(r"^(?:được|có|mang|giúp|góp)\b", p1, re.I) else f"{subj} {p1}."
        raw_parts = [_cap_first(c1), _cap_first(p2)]
    else:
        raw_parts = [s]

    split_patterns = [
        re.compile(r";\s+"),
        re.compile(r",\s+đồng\s+thời\s+(?:cũng\s+là\s+|cũng\s+)?", re.IGNORECASE),
        re.compile(r",\s+(?=(?:góp\s+phần|trở\s+thành|phản\s+ánh|qua\s+đó|từ\s+đó|nhờ\s+đó)\b)", re.IGNORECASE),
        re.compile(r"\s+và\s+sau\s+đó\s+(?=(?:được|đã)\b)", re.IGNORECASE),
        re.compile(r"\s+[–—]\s+để\s+(?=\S)", re.IGNORECASE),
        re.compile(
            r"\s+(?=giúp\s+(?:tác\s+phẩm|bài\s+thơ|người\s+đọc|hệ\s+thống|doanh\s+nghiệp|người\s+dùng|quá\s+trình)\b)",
            re.IGNORECASE,
        ),
        re.compile(r"\s+với\s+(?=nhiều\s+\S.{24,})", re.IGNORECASE),
    ]

    out: list[str] = []
    for item in raw_parts:
        cur = [item]
        for pat in split_patterns:
            nxt: list[str] = []
            for seg in cur:
                if len(seg) < 95:
                    nxt.append(seg)
                    continue
                pieces = pat.split(seg, maxsplit=1)
                if (
                    len(pieces) == 2
                    and len(pieces[0].strip()) >= 28
                    and len(pieces[1].strip()) >= 24
                    and len(pieces[0].split()) >= 5
                    and len(pieces[1].split()) >= 4
                    and _quotes_balanced(pieces[0])
                    and _quotes_balanced(pieces[1])
                ):
                    left = pieces[0].strip()
                    if left.count(" – ") == 1 and " — " not in left:
                        a_main, a_note = left.split(" – ", 1)
                        left = f"{a_main.strip()} ({a_note.strip()})"
                    nxt.append(_cap_first(left))
                    nxt.append(_cap_first(pieces[1]))
                else:
                    nxt.append(seg)
            cur = nxt
        out.extend(cur)

    return [c for c in out if len(c) >= 15] or [s]


def _build_prose_section_from_paragraph(
    paragraph: str,
    idf: Idf,
    used_titles: set[str],
    idx: int = 1,
    doc_title: str = "",
) -> Section:
    """Chuyển một đoạn văn xuôi thành 1 Section cấp 1 kèm danh sách các vế luận điểm chi tiết."""
    flat = re.sub(r"\s+", " ", paragraph).strip()
    raw_sents = [s.strip() for s in SENT_SPLIT.split(flat) if len(s.strip()) >= 15] or [flat]
    clauses: list[str] = []
    for s in raw_sents:
        clauses.extend(_split_prose_clauses(s))
    if not clauses:
        clauses = raw_sents

    kv_first = _extract_kv_or_def(raw_sents[0])
    if kv_first and len(clauses) == 1 and (not doc_title or kv_first[0].lower() not in doc_title.lower()):
        title = kv_first[0]
    else:
        title = extract_keyphrase_label(clauses[0], idf, max_words=7, avoid_title=doc_title)

    if title.lower() in used_titles:
        alt_src = raw_sents[0] if len(raw_sents) == 1 else clauses[min(1, len(clauses) - 1)]
        alt_title = extract_keyphrase_label(alt_src, idf, max_words=8, avoid_title=doc_title)
        title = alt_title if alt_title.lower() not in used_titles else f"{title} ({idx})"
    used_titles.add(title.lower())

    sec = Section(level=1, title=title, parent=None)
    for c in clauses:
        sec.paras.append(c)
    return sec


def _build_prose_fallback_sections(text: str, doc_title: str = "") -> list[Section]:
    """
    Thuật toán dự phòng cho văn bản thuần văn xuôi (không có Heading hay Bullet):
    Tách theo đoạn văn, dùng trọng số TF-IDF để rút cụm chủ đề cho mỗi đoạn và tách các vế luận điểm.
    """
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if len(p.strip()) >= 25]
    if len(paras) <= 1 and text.count("\n") >= 2:
        paras = [l.strip() for l in text.splitlines() if len(l.strip()) >= 25]
    if not paras:
        return [Section(level=1, title=short(text, 48) or "Nội dung chính", paras=[text.strip()])] if text.strip() else []

    idf = Idf(paras)
    sections: list[Section] = []
    used_titles: set[str] = set()

    for idx, p in enumerate(paras[:35], start=1):
        sections.append(_build_prose_section_from_paragraph(p, idf, used_titles, idx=idx, doc_title=doc_title))

    return _prune_empty_leaves(sections)


def parse_sections(text: str, doc_title: str = "") -> list[Section]:
    """
    Phân tích toàn bộ văn bản thành cây Section phân cấp dựa hoàn toàn trên thuật toán bố cục.
    """
    if not text or not text.strip():
        return []

    all_non_empty = [l for l in text.splitlines() if l.strip()]
    explicit_count = sum(1 for l in all_non_empty if _explicit_outline_heading(l) is not None)
    raw_blocks = [b for b in re.split(r"\n\s*\n", text) if b.strip()]

    # Nhánh A: Tài liệu có hệ thống Heading tường minh (# .. ####, CHƯƠNG, I., 1., 1.1.)
    if explicit_count >= 2:
        sections: list[Section] = []
        stack: list[Section] = []
        pending_lines: list[str] = []

        def flush_pending() -> None:
            if not pending_lines:
                return
            if stack:
                _ingest_content_lines(pending_lines, stack[-1], sections)
            pending_lines.clear()

        for raw_line in all_non_empty:
            stripped = raw_line.strip()
            if stripped.upper() in END_MARKERS:
                break
            if stripped.upper() in BOILER or is_metadata_or_noise_line(stripped):
                continue

            explicit = _explicit_outline_heading(stripped)
            if explicit is not None:
                flush_pending()
                lv, clean_title = explicit
                if is_noise_heading(clean_title):
                    continue

                # Gộp các slide/mục tiếp nối có cùng tiêu đề (ví dụ 'Application types' & 'Application types (cont.)')
                if stack and stack[-1].level == lv and stack[-1].title.lower() == clean_title.lower():
                    continue

                while stack and stack[-1].level >= lv:
                    stack.pop()
                parent = stack[-1] if stack else None
                sec = Section(level=lv, title=clean_title, parent=parent)
                sections.append(sec)
                stack.append(sec)
            else:
                if not stack:
                    # Nội dung mở đầu trước Heading đầu tiên
                    intro_title = extract_keyphrase_label(stripped, Idf(all_non_empty), max_words=6)
                    if not is_noise_heading(intro_title):
                        intro_sec = Section(level=1, title=intro_title, parent=None)
                        sections.append(intro_sec)
                        stack.append(intro_sec)
                if stack:
                    pending_lines.append(raw_line)

        flush_pending()
        pruned = _prune_empty_leaves(sections)
        if pruned:
            return pruned

    # Nhánh B: Tài liệu chia theo khối Slide / Đoạn (\n\n) nhưng không có dấu '#'
    has_allcaps_h1 = any(
        heading_level(l) == 1 and _explicit_outline_heading(l) is None
        and l.strip().upper() not in BOILER and not l.strip().startswith(INSTITUTION)
        for l in all_non_empty
    )
    if len(raw_blocks) >= 2 and not has_allcaps_h1:
        sections = []
        last_l1: Section | None = None
        pending_standalone_heading: str | None = None
        idf_local = Idf(raw_blocks)
        used_prose_titles: set[str] = set()

        for blk_idx, block in enumerate(raw_blocks, start=1):
            b_lines = [l for l in block.splitlines() if l.strip() and not is_metadata_or_noise_line(l)]
            if not b_lines:
                continue
            first_stripped = b_lines[0].strip()
            if first_stripped.upper() in END_MARKERS:
                break
            if first_stripped.upper() in BOILER or is_noise_heading(first_stripped):
                continue

            if len(b_lines) == 1 and heading_level(first_stripped) > 0:
                pending_standalone_heading = _clean_heading_title(first_stripped)
                continue

            if heading_level(first_stripped) > 0 and len(b_lines) >= 2:
                pending_standalone_heading = None
                clean_t = _clean_heading_title(first_stripped)
                if last_l1 is not None and last_l1.title.lower() == clean_t.lower():
                    block_root = last_l1
                else:
                    block_root = Section(level=1, title=clean_t, parent=None)
                    sections.append(block_root)
                    last_l1 = block_root
                    used_prose_titles.add(clean_t.lower())
                _ingest_content_lines(b_lines[1:], block_root, sections)
            elif pending_standalone_heading:
                clean_t = pending_standalone_heading
                pending_standalone_heading = None
                block_root = Section(level=1, title=clean_t, parent=None)
                sections.append(block_root)
                last_l1 = block_root
                used_prose_titles.add(clean_t.lower())
                _ingest_content_lines(b_lines, block_root, sections)
            elif any(BULLET_LINE_RE.match(l) for l in b_lines):
                first_plain = re.sub(r"^[-*•◦▪➢►+]\s+", "", first_stripped)
                inferred_t = extract_keyphrase_label(first_plain, idf_local, max_words=7)
                block_root = Section(level=1, title=inferred_t, parent=None)
                sections.append(block_root)
                last_l1 = block_root
                used_prose_titles.add(inferred_t.lower())
                _ingest_content_lines(b_lines, block_root, sections)
            else:
                # Khối đoạn văn xuôi thuần túy (ví dụ bài văn/tiểu luận DOCX không có Heading hay Bullet)
                joined_para = " ".join(l.strip() for l in b_lines)
                prose_sec = _build_prose_section_from_paragraph(
                    joined_para, idf_local, used_prose_titles, idx=blk_idx, doc_title=doc_title
                )
                sections.append(prose_sec)
                last_l1 = prose_sec

        pruned = _prune_empty_leaves(sections)
        if pruned:
            return pruned

    # Nhánh C: Báo cáo dài có H1 IN HOA truyền thống
    lines = [l.strip() for l in all_non_empty]
    last_boiler = max((i for i, l in enumerate(lines) if l.upper() in BOILER), default=-1)
    start = 0
    for i in range(last_boiler + 1, len(lines)):
        l = lines[i]
        if heading_level(l) == 1 and l.upper() not in BOILER and not l.startswith(INSTITUTION):
            start = i
            break
    sections = []
    stack = []
    skipping = False
    body = lines[start:]
    repeats = Counter(l for l in body if heading_level(l) == 2)
    for raw_l in body:
        up = raw_l.upper()
        if up in END_MARKERS:
            break
        lv = heading_level(raw_l)
        if lv:
            skipping = up in BOILER or is_noise_heading(raw_l)
            if skipping:
                continue
            clean_t = _clean_heading_title(raw_l)
            if lv == 2 and repeats[raw_l] >= 2 and stack and stack[-1].level >= 3:
                lv = stack[-1].level + 1 if stack[-1].level < 4 else 4
            while stack and stack[-1].level >= lv:
                stack.pop()
            sec = Section(level=lv, title=clean_t, parent=stack[-1] if stack else None)
            sections.append(sec)
            stack.append(sec)
            continue
        if skipping or not stack or is_metadata_or_noise_line(raw_l) or CAPTION_RE.match(raw_l):
            continue
        _ingest_content_lines([raw_l], stack[-1], sections)

    pruned = _prune_empty_leaves(sections)
    return pruned if pruned else _build_prose_fallback_sections(text)


def sections_from_json_sections(items: list[dict]) -> list[Section]:
    out: list[Section] = []
    stack: list[Section] = []
    for it in items:
        heading = _clean_heading_title(it.get("heading") or "")
        if is_noise_heading(heading):
            continue
        cleaned_body = clean_academic_text(it.get("text") or "")
        if not cleaned_body:
            continue
        lv = int(it.get("level", 1))
        if stack and stack[-1].level == lv and stack[-1].title.lower() == heading.lower():
            sec = stack[-1]
        else:
            while stack and stack[-1].level >= lv:
                stack.pop()
            sec = Section(level=lv, title=heading, parent=stack[-1] if stack else None)
            out.append(sec)
            stack.append(sec)
        _ingest_content_lines(cleaned_body.splitlines(), sec, out)
    return _prune_empty_leaves(out)


# ----------------------------------------------------------------- thuật toán NLP thống kê (TF-IDF)
def tokens(s: str) -> list[str]:
    return [t.lower() for t in TOKEN_RE.findall(s)]


def short(label: str, n: int = LABEL_MAX) -> str:
    s = re.sub(r"\s+", " ", (label or "").strip().strip(" -•*"))
    if len(s) >= 2 and (
        (s[0] == '"' and s[-1] == '"' and s.count('"') == 2)
        or (s[0] == "“" and s[-1] == "”" and s.count("“") == 1 and s.count("”") == 1)
        or (s[0] == "'" and s[-1] == "'" and s.count("'") == 2)
    ):
        s = s[1:-1].strip()
    if len(s) > n:
        s = re.sub(r"\s*\([^)]*\)", "", s).strip()
    if len(s) > n:
        words = s[:n].rsplit(" ", 1)[0].split()
        while len(words) > 2 and words[-1].lower().strip(".,;:-–()\"“”") in DANGLE_END_WORDS:
            words.pop()
        s = _balance_quotes(" ".join(words).rstrip(",;:-– ")) + "…"
    else:
        s = _balance_quotes(s)
    return s or "Ý chính"


def cap(text: str, n: int = 320) -> str:
    s = re.sub(r"\s+", " ", (text or "").strip())
    if len(s) <= n:
        return s
    cut = s[:n]
    p = max(cut.rfind(". "), cut.rfind("; "))
    return cut[: p + 1] if p > 110 else (cut.rsplit(" ", 1)[0].rstrip(",;:-– ") + "…")


class Idf:
    def __init__(self, docs: list[str]):
        df: Counter[str] = Counter()
        for d in docs:
            df.update(set(tokens(d)))
        self.n = max(len(docs), 1)
        self.df = df

    def __call__(self, tok: str) -> float:
        return math.log((1 + self.n) / (1 + self.df.get(tok.lower(), 0))) + 1.0


def _token_overlap(a: str, b: str) -> float:
    ta = {t for t in tokens(a) if t not in STOP and len(t) >= 2}
    tb = {t for t in tokens(b) if t not in STOP and len(t) >= 2}
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


def _extend_quote_if_needed(cand: str, full_clause: str) -> str:
    """Nếu cụm từ cắt đúng giữa cặp ngoặc kép ("thần | đồng thơ"), mở rộng tới dấu đóng ngoặc gần nhất."""
    out = cand
    if out.count('"') % 2 == 1:
        pos = full_clause.lower().find(out.lower())
        if pos != -1:
            close_idx = full_clause.find('"', pos + len(out))
            if close_idx != -1 and (close_idx - (pos + len(out))) <= 26:
                out = full_clause[pos : close_idx + 1]
    if out.count("“") > out.count("”"):
        pos = full_clause.lower().find(out.lower())
        if pos != -1:
            close_idx = full_clause.find("”", pos + len(out))
            if close_idx != -1 and (close_idx - (pos + len(out))) <= 26:
                out = full_clause[pos : close_idx + 1]
    return _balance_quotes(out)


def _cut_at_natural_phrase_boundary(clause: str, max_chars: int = 55) -> str | None:
    """
    Với câu tiếng Việt dài (> max_chars), ưu tiên ngắt tại ranh giới ngữ pháp tự nhiên
    (dấu phẩy, liên từ 'nhưng', 'và', 'để', 'ở', 'đối với', 'diễn ra'...) trong khoảng [20..max_chars]
    để không bao giờ cắt đôi từ ghép hai âm tiết ('Việt | Nam', 'khoảng | trời', 'nghệ | thuật').
    """
    if len(clause) <= max_chars:
        words = clause.split()
        while len(words) > 2 and words[-1].lower().strip(".,;:()\"“”") in DANGLE_END_WORDS:
            words.pop()
        res = " ".join(words).strip(" .,:;-–")
        return res if len(res) >= 8 and _quotes_balanced(res) else None

    delimiters = [
        ", ",
        " nhưng ",
        " và ",
        " cùng ",
        " để ",
        " nhằm ",
        " giúp ",
        " khi ",
        " ở ",
        " tại ",
        " đối với ",
        " diễn ra ",
        " trong những ",
        " trong nền ",
    ]
    best_pos = -1
    for d in delimiters:
        p = clause.rfind(d, 0, max_chars + len(d))
        if 20 <= p <= max_chars and p > best_pos:
            cand = clause[:p].strip(" .,:;-–")
            cand_words = cand.split()
            if (
                len(cand_words) >= 4
                and cand_words[-1].lower().strip(".,;:()\"“”") not in DANGLE_END_WORDS
                and _quotes_balanced(cand)
            ):
                best_pos = p
    if best_pos != -1:
        return clause[:best_pos].strip(" .,:;-–")
    return None


def extract_keyphrase_label(sentence: str, idf: Idf, max_words: int = 7, avoid_title: str = "") -> str:
    """
    Thuật toán rút nhãn ngắn gọn từ một câu văn / bullet không có dấu hai chấm:
    1. Lược bỏ trạng ngữ dẫn nhập, đại từ hồi chỉ ('Đây là một trong những...', 'Ông được biết đến như...', 'Chính ... ấy đã').
    2. Ưu tiên ngắt theo ranh giới cụm từ/mệnh đề tự nhiên để không cắt đôi từ ghép tiếng Việt hoặc dấu ngoặc kép.
    """
    s = re.sub(r"^[-*•◦▪➢►+]\s+", "", (sentence or "").strip())
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return "Ý chính"

    s = _strip_leading_discourse(s)
    # Tách bỏ chú thích phụ xen giữa 2 dấu gạch ngang hoặc trong ngoặc đơn khi rút nhãn ngắn
    s_work = re.sub(r"\s+[–—]\s+[^–—]{3,95}\s+[–—]\s+", " ", s)
    s_work = re.sub(r"\s*\([^)]{4,95}\)", "", s_work).strip()

    # Rút gọn các mẫu đại từ hồi chỉ / chủ ngữ chung ở đầu câu văn xuôi để nổi bật thông tin mới
    reductions = [
        r"^(?:Đây|Đó|Đấy)\s+là\s+(?:một\s+trong\s+những\s+|một\s+|những\s+|các\s+)?",
        r"^Chính\s+[^,.;]{2,45}?\s+(?:ấy|này|đó)\s+(?:đã\s+|cũng\s+|vẫn\s+)?(?:góp\s+phần\s+)?",
        r"^(?:Ông|Bà|Anh|Chị)\s+được\s+biết\s+đến\s+(?:như|là)\s+(?:một\s+)?",
        r"^.+?\s+(?:còn\s+|cũng\s+)?được\s+(?=(?:nhạc\s+sĩ|đạo\s+diễn|nhà\s+\w+|tác\s+giả|giáo\s+sư|tiến\s+sĩ)\s+[A-ZÀ-ỸĐ])",
        r"^(?:Tác\s+phẩm\s+tiêu\s+biểu\s+góp\s+phần\s+)",
        r"^(?:Nhà\s+thơ|Tác\s+giả|Bài\s+thơ|Tác\s+phẩm)\s+(?:(?:cũng|vẫn|còn)\s+)?(?:(?:đã|được)\s+|(?=(?:ra\s+đời|mang|giữ)\b))",
        r"^(?:Góp\s+phần|Giúp\s+(?:tác\s+phẩm|bài\s+thơ)|Với)\s+",
    ]
    for pat in reductions:
        m_red = re.match(pat, s_work, flags=re.IGNORECASE)
        if m_red:
            rem = s_work[m_red.end() :].strip()
            if len(rem.split()) >= 4:
                s_work = _cap_first(rem)
                break

    is_vi_text = _is_vietnamese(s_work)
    eff_max_words = max(max_words, 10) if is_vi_text else max_words

    kv = _extract_kv_or_def(s_work)
    if kv and len(kv[0].split()) <= eff_max_words:
        # Nếu chủ ngữ định nghĩa trùng với tiêu đề gốc của cả bài (ví dụ 'Hạt gạo làng ta', 'Trần Đăng Khoa'),
        # ưu tiên rút nhãn từ phần vị ngữ định nghĩa để nhánh mang thông tin cụ thể hơn
        if avoid_title and kv[0].lower() in avoid_title.lower() and ":" not in s_work:
            m_def_p = DEF_VI_RE.match(s_work) or DEF_EN_RE.match(s_work)
            if m_def_p:
                pred_body = re.sub(r"^(?:một\s+trong\s+những\s+|một\s+)", "", m_def_p.group("d").strip(), flags=re.I)
                return extract_keyphrase_label(_cap_first(pred_body), idf, max_words=max_words, avoid_title="")
        return short(kv[0], LABEL_MAX)

    m_lead = re.match(
        r"^(?P<subj>[A-ZÀ-ỸĐ][^,.;:?!]{3,56}?)\s+"
        r"(?:là|bao\s+gồm|gồm\s+có|giúp|cho\s+phép|được\s+dùng|thường\s+được|"
        r"is|are|can\s+be|involves?|includes?|provides?|allows?|focuses\s+on|consists\s+of)\b",
        s_work,
    )
    if m_lead:
        subj = m_lead.group("subj").strip()
        w_list = subj.split()
        if (
            2 <= len(w_list) <= eff_max_words
            and w_list[0].lower() not in STOP
            and subj.lower() not in _ANAPHORIC_SUBJECTS
            and not (avoid_title and subj.lower() in avoid_title.lower())
        ):
            return short(_cap_first(subj), LABEL_MAX)

    clause = re.split(
        r"[.;:!?]|,\s+(?:which|where|when|while|nhưng|vì|để|giúp|trong\s+đó|góp\s+phần|trở\s+thành|phản\s+ánh)",
        s_work,
        maxsplit=1,
    )[0].strip()

    if is_vi_text:
        nat_cut = _cut_at_natural_phrase_boundary(clause, max_chars=57)
        if nat_cut:
            return short(_cap_first(_extend_quote_if_needed(nat_cut, clause)), LABEL_MAX)

    words = clause.split()
    if len(words) <= eff_max_words:
        while len(words) > 2 and words[-1].lower().strip(".,;:()\"“”") in DANGLE_END_WORDS:
            words.pop()
        cand = _extend_quote_if_needed(" ".join(words).strip(" .,:;-–"), clause)
        if cand:
            return short(_cap_first(cand), LABEL_MAX)

    # Cửa sổ trượt tìm cụm từ liên tiếp chứa nhiều thông tin TF-IDF nhất, bảo vệ cụm viết hoa tên riêng
    best_phrase = words[:eff_max_words]
    best_score = -1.0
    win = min(eff_max_words, len(words))
    for start_idx in range(0, min(7, len(words) - win + 1)):
        chunk = list(words[start_idx : start_idx + win])
        # Không bắt đầu hoặc cắt giữa chuỗi từ viết hoa liên tiếp (ví dụ 'Việt | Nam', 'Trần | Đăng Khoa')
        if start_idx > 0 and chunk[0][0].isupper() and words[start_idx - 1][0].isupper():
            continue
        end_pos = start_idx + len(chunk)
        if end_pos < len(words) and chunk[-1][0].isupper() and words[end_pos][0].isupper():
            chunk.append(words[end_pos])
        while len(chunk) > 3 and chunk[-1].lower().strip(".,;:()\"“”") in DANGLE_END_WORDS:
            chunk.pop()
        first_l = chunk[0].lower().strip(".,;:()\"“”")
        last_l = chunk[-1].lower().strip(".,;:()\"“”")
        if first_l in STOP or last_l in DANGLE_END_WORDS:
            continue
        content_scores = [
            idf(w.lower().strip(".,;:()\"“”"))
            for w in chunk
            if w.lower().strip(".,;:()\"“”") not in STOP
        ]
        if not content_scores:
            continue
        pos_bonus = 1.22 if start_idx == 0 else (1.0 / (1.0 + 0.18 * start_idx))
        score = (sum(content_scores) / len(chunk)) * pos_bonus
        if score > best_score:
            best_score = score
            best_phrase = chunk

    while len(best_phrase) > 2 and best_phrase[-1].lower().strip(".,;:()\"“”") in DANGLE_END_WORDS:
        best_phrase = best_phrase[:-1]
    res = _extend_quote_if_needed(" ".join(best_phrase).strip(" .,:;-–"), clause)
    return short(_cap_first(res) if res else s_work, LABEL_MAX)


def score_sentence(sentence: str, idf: Idf, index: int = 0) -> float:
    w_all = tokens(sentence)
    tk = [t for t in w_all if t not in STOP and len(t) >= 2 and not t.isdigit()]
    if not (5 <= len(w_all) <= 55) or not tk:
        return 0.0
    top = sorted((idf(t) for t in tk), reverse=True)[:6]
    pos_weight = 1.12 if index == 0 else 1.0
    return (sum(top) / len(top)) * pos_weight


def best_sentence(paras: list[str], idf: Idf) -> str | None:
    best, best_sc = None, 0.0
    idx = 0
    for p in paras:
        for s in SENT_SPLIT.split(p):
            sc = score_sentence(s, idf, idx)
            idx += 1
            if sc > best_sc:
                best, best_sc = s.strip(), sc
    if best is None and paras:
        return cap(paras[0], 260)
    return best


_CLOZE_WEAK_WORDS = STOP | {
    "hiện", "đại", "sâu", "sắc", "ấn", "tượng", "vô", "cùng", "ác", "liệt",
    "rộng", "lớn", "nhỏ", "bé", "ngắn", "gọn", "quen", "thuộc", "nổi", "tiếng",
    "quan", "trọng", "tiêu", "biểu", "nhiều", "hơn", "nhất", "khác", "nhau",
    "phổ", "biến", "cơ", "bản", "chủ", "yếu", "đặc", "biệt", "rõ", "ràng",
    "bền", "vững", "phong", "phú", "giản", "dị", "gần", "gũi", "mộc", "mạc",
    "trong", "trẻo", "linh", "hoạt", "thế", "hệ", "bạn", "đọc", "con", "người",
    "những", "năm", "tháng", "lòng", "nhiều", "nguyên", "giá", "trị",
    "very", "many", "various", "different", "important", "common", "specific",
    "general", "major", "main", "key", "large", "small", "high", "low", "new", "old",
    "often", "more", "most", "own", "needs", "all", "aspects",
}


_VI_PHRASE_BOUNDARY_RE = re.compile(
    r"(?:^|[,.;:!?()\"“”–—]|\b(?:theo|trong|về|của|cho|với|nhờ|bằng|như|cùng|và|hoặc|nhưng|"
    r"ở|tại|đối\s+với|để|nhằm|giúp|khi|là|được|đã|vừa|làm\s+nên|chứa\s+đựng|giáo\s+dục|"
    r"phản\s+ánh|khẳng\s+định|lựa\s+chọn|duy\s+trì|phát\s+triển|sử\s+dụng|cung\s+cấp|chia\s+tách)\s+)"
    r"(?P<ph>[A-Za-zÀ-ỹđ0-9]+(?:\s+[A-Za-zÀ-ỹđ0-9]+){1,4}?)"
    r"(?=$|[,.;:!?()\"“”–—]|\s+(?:theo|trong|về|của|cho|với|nhờ|bằng|như|cùng|và|hoặc|nhưng|"
    r"ở|tại|đối\s+với|để|nhằm|giúp|khi|là|được|đã|vừa|diễn\s+ra|trở\s+thành|góp\s+phần|mà\s+còn)\b)",
    re.IGNORECASE,
)

_STMT_DANGLE_START_RE = re.compile(
    r"^(?:và|hoặc|cùng|nhưng|mà|đối\s+với|của|cho|về|bằng|tại|ở|với\s+nhiều|and|or|but|with|for|of|to)\b",
    re.IGNORECASE,
)


def extract_cloze_candidates(sentence: str, idf: Idf) -> list[tuple[float, str]]:
    """
    Trích xuất các cụm danh từ / thuật ngữ chuyên môn 2..5 từ nằm trọn giữa hai ranh giới ngữ pháp
    (không bao giờ cắt đôi từ ghép tiếng Việt như 'ngôn ngữ giản | dị' hay 'chương trình Ngữ | văn').
    """
    clean_s = re.sub(r"\s+", " ", (sentence or "").strip())
    if len(clean_s) < 18:
        return []

    found: list[tuple[float, str]] = []
    is_vi = _is_vietnamese(clean_s)

    # 1. Cụm thuật ngữ / danh hiệu nằm trong dấu ngoặc kép (ví dụ "thần đồng thơ")
    for mq in re.finditer(r"[\"“]([^\"”]{4,38})[\"”]", clean_s):
        q_term = mq.group(1).strip()
        q_toks = TOKEN_RE.findall(q_term)
        if 2 <= len(q_toks) <= 5:
            sc = sum(idf(t.lower()) for t in q_toks) / len(q_toks) + 1.5
            found.append((sc, q_term))

    # 2. Cụm Tên riêng / Tác phẩm viết hoa nhiều âm tiết liên tiếp (2..4 từ)
    for mp in re.finditer(r"\b([A-ZÀ-ỸĐ][a-zà-ỹđ]+(?:\s+[A-ZÀ-ỸĐ][a-zà-ỹđ]+){1,3})\b", clean_s):
        p_term = mp.group(1).strip()
        p_toks = p_term.split()
        if 2 <= len(p_toks) <= 4:
            sc = sum(idf(t.lower()) for t in p_toks) / len(p_toks) + 0.8
            found.append((sc, p_term))

    if is_vi:
        # 3a. Tiếng Việt: chỉ trích xuất cụm nằm trọn giữa hai điểm ngắt giới từ/liên từ/dấu câu
        for m in _VI_PHRASE_BOUNDARY_RE.finditer(clean_s):
            phrase = m.group("ph").strip()
            toks = phrase.split()
            if not (2 <= len(toks) <= 5):
                continue
            lows = [t.lower() for t in toks]
            if lows[0] in STOP or lows[-1] in STOP or lows[-1] in DANGLE_END_WORDS:
                continue
            if any(len(t) < 2 or t.isdigit() for t in lows):
                continue
            if lows[0] in {"một", "các", "những", "nhiều", "mọi", "mỗi", "sự", "việc", "cách", "cuộc", "nền"}:
                toks = toks[1:]
                lows = lows[1:]
                phrase = " ".join(toks)
                if len(toks) < 2:
                    continue
            joined_low = " ".join(lows)
            if (
                lows[0] in STOP
                or lows[-1] in STOP
                or lows[-1] in DANGLE_END_WORDS
                or joined_low in _ANAPHORIC_SUBJECTS
                or joined_low.startswith(("bài thơ", "tác phẩm", "nhà thơ", "tác giả", "ông ", "bà ", "đây "))
                or any(t in {"đã", "để", "lại", "được", "vừa", "còn", "vẫn", "cũng"} for t in lows)
            ):
                continue
            strong_count = sum(1 for t in lows if t not in _CLOZE_WEAK_WORDS)
            if strong_count < max(1, (len(toks) + 1) // 2) or all(t in _CLOZE_WEAK_WORDS for t in lows):
                continue
            content_idfs = [idf(t) for t in lows if t not in STOP]
            if not content_idfs:
                continue
            avg_idf = sum(content_idfs) / len(content_idfs)
            len_bonus = 1.35 if len(toks) in (3, 4) else (1.15 if len(toks) == 5 else 0.85)
            found.append((avg_idf * len_bonus, phrase))
    else:
        # 3b. Tiếng Anh: cụm thuật ngữ 2..3 từ liên tiếp
        words = list(re.finditer(r"[\w/\-]+", clean_s))
        for span_len in (2, 3):
            for i in range(len(words) - span_len + 1):
                w_slice = words[i : i + span_len]
                between_text = clean_s[w_slice[0].start() : w_slice[-1].end()]
                if re.search(r"[,.;:!?()\"“”–—]", between_text):
                    continue
                toks = [m.group(0) for m in w_slice]
                lows = [t.lower() for t in toks]
                if lows[0] in STOP or lows[-1] in STOP or lows[-1] in DANGLE_END_WORDS:
                    continue
                if any(len(t) < 3 or t.isdigit() for t in lows):
                    continue
                if all(t in _CLOZE_WEAK_WORDS for t in lows):
                    continue
                avg_idf = sum(idf(t) for t in lows if t not in STOP) / len(lows)
                found.append((avg_idf, between_text.strip()))

    found.sort(key=lambda x: x[0], reverse=True)
    deduped: list[tuple[float, str]] = []
    seen_low: set[str] = set()
    for sc, phrase in found:
        pl = phrase.lower()
        if pl not in seen_low:
            seen_low.add(pl)
            deduped.append((sc, phrase))
    return deduped


def cloze(sentence: str, idf: Idf, avoid_text: str = "") -> tuple[str, str] | None:
    """Che cụm khái niệm/thuật ngữ 2..4 từ có trọng số TF-IDF cao nhất và không trùng tiêu đề mục."""
    cands = extract_cloze_candidates(sentence, idf)
    avoid_low = (avoid_text or "").lower()
    chosen: str | None = None
    for _, phrase in cands:
        if avoid_low and phrase.lower() in avoid_low:
            continue
        chosen = phrase
        break
    if not chosen and cands:
        chosen = cands[0][1]
    if not chosen:
        return None
    pat = re.compile(r"[\"“]?" + re.escape(chosen) + r"[\"”]?", re.IGNORECASE)
    m = pat.search(sentence)
    if not m:
        return None
    return pat.sub("_____", sentence, count=1), chosen


def _clean_predicate_statement(text: str, strip_term: str = "", strip_year: str = "") -> str:
    """
    Chuẩn hóa câu trả lời / phương án nhiễu về dạng mệnh đề vị ngữ đồng nhất:
    loại bỏ việc lặp lại tên khái niệm hoặc mốc năm đã hỏi trên đề bài (tránh lộ đáp án).
    """
    raw = re.sub(r"\s+", " ", (text or "").strip())
    if not raw:
        return ""

    lead_frame = ""
    m_disc = _LEADING_DISCOURSE_RE.match(raw)
    s_core = raw
    if m_disc:
        frame_raw = raw[: m_disc.end()].strip().rstrip(",").strip()
        rest = raw[m_disc.end() :].strip()
        if len(rest) >= 16:
            s_core = rest
            if re.match(r"^(?:Trong\s+nền|Trong\s+lịch\s+sử|In\s+the\s+field)\b", frame_raw, re.I):
                lead_frame = frame_raw[0].lower() + frame_raw[1:]

    # Tách bỏ phần chủ ngữ + hệ từ định nghĩa ('<Term> là ...', '<Term> is ...')
    if strip_term:
        pat_term = re.compile(
            r"^" + re.escape(strip_term.strip()) + r"\s+"
            r"(?:(?:còn|cũng|vẫn|đã)\s+)?"
            r"(?:là\b|được\s+định\s+nghĩa\s+là\b|được\s+hiểu\s+là\b|chính\s+là\b|bao\s+gồm\b|"
            r"is\b|are\b|refers\s+to\b|is\s+defined\s+as\b|consists\s+of\b|means\b)?\s*",
            re.IGNORECASE,
        )
        s_core = pat_term.sub("", s_core).strip()
    else:
        m_def = DEF_VI_RE.match(s_core) or DEF_EN_RE.match(s_core)
        if m_def and len(m_def.group("d").strip()) >= 20:
            s_core = m_def.group("d").strip()

    if strip_year:
        s_core = re.sub(
            r"\s*(?:vào\s+)?năm\s+" + re.escape(strip_year) + r"\s*,?",
            " ",
            s_core,
            flags=re.IGNORECASE,
        )
        s_core = re.sub(r"\b" + re.escape(strip_year) + r"\b\s*,?", "", s_core)

    s_core = re.sub(r"\s+", " ", s_core).strip(" ,;:-–")
    if lead_frame and len(s_core) < 48 and lead_frame.lower() not in s_core.lower():
        s_core = f"{s_core.rstrip('.')} {lead_frame}"

    s_core = _cap_first(s_core)
    if s_core and len(s_core.split()) >= 5 and s_core[-1] not in ".!?":
        s_core += "."
    return s_core


# ----------------------------------------------------------------- dựng cây Mindmap + Flashcards
class Builder:
    def __init__(self, idf: Idf, is_vi: bool = True):
        self.idf = idf
        self.is_vi = is_vi
        self.nodes: list[dict] = []
        self.cards: list[dict] = []
        self._seen_cards: set[str] = set()
        self._seen_sibling_labels: set[tuple[str | None, str]] = set()
        self._child_Map: dict[str, list[str]] = {}

    def node(self, label: str, parent_id: str | None, description: str = "") -> str:
        if len(self.nodes) >= MAX_TOTAL_NODES:
            return parent_id or "n0"
        clean_lbl = short(label, LABEL_MAX)
        sib_key = (parent_id, clean_lbl.lower())
        if parent_id is not None and sib_key in self._seen_sibling_labels:
            for existing in self.nodes:
                if existing["parent_id"] == parent_id and existing["label"].lower() == clean_lbl.lower():
                    if description and not existing.get("description"):
                        existing["description"] = cap(description, 280)
                    return existing["id"]
        self._seen_sibling_labels.add(sib_key)

        nid = f"n{len(self.nodes)}"
        desc_clean = cap(description, 280) if description else ""
        if desc_clean.lower().rstrip(".") == clean_lbl.lower().rstrip("."):
            desc_clean = ""
        self.nodes.append({
            "id": nid,
            "label": clean_lbl,
            "description": desc_clean,
            "parent_id": parent_id,
        })
        if parent_id is not None:
            self._child_Map.setdefault(parent_id, []).append(clean_lbl)
        return nid

    def card(
        self,
        front: str,
        back: str,
        node_id: str,
        kind: str = "definition",
        forbid_terms: list[str] | None = None,
    ) -> None:
        if len(self.cards) >= MAX_TOTAL_CARDS:
            return
        f_clean = re.sub(r"\s+", " ", front.strip())
        if "\n" in back and "•" in back:
            b_clean = "\n".join(re.sub(r"[ \t]+", " ", ln.strip()) for ln in back.splitlines() if ln.strip())
        else:
            b_clean = re.sub(r"\s+", " ", back.strip())
        key = re.sub(r"\W+", " ", f_clean.lower()).strip()
        if not key or key in self._seen_cards or len(b_clean) < 3:
            return
        self._seen_cards.add(key)
        self.cards.append({
            "front": f_clean,
            "back": b_clean,
            "node_id": node_id,
            "kind": kind,
            "_forbid": [t.strip() for t in (forbid_terms or []) if t and len(t.strip()) >= 3],
        })

    def section(self, sec: Section, parent_id: str, has_sub_sections: bool = False) -> str:
        summary = best_sentence(sec.paras, self.idf)
        if not summary and sec.kv:
            summary = "; ".join(f"{k}: {v}" for k, v in sec.kv[:2])
        nid = self.node(short(sec.title), parent_id, summary or "")
        ctx = short(sec.title, 48)
        n_cards = 0
        child_count = 0

        # 1. Dựng nhánh con & thẻ từ danh sách cặp (Khái niệm, Giải thích) / Bảng
        for k, v in sec.kv:
            if child_count < MAX_CHILDREN_PER_SECTION:
                kid = self.node(short(k, 46), nid, v)
                child_count += 1
            else:
                kid = nid

            if n_cards < MAX_CARDS_PER_SECTION:
                clean_v = _clean_predicate_statement(cap(v, 280), strip_term=k) or cap(v, 280)
                if k.endswith("?") or re.match(r"^(?:what|why|how|when|where|which|who|câu\s+\d+)\b", k, re.I):
                    q_front = k if k.endswith("?") else f"{k}?"
                    self.card(q_front, clean_v, kid, kind="definition")
                elif self.is_vi:
                    self.card(
                        f"Theo mục “{ctx}”, “{short(k, 44)}” được mô tả hoặc định nghĩa như thế nào?",
                        clean_v,
                        kid,
                        kind="definition",
                        forbid_terms=[short(k, 44)],
                    )
                else:
                    self.card(
                        f"In “{ctx}”, how is “{short(k, 44)}” defined or described?",
                        clean_v,
                        kid,
                        kind="definition",
                        forbid_terms=[short(k, 44)],
                    )
                n_cards += 1

        # 2. Tách các câu luận điểm / bullet văn bản trong sec.paras thành các nhánh lá
        all_sents: list[str] = []
        for p in sec.paras:
            p_clean = p.strip()
            if not p_clean:
                continue
            if 3 <= len(p_clean) < 60 and len(p_clean.split()) <= 8 and not p_clean.endswith((".", "!", "?")):
                all_sents.append(p_clean)
            else:
                split_items = [s.strip() for s in SENT_SPLIT.split(p_clean) if len(s.strip()) >= 12]
                all_sents.extend(split_items or ([p_clean] if len(p_clean) >= 8 else []))

        total_points = child_count + len(all_sents)
        if all_sents and (total_points >= 2 or not has_sub_sections):
            scored_indices = sorted(
                range(len(all_sents)),
                key=lambda i: score_sentence(all_sents[i], self.idf, i),
                reverse=True,
            )
            keep_set = set(scored_indices[: max(1, MAX_CHILDREN_PER_SECTION - child_count)])
            for i, sent in enumerate(all_sents):
                if i not in keep_set or child_count >= MAX_CHILDREN_PER_SECTION:
                    continue
                kv_inline = _extract_kv_or_def(sent)
                if kv_inline:
                    term, desc = kv_inline
                    same_as_section = (
                        term.lower() == ctx.lower()
                        or (i == 0 and (term.lower() in ctx.lower() or _token_overlap(term, ctx) >= 0.75))
                    )
                    if same_as_section:
                        target_card_node = nid
                        if len(all_sents) <= 2:
                            m_def_body = DEF_VI_RE.match(_strip_leading_discourse(sent)) or DEF_EN_RE.match(
                                _strip_leading_discourse(sent)
                            )
                            if m_def_body:
                                pred_lbl = extract_keyphrase_label(_cap_first(m_def_body.group("d")), self.idf, max_words=7)
                                if pred_lbl.lower() != ctx.lower():
                                    target_card_node = self.node(pred_lbl, nid, desc)
                                    child_count += 1
                    else:
                        root_lbl = self.nodes[0]["label"] if self.nodes else ""
                        if ":" not in sent and root_lbl and term.lower() in root_lbl.lower():
                            leaf_lbl = extract_keyphrase_label(sent, self.idf, max_words=7, avoid_title=root_lbl)
                        else:
                            leaf_lbl = short(term, 46)
                        if leaf_lbl.lower() != ctx.lower() and not (i == 0 and _token_overlap(leaf_lbl, ctx) >= 0.75):
                            target_card_node = self.node(leaf_lbl, nid, desc)
                            child_count += 1
                        else:
                            target_card_node = nid

                    if n_cards < MAX_CARDS_PER_SECTION:
                        clean_def_ans = _clean_predicate_statement(cap(desc, 280), strip_term=term) or cap(desc, 280)
                        q = (
                            f"Theo tài liệu, “{short(term, 44)}” được giới thiệu hoặc định nghĩa như thế nào?"
                            if same_as_section and self.is_vi
                            else f"Theo mục “{ctx}”, “{short(term, 44)}” được định nghĩa như thế nào?"
                            if self.is_vi
                            else f"In “{ctx}”, what is “{short(term, 44)}”?"
                        )
                        self.card(
                            q,
                            clean_def_ans,
                            target_card_node,
                            kind="definition",
                            forbid_terms=[short(term, 44)],
                        )
                        n_cards += 1
                elif len(sent.split()) <= 8 and not sent.endswith((".", "!", "?")):
                    if sent.lower() != ctx.lower():
                        self.node(short(sent, 52), nid, "")
                        child_count += 1
                elif total_points >= 2:
                    lbl = extract_keyphrase_label(sent, self.idf, max_words=7)
                    is_dup_first = i == 0 and len(all_sents) >= 3 and _token_overlap(lbl, ctx) >= 0.72
                    if lbl.lower() != ctx.lower() and not is_dup_first:
                        leaf_id = self.node(lbl, nid, sent)
                        child_count += 1
                    else:
                        leaf_id = nid

                    # Sinh thẻ mốc sự kiện/năm sáng tác nếu câu chứa thực thể + mốc năm rõ ràng (loại bỏ tên & năm khỏi đáp án để không lộ)
                    if self.is_vi and n_cards < MAX_CARDS_PER_SECTION:
                        m_ms = _MILESTONE_FACT_RE.match(_strip_leading_discourse(sent))
                        if m_ms:
                            ms_subj = short(m_ms.group("subj").strip(), 42)
                            ms_year = m_ms.group("year")
                            ms_ans = _clean_predicate_statement(
                                cap(sent, 280), strip_term=m_ms.group("subj").strip(), strip_year=ms_year
                            )
                            if len(ms_ans) >= 15:
                                self.card(
                                    f"Theo tài liệu, sự kiện nào gắn với “{ms_subj}” vào năm {ms_year}?",
                                    ms_ans,
                                    leaf_id,
                                    kind="milestone",
                                    forbid_terms=[ms_year, ms_subj],
                                )
                                n_cards += 1

        # 3. Thẻ điền khuyết thuật toán (TF-IDF Cloze) cho câu trọng tâm nhất của mục
        if sec.paras and n_cards < MAX_CARDS_PER_SECTION:
            top_s = best_sentence(sec.paras, self.idf)
            if top_s:
                cz = cloze(top_s, self.idf, avoid_text=ctx)
                if cz:
                    q_masked, ans = cz
                    prompt = (
                        f"Trong mục “{ctx}”, điền cụm từ/thuật ngữ thích hợp vào chỗ trống: “{cap(q_masked, 240)}”"
                        if self.is_vi
                        else f"In “{ctx}”, fill in the missing key term: “{cap(q_masked, 240)}”"
                    )
                    self.card(prompt, ans, nid, kind="cloze")
                    n_cards += 1

        return nid

    def add_structural_enumeration_cards(self) -> None:
        """
        Sinh thẻ ôn tập cấu trúc phân nhánh: với mỗi nhánh cha có từ 3 đến 7 nhánh con rõ ràng,
        tạo câu hỏi liệt kê các thành phần/giai đoạn thuộc nhánh đó.
        """
        node_by_id = {n["id"]: n for n in self.nodes}
        root_id = self.nodes[0]["id"] if self.nodes else "n0"
        for parent_id, child_labels in self._child_Map.items():
            if parent_id == root_id or len(self.cards) >= MAX_TOTAL_CARDS:
                continue
            if not (3 <= len(child_labels) <= 7):
                continue
            parent_node = node_by_id.get(parent_id)
            if not parent_node:
                continue
            p_label = parent_node["label"]
            bullet_answer = "\n".join(f"• {lbl}" for lbl in child_labels)
            question = (
                f"Theo bố cục tài liệu, mục “{p_label}” bao gồm những thành phần hoặc ý chính nào?"
                if self.is_vi
                else f"According to the document structure, what are the main components or points under “{p_label}”?"
            )
            self.card(question, bullet_answer, parent_id, kind="enumeration", forbid_terms=[p_label])

    def synthesize_parallel_distractors(self, secs: list[Section]) -> None:
        """
        Thuật toán tổng hợp 3 phương án nhiễu (distractors) CÙNG LOẠI, CÙNG CẤU TRÚC NGỮ PHÁP & ĐỘ DÀI TƯƠNG ĐỒNG
        với đáp án đúng cho từng thẻ trắc nghiệm (100% thuật toán xác định, không dùng AI):
        - Thẻ 'cloze' (cụm 2..4 từ) -> 3 cụm danh từ/thuật ngữ 2..4 từ khác trong cùng tài liệu, khớp kiểu viết hoa/thường.
        - Thẻ 'enumeration' (danh sách k dòng bullet '•') -> 3 danh sách cũng gồm đúng k dòng bullet '•' lấy từ các nhánh khác.
        - Thẻ 'definition' / 'milestone' (mệnh đề vị ngữ) -> 3 mệnh đề vị ngữ đã chuẩn hóa (không lộ tên/năm), khớp độ dài & cấu trúc mở đầu.
        """
        if not self.cards:
            return

        root_id = self.nodes[0]["id"] if self.nodes else "n0"
        root_lbl = (self.nodes[0]["label"] if self.nodes else "").lower()

        # 1. Xây dựng kho cụm khái niệm ngắn (2..4 từ) từ toàn bộ câu văn và nhãn nhánh cho thẻ Cloze
        phrase_pool: list[str] = []
        seen_phrases: set[str] = set()

        def _add_phrase(p: str) -> None:
            p_c = re.sub(r"\s+", " ", (p or "").strip(" .,;:-–()\"“”•"))
            toks = p_c.split()
            if not (2 <= len(toks) <= 5) or len(p_c) < 5 or len(p_c) > 42:
                return
            low = p_c.lower()
            if low in seen_phrases or low == root_lbl:
                return
            if toks[0].lower() in STOP or toks[-1].lower() in DANGLE_END_WORDS:
                return
            seen_phrases.add(low)
            phrase_pool.append(p_c)

        for s in secs:
            for k, v in s.kv:
                _add_phrase(k)
                for _, ph in extract_cloze_candidates(v, self.idf)[:6]:
                    _add_phrase(ph)
            for p in s.paras:
                for sent in SENT_SPLIT.split(p):
                    for _, ph in extract_cloze_candidates(sent, self.idf)[:6]:
                        _add_phrase(ph)

        # 2. Xây dựng kho mệnh đề vị ngữ sạch (không bullet, không mở đầu bằng giới từ/liên từ cụt)
        stmt_pool: list[tuple[str, str]] = []  # (statement_text, node_id)
        seen_stmts: set[str] = set()

        def _add_stmt(raw_s: str, nid: str, strip_t: str = "") -> None:
            if not raw_s or "•" in raw_s:
                return
            cleaned = _clean_predicate_statement(cap(raw_s, 260), strip_term=strip_t)
            cleaned_no_year = re.sub(r"\s*(?:vào\s+)?năm\s+(?:18|19|20)\d{2}\s*,?", " ", cleaned, flags=re.I)
            cleaned_no_year = _cap_first(re.sub(r"\s+", " ", cleaned_no_year).strip())
            for variant in (cleaned, cleaned_no_year):
                if len(variant) < 22 or len(variant.split()) < 5:
                    continue
                if _STMT_DANGLE_START_RE.match(variant):
                    continue
                vl = variant.lower()
                if vl not in seen_stmts:
                    seen_stmts.add(vl)
                    stmt_pool.append((variant, nid))

        for c in self.cards:
            if c["kind"] in ("definition", "milestone"):
                _add_stmt(c["back"], c["node_id"] or "")

        for n in self.nodes[1:]:
            if n.get("description"):
                _add_stmt(n["description"], n["id"])

        for s in secs:
            for k, v in s.kv:
                _add_stmt(v, "", strip_t=k)
            for p in s.paras:
                for sent in SENT_SPLIT.split(p):
                    _add_stmt(sent, "")

        # Động từ/cấu trúc mở đầu để so khớp sự tương đồng ngữ pháp
        passive_or_verb_re = re.compile(
            r"^(?:được|ra\s+đời|góp\s+phần|trở\s+thành|phản\s+ánh|mang|giữ|lựa\s+chọn|mở\s+ra|viết\s+theo|"
            r"sử\s+dụng|chia|cung\s+cấp|điều\s+phối|che\s+giấu|lưu|hỗ\s+trợ|xây\s+dựng|"
            r"uses?|using|applies|run|runs|executes?|designed|divides?|provides?|allows?|controls?)\b",
            re.IGNORECASE,
        )

        # 3. Tổng hợp đúng 3 distractors đồng dạng cho từng thẻ
        for idx, card in enumerate(self.cards):
            kind = card.get("kind", "definition")
            correct = card["back"]
            front_low = card["front"].lower()
            forbid_lows = [f.lower() for f in card.get("_forbid", []) if f]
            distractors: list[str] = []

            if kind == "cloze":
                ans_words = correct.split()
                ans_wc = len(ans_words)
                ans_starts_lower = correct[:1].islower()
                ans_multi_cap = sum(1 for w in ans_words if w[:1].isupper()) >= 2

                scored_ph: list[tuple[float, str]] = []
                for ph in phrase_pool:
                    ph_multi_cap = sum(1 for w in ph.split() if w[:1].isupper()) >= 2
                    if ans_starts_lower and not ph_multi_cap:
                        cand = ph[0].lower() + ph[1:]
                    elif not ans_starts_lower:
                        cand = _cap_first(ph)
                    else:
                        cand = ph

                    cl = cand.lower()
                    if cl == correct.lower() or cl in correct.lower() or correct.lower() in cl:
                        continue
                    if cl in front_low or _token_overlap(cand, correct) >= 0.5:
                        continue

                    wc_diff = abs(len(cand.split()) - ans_wc)
                    len_ratio = min(len(cand), len(correct)) / max(len(cand), len(correct), 1)
                    cap_bonus = 18.0 if (ph_multi_cap == ans_multi_cap) else 0.0
                    sc = (60.0 - 16.0 * wc_diff) + 30.0 * len_ratio + cap_bonus
                    scored_ph.append((sc, cand))

                scored_ph.sort(key=lambda x: x[0], reverse=True)
                for _, cand in scored_ph:
                    if all(_token_overlap(cand, prev) < 0.5 for prev in distractors):
                        distractors.append(cand)
                    if len(distractors) == 3:
                        break

                # Dự phòng cho tài liệu cực ngắn (< 4 cụm từ): cắt cụm cùng độ dài từ các nhánh khác
                if len(distractors) < 3:
                    extra_tokens = [
                        t for n in self.nodes[1:] for t in TOKEN_RE.findall(n["label"] + " " + n.get("description", ""))
                        if len(t) >= 2 and t.lower() not in STOP
                    ]
                    step = max(2, ans_wc)
                    for st in range(0, max(0, len(extra_tokens) - step + 1), step):
                        frag = " ".join(extra_tokens[st : st + step])
                        frag = (frag[0].lower() + frag[1:]) if ans_starts_lower else _cap_first(frag)
                        if (
                            frag.lower() != correct.lower()
                            and frag.lower() not in front_low
                            and all(frag.lower() != d.lower() for d in distractors)
                        ):
                            distractors.append(frag)
                        if len(distractors) == 3:
                            break

            elif kind == "enumeration":
                corr_lines = [re.sub(r"^•\s*", "", ln).strip() for ln in correct.splitlines() if ln.strip()]
                k = max(3, len(corr_lines))
                corr_set = {ln.lower() for ln in corr_lines}

                other_branch_lists: list[list[str]] = []
                all_other_items: list[str] = []
                seen_other: set[str] = set()

                for pid, ch_labels in self._child_Map.items():
                    if pid in (root_id, card["node_id"]):
                        continue
                    filtered = [lbl for lbl in ch_labels if lbl.lower() not in corr_set]
                    if len(filtered) >= 2:
                        other_branch_lists.append(filtered)
                    for lbl in filtered:
                        if lbl.lower() not in seen_other:
                            seen_other.add(lbl.lower())
                            all_other_items.append(lbl)

                if len(all_other_items) < k:
                    for n in self.nodes[1:]:
                        lbl = n["label"]
                        if (
                            n["id"] != card["node_id"]
                            and lbl.lower() not in corr_set
                            and lbl.lower() not in seen_other
                            and all(f not in lbl.lower() for f in forbid_lows)
                        ):
                            seen_other.add(lbl.lower())
                            all_other_items.append(lbl)

                target_len = min(k, len(all_other_items)) if len(all_other_items) >= 3 else len(all_other_items)
                if target_len >= 2:
                    # Ưu tiên cụm nhánh anh em có sẵn, bù thêm cho đủ đúng k dòng bullet như đáp án đúng
                    for ob_idx, br_items in enumerate(other_branch_lists):
                        chosen_items = list(br_items[:target_len])
                        fill_cursor = (ob_idx * 3) % max(1, len(all_other_items))
                        for off in range(len(all_other_items)):
                            if len(chosen_items) >= target_len:
                                break
                            cand_item = all_other_items[(fill_cursor + off) % len(all_other_items)]
                            if all(cand_item.lower() != x.lower() for x in chosen_items):
                                chosen_items.append(cand_item)
                        if len(chosen_items) >= 2:
                            formatted = "\n".join(f"• {it}" for it in chosen_items)
                            if all(formatted.lower() != d.lower() for d in distractors):
                                distractors.append(formatted)
                        if len(distractors) == 3:
                            break

                    # Nếu số nhánh anh em < 3, tạo tổ hợp dịch vòng từ kho mục lá của các phần khác
                    shift_seed = idx + 1
                    for s_round in range(6):
                        if len(distractors) == 3:
                            break
                        start = ((shift_seed + s_round) * max(1, len(all_other_items) // 3)) % len(all_other_items)
                        picked: list[str] = []
                        for off in range(len(all_other_items)):
                            cand_item = all_other_items[(start + off) % len(all_other_items)]
                            if all(cand_item.lower() != x.lower() for x in picked):
                                picked.append(cand_item)
                            if len(picked) == target_len:
                                break
                        if len(picked) >= 2:
                            formatted = "\n".join(f"• {it}" for it in picked)
                            if formatted.lower() != correct.lower() and all(
                                _token_overlap(formatted, d) < 0.78 for d in distractors
                            ):
                                distractors.append(formatted)

            else:
                # Thẻ 'definition' hoặc 'milestone': chọn 3 mệnh đề vị ngữ tương đồng về độ dài & cấu trúc ngữ pháp
                corr_len = len(correct)
                corr_wc = len(correct.split())
                corr_is_verb = bool(passive_or_verb_re.match(correct))

                scored_stmts: list[tuple[float, str]] = []
                for cand_text, cand_nid in stmt_pool:
                    cand = cand_text
                    if kind == "milestone":
                        cand = re.sub(r"\s*(?:vào\s+)?năm\s+(?:18|19|20)\d{2}\s*,?", " ", cand, flags=re.I)
                        cand = _cap_first(re.sub(r"\s+", " ", cand).strip())
                    cl = cand.lower()
                    if len(cand) < 16 or cl == correct.lower() or cl in correct.lower() or correct.lower() in cl:
                        continue
                    if _token_overlap(cand, correct) >= 0.58:
                        continue
                    if any(fb in cl for fb in forbid_lows):
                        continue
                    # Không để năm 4 chữ số xuất hiện trong phương án nhiễu của câu hỏi hỏi theo năm
                    if kind == "milestone" and re.search(r"\b(?:18|19|20)\d{2}\b", cand):
                        continue

                    len_ratio = min(len(cand), corr_len) / max(len(cand), corr_len, 1)
                    wc_ratio = min(len(cand.split()), corr_wc) / max(len(cand.split()), corr_wc, 1)
                    gram_bonus = 18.0 if (bool(passive_or_verb_re.match(cand)) == corr_is_verb) else 0.0
                    branch_bonus = 12.0 if (cand_nid and cand_nid != card["node_id"]) else 4.0
                    sc = 55.0 * len_ratio + 25.0 * wc_ratio + gram_bonus + branch_bonus
                    scored_stmts.append((sc, cand))

                scored_stmts.sort(key=lambda x: x[0], reverse=True)
                for _, cand in scored_stmts:
                    if all(_token_overlap(cand, prev) < 0.62 for prev in distractors):
                        distractors.append(cand)
                    if len(distractors) == 3:
                        break

                # Dự phòng cho tài liệu rất ngắn (chỉ có 2 câu): tạo mệnh đề đối chứng từ cụm khái niệm trong bài
                if len(distractors) < 3 and phrase_pool:
                    templates = (
                        [
                            "Tập trung chủ yếu vào {0} kết hợp với {1} trong cùng hệ thống.",
                            "Chỉ áp dụng giới hạn cho {0} mà không liên quan đến {1}.",
                            "Cơ chế phụ trợ dùng để thay thế hoàn toàn {0} bằng {1}.",
                        ]
                        if self.is_vi
                        else [
                            "Primarily focuses on {0} rather than {1} within the system.",
                            "Applies exclusively to {0} without addressing {1}.",
                            "Replaces {0} entirely with {1} during execution.",
                        ]
                    )
                    usable_ph = [p for p in phrase_pool if all(fb not in p.lower() for fb in forbid_lows)] or phrase_pool
                    for t_idx, tpl in enumerate(templates):
                        if len(distractors) == 3 or len(usable_ph) < 2:
                            break
                        p_a = usable_ph[(idx + t_idx) % len(usable_ph)].lower()
                        p_b = usable_ph[(idx + t_idx + 1) % len(usable_ph)].lower()
                        synth = tpl.format(p_a, p_b)
                        if all(synth.lower() != d.lower() for d in distractors):
                            distractors.append(synth)

            card["distractors"] = distractors[:3]
            card.pop("_forbid", None)


def guess_title(text: str, fallback: str) -> str:
    cands = [_clean_heading_title(l) for l in text.split("\n") if l.strip()][:30]
    cands = [
        l for l in cands
        if l.isupper() and len(l) > 18 and not l.startswith(INSTITUTION) and not re.search(r"\d{4,}", l)
    ]
    return max(cands, key=len) if cands else fallback


def generate(doc: dict | str, title: str | None = None) -> dict:
    """
    Hàm chính: chuyển đổi tài liệu thành Mindmap + Flashcards bằng 100% thuật toán bố cục & TF-IDF.
    """
    if isinstance(doc, str):
        doc = {"extracted_text": doc}
    raw_text = doc.get("extracted_text", "") or ""
    fallback = (doc.get("original_filename") or "Tài liệu").rsplit(".", 1)[0]
    clean_title = extract_clean_title_hint(raw_text, title or doc.get("title") or fallback)
    text = clean_academic_text(raw_text, fallback)

    if doc.get("sections"):
        secs = sections_from_json_sections(doc["sections"])
    else:
        secs = parse_sections(text, doc_title=clean_title)

    if not secs and text:
        secs = _build_prose_fallback_sections(text, doc_title=clean_title)

    final_title = clean_title or guess_title(text, fallback)
    is_vi = _is_vietnamese(text or raw_text)

    corpus = [
        p for s in secs for p in ([s.title, *s.paras, *(f"{k} {v}" for k, v in s.kv)])
    ] or [text]
    builder = Builder(Idf(corpus), is_vi=is_vi)
    root = builder.node(short(final_title, 72), None)

    parent_section_ids = {id(s.parent) for s in secs if s.parent is not None}
    ids: dict[int, str] = {}
    for s in secs:
        parent_node_id = ids.get(id(s.parent), root) if s.parent else root
        ids[id(s)] = builder.section(s, parent_node_id, has_sub_sections=(id(s) in parent_section_ids))

    builder.add_structural_enumeration_cards()
    builder.synthesize_parallel_distractors(secs)

    return {
        "title": final_title,
        "mindmap": {"nodes": builder.nodes},
        "flashcards": builder.cards,
        "stats": {
            "sections": len(secs),
            "nodes": len(builder.nodes),
            "flashcards": len(builder.cards),
        },
    }


def generate_for_section(sec: Section, idf: Idf) -> dict:
    """Dùng cho script tạo dữ liệu huấn luyện theo từng chunk."""
    b = Builder(idf, is_vi=_is_vietnamese(sec.raw_text()))
    root = b.node(short(sec.title, 70), None)
    for k, v in sec.kv:
        kid = b.node(short(k, 40), root, v)
        b.card(f"Trong “{short(sec.title, 48)}”, “{short(k, 40)}” được mô tả như thế nào?", cap(v), kid)
    b.synthesize_parallel_distractors([sec])
    return {"mindmap": {"nodes": b.nodes}, "flashcards": b.cards}


# ----------------------------------------------------------------- xuất cho React Flow
def to_reactflow(mindmap: dict, dx: int = 280, dy: int = 64) -> dict:
    nodes = mindmap["nodes"]
    kids: dict[str | None, list[dict]] = {}
    for n in nodes:
        kids.setdefault(n["parent_id"], []).append(n)
    pos, row = {}, [0]

    def walk(n, depth):
        ch = kids.get(n["id"], [])
        if not ch:
            y = row[0] * dy
            row[0] += 1
        else:
            ys = [walk(c, depth + 1) for c in ch]
            y = sum(ys) / len(ys)
        pos[n["id"]] = {"x": depth * dx, "y": y}
        return y

    for r in kids.get(None, []):
        walk(r, 0)
    return {
        "nodes": [{"id": n["id"], "data": {"label": n["label"]}, "position": pos[n["id"]]} for n in nodes],
        "edges": [
            {"id": f"e-{n['parent_id']}-{n['id']}", "source": n["parent_id"], "target": n["id"]}
            for n in nodes if n["parent_id"]
        ],
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("-o", "--output", default="output.json")
    ap.add_argument("--reactflow", help="ghi thêm file nodes/edges cho React Flow")
    a = ap.parse_args()
    out = generate(json.load(open(a.input, encoding="utf-8")))
    json.dump(out, open(a.output, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    if a.reactflow:
        json.dump(to_reactflow(out["mindmap"]), open(a.reactflow, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(out["stats"])
