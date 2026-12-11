"""
Làm sạch văn bản học liệu (PDF, DOCX, PPTX) trước khi đưa vào Engine hoặc AI Pipeline:
- Loại bỏ header/footer lặp lại ở góc slide/trang (mã môn, tên môn, số trang, ngày tháng).
- Loại bỏ trang bìa hành chính (trường, khoa, mã môn, giảng viên, email, phòng làm việc).
- Loại bỏ slide giới thiệu chương / mục lục / outline / thảo luận / cảm ơn không chứa kiến thức.
- Dọn thẻ XML/HTML rò rỉ và gộp các dòng bị ngắt vụn trong PDF/PPTX.
"""
from __future__ import annotations

import re
from collections import Counter

# ── Các từ khóa tiêu đề mục học thuật hợp lệ (KHÔNG BAO GIỜ bị coi là running footer) ──
_PROTECTED_ACADEMIC_HEADINGS = frozenset({
    "definition", "definitions", "theorem", "lemma", "corollary", "proposition",
    "remark", "remarks", "example", "examples", "proof", "notation", "observation",
    "key points", "summary", "conclusion", "properties", "overview", "architecture",
    "advantages", "disadvantages", "benefits", "problems", "challenges",
    "định nghĩa", "định lý", "bổ đề", "hệ quả", "nhận xét", "chú ý", "lưu ý",
    "ví dụ", "chứng minh", "tóm tắt", "kết luận", "ưu điểm", "nhược điểm", "hạn chế",
    "khái niệm", "đặc điểm", "ứng dụng", "phân loại", "quy trình", "nguyên lý",
})

# ── Nhãn slide mục lục / giới thiệu chương / kết thúc / hành chính ─────────────────────
_OUTLINE_HEADING_RE = re.compile(
    r"^(?:\d+[\.\)]\s*)?(?:"
    r"topics?\s+covered|outline|lecture\s+outline|chapter\s+outline|course\s+outline|"
    r"agenda|table\s+of\s+contents?|contents?|"
    r"giới\s+thiệu\s+chương(?:\s+\d+)?|nội\s+dung\s+(?:chương|bài\s+học|bài\s+giảng|chính|trình\s+bày)|"
    r"mục\s+lục|cấu\s+trúc\s+(?:chương|bài\s+học|bài\s+giảng)|tóm\s+tắt\s+nội\s+dung\s+chương|"
    r"danh\s+mục\s+(?:hình\s+ảnh|bảng(?:\s+biểu)?|từ\s+viết\s+tắt|ký\s+hiệu)"
    r")\s*[:\-\.]?$",
    re.IGNORECASE,
)

_SKIP_BLOCK_HEADING_RE = re.compile(
    r"^(?:"
    r"discussions?(?:\s*\([^)]*\))?|group\s+discussion|class\s+discussion|"
    r"thảo\s+luận(?:\s+nhóm)?(?:\s*\([^)]*\))?|câu\s+hỏi\s+thảo\s+luận|"
    r"q\s*&\s*a|questions?\s*(?:and\s+answers?)?\??|any\s+questions\??|hỏi\s*&\s*đáp|"
    r"thank\s+you(?:\s+very\s+much|\s+all|\s+so\s+much|\s+for\s+(?:your\s+attention|listening|watching))*!*|thanks\s+for\s+(?:watching|listening)!*|"
    r"cảm\s+ơn(?:\s+(?:quý\s+)?thầy\s+cô|\s+các\s+bạn|\s+mọi\s+người|\s+và|\s+đã\s+(?:chú\s+ý\s+)?(?:lắng\s+nghe|theo\s+dõi))*!*|lời\s+cảm\s+ơn|lời\s+cam\s+đoan|"
    r"nhận\s+xét\s+của\s+giảng\s+viên|"
    r"references?|bibliography|further\s+reading|recommended\s+reading(?:\s+and\s+web\s+resources)?|"
    r"tài\s+liệu\s+tham\s+khảo|nguồn\s+tham\s+khảo|"
    r"course\s+schedule|lịch\s+học|kế\s+hoạch\s+giảng\s+dạy|"
    r"end\s+of\s+(?:lecture|chapter|lesson|part)\b.*"
    r")\s*[:\-\.!]?$",
    re.IGNORECASE,
)

# ── Ngày tháng đứng riêng trên một dòng (Tiếng Anh & Tiếng Việt) ───────────────────────
_MONTHS_EN = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_STANDALONE_DATE_RE = re.compile(
    r"^(?:"
    rf"(?:mon(?:day)?|tue(?:sday)?|wed(?:nesday)?|thu(?:rsday)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)\s*,\s*)?(?:"
    rf"{_MONTHS_EN}\s+\d{{1,2}}(?:st|nd|rd|th)?\s*,?\s*\d{{2,4}}|"
    rf"\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTHS_EN}\s*,?\s*\d{{2,4}}|"
    rf"{_MONTHS_EN}\s+\d{{4}}|"
    r"\d{1,2}[/\-\.]\d{1,2}[/\-\.]\d{2,4}|"
    r"\d{4}[/\-\.]\d{1,2}[/\-\.]\d{1,2}|"
    r"(?:[\wÀ-ỹ\.\s]{2,25},\s*)?ngày\s+\d{1,2}\s+tháng\s+\d{1,2}\s+năm\s+\d{4}|"
    r"(?:[\wÀ-ỹ\.\s]{2,25},\s*)?tháng\s+\d{1,2}\s*(?:[/\-]|năm\s+)\d{4}|"
    r"(?:năm\s+học|academic\s+year|school\s+year)\s*[:\-]?\s*\d{4}\s*[/\-–]\s*\d{2,4}|"
    r"(?:học\s+kỳ|semester|term|fall|spring|summer|winter)\s*[123iIvV]*\s*[,:\-\(]?\s*\d{4}(?:\s*[/\-–]\s*\d{2,4})?\)?|"
    r"20\d{2}\s*[/\-–]\s*(?:20)?\d{2}"
    r")$",
    re.IGNORECASE,
)

# ── Số trang / số slide đứng riêng ─────────────────────────────────────────────────────
_STANDALONE_PAGE_RE = re.compile(
    r"^(?:"
    r"\d{1,4}|"
    r"\d{1,4}\s*/\s*\d{1,4}|"
    r"[-–—]\s*\d{1,4}\s*[-–—]|"
    r"(?:page|trang|slide|tr\.?)\s*\d{1,4}(?:\s*(?:/|of|trên)\s*\d{1,4})?"
    r")$",
    re.IGNORECASE,
)

# ── Mã môn học, dòng chương/bài trần, thông tin trường/khoa/giảng viên ────────────────
_STANDALONE_COURSE_CODE_RE = re.compile(
    r"^(?:\[?[A-Z]{0,4}\d{5,7}[A-Z]?\]?|[A-Z]{2,4}\s?\d{3,4}(?:\s*[/&]\s*[A-Z]{2,4}\s?\d{3,4})*)$"
)

_COURSE_CODE_PREFIX_FOOTER_RE = re.compile(
    r"^(?:[A-Z]{0,4}\d{5,7}|[A-Z]{2,4}\d{3,4}(?:/[A-Z]{2,4}\d{3,4})?)\s*[-–:]\s*.{3,95}$"
)

_TRAILING_SLIDE_COUNTER_FOOTER_RE = re.compile(
    r"^.{6,110}\s+\d{1,3}\s*/\s*\d{1,3}$"
)

_BARE_CHAPTER_MARKER_RE = re.compile(
    r"^(?:chapter|chương|lesson|bài(?:\s+học|\s+giảng)?|lecture|buổi|tuần|week|part|phần|module|unit)\s*"
    r"(?:\d{1,3}|[IVXLCDM]{1,6})\s*[:\-\.]?$",
    re.IGNORECASE,
)

_CHAPTER_WITH_TITLE_RE = re.compile(
    r"^(?:chapter|chương|lesson|bài(?:\s+học|\s+giảng)?|lecture|module|unit)\s*"
    r"(?:\d{1,3}|[IVXLCDM]{1,6})\s*[:\-–\.]\s*(?P<title>.{4,120})$",
    re.IGNORECASE,
)

_COURSE_WITH_TITLE_RE = re.compile(
    r"^(?:[A-Z]{0,4}\d{5,7}|[A-Z]{2,4}\s?\d{3,4}(?:/[A-Z]{2,4}\s?\d{3,4})?)\s*[:\-–]\s*(?P<title>.{4,120})$"
)

_INSTITUTION_OR_AUTHOR_RE = re.compile(
    r"^(?:"
    r"(?:trường\s+)?đại\s+học\s+[\wÀ-ỹ\s]{3,60}|"
    r"[\w\s]{3,50}\s+university|"
    r"university\s+of\s+[\w\s]{3,50}|"
    r"học\s+viện\s+[\wÀ-ỹ\s]{3,60}|"
    r"bộ\s+giáo\s+dục\s+và\s+đào\s+tạo|tổng\s+liên\s+đoàn\s+lao\s+động\s+việt\s+nam|"
    r"khoa\s+[\wÀ-ỹ\s&]{3,60}|faculty\s+of\s+[\w\s&]{3,60}|department\s+of\s+[\w\s&]{3,60}|"
    r"bộ\s+môn\s+[\wÀ-ỹ\s&]{3,60}|"
    r"(?:giảng\s+viên|gvhd|gv|người\s+biên\s+soạn|báo\s+cáo\s+viên|sinh\s+viên(?:\s+thực\s+hiện)?|"
    r"svth|nhóm\s+thực\s+hiện|mssv|lớp|lecturer|instructor|professor|author|prepared\s+by)\s*[:\-].{2,90}|"
    r"(?:office|phòng(?:\s+làm\s+việc)?)\s*[:\-]?\s*[A-Z0-9\.\-]{2,20}|"
    r"[\w\.\-+]+@[\w\.\-]+\.[a-zA-Z]{2,}|"
    r"(?:copyright\s*)?©\s*\d{4}.*|all\s+rights\s+reserved\.?"
    r")$",
    re.IGNORECASE,
)

_INLINE_STUDY_MARKER_RE = re.compile(
    r"\s*(?:\(\s*(?:self[\-\s]*study|tự\s+học|cont\.?|tiếp(?:\s+theo)?|\d{1,2}\s*/\s*\d{1,2}|\d{1,3}\s*[’']|\d{1,3}\s*mins?)\s*\)|"
    r"\[\s*(?:self[\-\s]*study|tự\s+học|slide\s*\d+)\s*\])\s*",
    re.IGNORECASE,
)

_XML_CELL_BREAK_RE = re.compile(r"</(?:a:tc|a:tr|a:p|p:sp)>", re.IGNORECASE)
_XML_TAG_LEAK_RE = re.compile(r"</?(?:a|p|r|a16|pic|cNvPr)[a-zA-Z0-9]*:[^>]*>")
_ANY_XML_TAG_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9]*:[a-zA-Z0-9]+(?:\s[^>]*)?/?>")
_SPACED_CAPS_RE = re.compile(r"^(?:[A-ZÀ-ỸĐ]\s+){4,}[A-ZÀ-ỸĐ]$")


def _collapse_spaced_caps(line: str) -> str:
    """Chuyển 'R O W S P A C E S' -> 'ROW SPACES' nếu toàn dòng bị giãn ký tự."""
    stripped = line.strip()
    if not _SPACED_CAPS_RE.match(stripped):
        return line
    # Hai khoảng trắng liên tiếp là ranh giới từ; nếu chỉ có 1 khoảng trắng đều nhau thì ghép lại
    if "  " in line:
        words = ["".join(part.split()) for part in re.split(r"\s{2,}", line.strip())]
        return " ".join(w for w in words if w)
    return line


def _strip_xml_leaks(text: str) -> str:
    """Loại bỏ thẻ DrawingML/XML rò rỉ (ví dụ <a:tblPr...><a:t>...) nhưng không tạo dòng trống ngắt khối giả."""
    if "<a:" not in text and "<p:" not in text and "</a:" not in text:
        return text
    cleaned = _XML_CELL_BREAK_RE.sub("\n", text)
    cleaned = _XML_TAG_LEAK_RE.sub("", cleaned)
    cleaned = _ANY_XML_TAG_RE.sub("", cleaned)
    cleaned = re.sub(r"[ \t]*\n(?:[ \t]*\n)+", "\n", cleaned)
    return cleaned


def _strip_structural_prefix(line: str) -> str:
    """Bóc tiền tố cấu trúc Markdown ('# ', '## ', '  - ') khi kiểm tra dòng nhiễu/tiêu đề."""
    s = (line or "").strip()
    s = re.sub(r"^#{1,6}\s+", "", s)
    s = re.sub(r"^[-*•◦▪➢►+]\s+", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _normalize_footer_template(line: str) -> str:
    """Chuẩn hóa số thành '#' để gom các footer kiểu 'Course Name 2 / 47', 'Course Name 3 / 47'."""
    s = _strip_structural_prefix(line).lower()
    s = re.sub(r"\b\d+\b", "#", s)
    return s


def _detect_repeated_headers_footers(lines: list[str]) -> set[str]:
    """
    Phát hiện các dòng tiêu đề góc / chân trang lặp lại xuyên suốt nhiều slide hoặc trang PDF.
    """
    if len(lines) < 20:
        return set()

    counts: Counter[str] = Counter()
    sample_by_tpl: dict[str, str] = {}
    for line in lines:
        s = line.strip()
        if not (4 <= len(s) <= 120):
            continue
        tpl = _normalize_footer_template(s)
        if tpl in _PROTECTED_ACADEMIC_HEADINGS:
            continue
        counts[tpl] += 1
        sample_by_tpl.setdefault(tpl, s)

    repeated_templates: set[str] = set()
    for tpl, count in counts.items():
        if count < 3:
            continue
        sample = sample_by_tpl[tpl]
        has_footer_cue = bool(
            _COURSE_CODE_PREFIX_FOOTER_RE.match(sample)
            or _TRAILING_SLIDE_COUNTER_FOOTER_RE.match(sample)
            or _STANDALONE_DATE_RE.match(sample)
            or _INSTITUTION_OR_AUTHOR_RE.match(sample)
            or re.search(r"#\s*/\s*#|\b(?:page|trang|slide)\s*#", tpl)
        )
        # Nếu có dấu hiệu footer (mã môn, trang x/y, ngày tháng, tên trường) thì lặp >= 3 lần là lọc;
        # nếu là cụm nhiều từ lặp nguyên văn >= 5 lần và không kết thúc bằng dấu chấm câu hoàn chỉnh thì cũng là running header/footer.
        word_count = len(sample.split())
        if has_footer_cue:
            repeated_templates.add(tpl)
        elif count >= 5 and 2 <= word_count <= 14 and not sample.endswith((".", "?", "!", ";", ":")):
            # Không xóa các tiêu đề có dạng mệnh đề học thuật hoặc câu lệnh code
            if not any(tok in sample for tok in ("{", "}", "(", ")", "=", ";")):
                repeated_templates.add(tpl)

    return repeated_templates


def is_metadata_or_noise_line(line: str, repeated_templates: set[str] | None = None) -> bool:
    """Kiểm tra một dòng đơn lẻ có phải thông tin nhiễu (ngày tháng, số trang, mã môn, footer...) không."""
    s = _strip_structural_prefix(line)
    if not s:
        return True
    if repeated_templates and _normalize_footer_template(s) in repeated_templates:
        return True
    if _STANDALONE_PAGE_RE.match(s):
        return True
    if _STANDALONE_DATE_RE.match(s):
        return True
    if _STANDALONE_COURSE_CODE_RE.match(s):
        return True
    if _COURSE_CODE_PREFIX_FOOTER_RE.match(s):
        return True
    if _TRAILING_SLIDE_COUNTER_FOOTER_RE.match(s):
        return True
    if _BARE_CHAPTER_MARKER_RE.match(s):
        return True
    if _INSTITUTION_OR_AUTHOR_RE.match(s):
        return True
    return False


def is_noise_heading(heading: str) -> bool:
    """Kiểm tra tiêu đề nhánh/mục do AI hoặc Engine sinh ra có phải mục lục, mã môn, ngày tháng không."""
    s = _strip_structural_prefix(heading).strip("“”\"' -•:")
    if not s:
        return True
    if _OUTLINE_HEADING_RE.match(s) or _SKIP_BLOCK_HEADING_RE.match(s):
        return True
    if is_metadata_or_noise_line(s):
        return True
    return False


_GENERIC_PLACEHOLDER_FILENAME_RE = re.compile(
    r"^(?:[_\-\s0-9]*(?:test|du[_\-\s]*an|tai[_\-\s]*lieu|document|docx?|pptx?|pdf|txt|"
    r"sample|demo|untitled|file|bai[_\-\s]*tap|van[_\-\s]*ban|nhap|draft|copy))+[_\-\s0-9]*$",
    re.IGNORECASE,
)


def _infer_prose_entity_title(raw_text: str) -> str:
    """
    Thuật toán thống kê thực thể tên riêng & tên tác phẩm/khái niệm lặp lại giữa câu cho văn bản văn xuôi
    không có dòng tiêu đề riêng (hoàn toàn dựa trên chữ hoa giữa câu & tần suất, không dùng từ điển cứng).
    """
    text = re.sub(r"\s+", " ", _strip_xml_leaks(raw_text or "")).strip()
    if len(text) < 60:
        return ""

    # 1. Thống kê cụm Danh từ riêng viết hoa toàn bộ các âm tiết (2..4 từ, ví dụ tên tác giả/tổ chức/công nghệ)
    proper_counts: Counter[str] = Counter()
    ignore_proper = {"Việt Nam", "Miền Bắc", "Miền Nam", "Ngữ Văn", "Thế Giới", "Phương Tây", "Đông Nam"}
    for m in re.finditer(r"\b([A-ZÀ-ỸĐ][a-zà-ỹđ]+(?:\s+[A-ZÀ-ỸĐ][a-zà-ỹđ]+){1,3})\b", text):
        cand = m.group(1).strip()
        if cand not in ignore_proper:
            proper_counts[cand] += 1

    # 2. Phát hiện tên tác phẩm/khái niệm viết hoa chữ cái đầu xuất hiện Ở GIỮA CÂU (sau dấu phẩy hoặc từ thường)
    # và kiểm tra xem cụm đó lặp lại >= 2 lần trong toàn văn bản
    mid_sentence_topics: Counter[str] = Counter()
    for m in re.finditer(
        r"(?:,\s+|trong\s+|bài\s+thơ\s+|tác\s+phẩm\s+|mô\s+hình\s+|hệ\s+thống\s+|thuật\s+toán\s+)"
        r"([A-ZÀ-ỸĐ][a-zà-ỹđ]+(?:\s+[a-zà-ỹđ]+){1,5}?)"
        r"(?=\s+(?:được|là|còn|không\s+chỉ|đã|có|trong|của|với|ra\s+đời|gồm|giúp|đóng\s+vai\s+trò)\b|[,\.;])",
        text,
    ):
        phrase = m.group(1).strip()
        if len(re.findall(re.escape(phrase), text, flags=re.IGNORECASE)) >= 2:
            mid_sentence_topics[phrase] += 1

    # Cũng xét cụm chủ ngữ mở đầu đoạn văn nếu cụm đó xuất hiện lại >= 2 lần trong toàn văn bản
    stop_starters = {
        "trong", "ngoài", "không", "chính", "nhà", "bài", "tác", "có", "đây", "đó",
        "ông", "bà", "vì", "từ", "qua", "nhờ", "với", "this", "these", "that", "it", "they",
    }
    for para in re.split(r"\n+", raw_text or ""):
        p_s = para.strip()
        m_head = re.match(
            r"^([A-ZÀ-ỸĐ][A-Za-zÀ-ỹđ0-9\-]+(?:\s+[A-Za-zÀ-ỹđ0-9\-]+){1,5}?)\s+"
            r"(?:được\s+sáng\s+tác|là\b|được\s+định\s+nghĩa|đóng\s+vai\s+trò|ra\s+đời|bao\s+gồm|"
            r"is\s+(?:a|an|the)\b|refers\s+to\b)\b",
            p_s,
        )
        if m_head:
            phrase = m_head.group(1).strip()
            if phrase.split()[0].lower() not in stop_starters:
                occurrences = len(re.findall(re.escape(phrase), text, flags=re.IGNORECASE))
                if occurrences >= 2:
                    mid_sentence_topics[phrase] += occurrences

    top_topic = mid_sentence_topics.most_common(1)[0][0] if mid_sentence_topics else ""
    top_proper = (
        proper_counts.most_common(1)[0][0]
        if proper_counts and proper_counts.most_common(1)[0][1] >= 2
        else ""
    )

    if top_topic and top_proper and top_proper.lower() not in top_topic.lower():
        return f"{top_topic} – {top_proper}"
    if top_topic:
        return top_topic
    if top_proper:
        return top_proper
    return ""


def extract_clean_title_hint(raw_text: str, fallback_filename: str = "") -> str:
    """
    Trích xuất tiêu đề bài học sạch từ phần đầu tài liệu (ví dụ 'Lesson 01: Introduction to Software Engineering'
    -> 'Introduction to Software Engineering'), bỏ qua mã môn ('502045'), tên file tạm ('TestDuan') và ngày tháng.
    """
    cleaned_fallback = re.sub(r"^\d{1,3}[_\-\.\s]+", "", (fallback_filename or "").strip())
    cleaned_fallback = re.sub(r"\.[a-zA-Z0-9]{2,5}$", "", cleaned_fallback).strip()
    is_generic_fallback = (
        not cleaned_fallback
        or len(cleaned_fallback) < 4
        or bool(_GENERIC_PLACEHOLDER_FILENAME_RE.match(cleaned_fallback))
        or bool(re.fullmatch(r"[0-9a-fA-F\-]{32,36}", cleaned_fallback))
    )

    head_lines = [
        _strip_structural_prefix(line)
        for line in _strip_xml_leaks(raw_text or "").splitlines()[:25]
        if _strip_structural_prefix(line)
    ]

    # 1. Ưu tiên dòng 'Lesson 01: <Tên bài>' hoặc 'Chapter 01: <Tên chương>'
    for line in head_lines[:12]:
        m = _CHAPTER_WITH_TITLE_RE.match(line)
        if m:
            candidate = _INLINE_STUDY_MARKER_RE.sub(" ", m.group("title")).strip(" -–:.")
            if 4 <= len(candidate) <= 120 and not is_metadata_or_noise_line(candidate):
                return candidate

    # 2. Dòng '<Mã môn> - <Tên bài>' ở trang đầu nếu chưa có Lesson/Chapter title
    course_title_candidate = ""
    for line in head_lines[:10]:
        m = _COURSE_WITH_TITLE_RE.match(line)
        if m:
            cand = m.group("title").strip(" -–:.")
            if 4 <= len(cand) <= 110 and not _STANDALONE_DATE_RE.match(cand):
                course_title_candidate = cand
                break

    if not is_generic_fallback:
        return cleaned_fallback
    if course_title_candidate:
        return course_title_candidate

    for line in head_lines[:10]:
        if (
            5 <= len(line) <= 95
            and not line.endswith((".", "!", "?"))
            and not is_metadata_or_noise_line(line)
            and not _OUTLINE_HEADING_RE.match(line)
            and not _SKIP_BLOCK_HEADING_RE.match(line)
        ):
            return line

    # 3. Tài liệu văn xuôi không có dòng tiêu đề riêng và tên file là tên tạm ('TestDuan.docx')
    inferred_prose_title = _infer_prose_entity_title(raw_text)
    if inferred_prose_title:
        return inferred_prose_title

    if is_generic_fallback and head_lines:
        first_sent = re.split(r"[.!?]", head_lines[0], maxsplit=1)[0].strip()
        first_words = first_sent.split()
        if len(first_words) >= 3:
            return " ".join(first_words[:8]).strip(" ,;:-–")

    return cleaned_fallback or "Tài liệu học tập"


def _is_cover_block(block_lines: list[str], is_first_block: bool) -> bool:
    """Nhận diện khối trang bìa slide (chỉ gồm mã môn, tên môn, Chapter/Lesson, tên GV, ngày tháng)."""
    if not is_first_block or not block_lines or len(block_lines) > 8:
        return False
    plain_lines = [_strip_structural_prefix(l) for l in block_lines if _strip_structural_prefix(l)]
    if not plain_lines:
        return True
    for line in plain_lines:
        if len(line) > 95 or (line.endswith((".", "!", "?")) and len(line.split()) >= 10):
            return False

    cover_cues = 0
    for line in plain_lines:
        if (
            _CHAPTER_WITH_TITLE_RE.match(line)
            or _BARE_CHAPTER_MARKER_RE.match(line)
            or _STANDALONE_COURSE_CODE_RE.match(line)
            or _COURSE_WITH_TITLE_RE.match(line)
            or _INSTITUTION_OR_AUTHOR_RE.match(line)
            or _STANDALONE_DATE_RE.match(line)
            or re.match(r"^(?:lecture|lesson|chapter|chương|bài)\b", line, re.IGNORECASE)
        ):
            cover_cues += 1
    return cover_cues >= 1 and all(len(line.split()) <= 14 for line in plain_lines)


def _is_outline_or_skip_block(block_lines: list[str]) -> bool:
    """
    Nhận diện khối 'Topics covered' / 'Outline' / 'Giới thiệu chương' / 'Mục lục' / 'Discussion' / 'Thank you'.
    """
    if not block_lines:
        return True
    first = _INLINE_STUDY_MARKER_RE.sub(" ", _strip_structural_prefix(block_lines[0])).strip()
    if _SKIP_BLOCK_HEADING_RE.match(first):
        return True
    if _OUTLINE_HEADING_RE.match(first):
        body = [_strip_structural_prefix(line) for line in block_lines[1:]]
        long_explanatory = sum(
            1 for line in body if len(line) > 120 or (line.endswith(".") and len(line.split()) >= 14)
        )
        if long_explanatory == 0:
            return True
    return False


def _is_slide_boundary_noise(line: str, repeated_templates: set[str]) -> bool:
    """Chỉ các dòng chân trang / số trang / ngày tháng lặp lại mới đóng vai trò ngắt ranh giới slide."""
    s = _strip_structural_prefix(line)
    if not s:
        return False
    if _normalize_footer_template(s) in repeated_templates:
        return True
    return bool(
        _STANDALONE_PAGE_RE.match(s)
        or _STANDALONE_DATE_RE.match(s)
        or _COURSE_CODE_PREFIX_FOOTER_RE.match(s)
        or _TRAILING_SLIDE_COUNTER_FOOTER_RE.match(s)
    )


def _preserve_bullet_indent(raw_line: str) -> tuple[str, str]:
    """Tách phần thụt lề bullet ('  ', '    ') để không bị mất cấu trúc cây danh sách khi chuẩn hóa."""
    m = re.match(r"^( {2,8})(?=[-*•◦▪➢►+]\s)", raw_line)
    if m:
        spaces = "  " * min(4, len(m.group(1)) // 2)
        return spaces, raw_line[len(m.group(1)):]
    return "", raw_line


def _merge_wrapped_lines(lines: list[str]) -> list[str]:
    """
    Nối các dòng bị ngắt giữa câu do định dạng in đậm/màu trong PPTX & PDF.
    Bảo toàn dòng mới nếu là Heading ('# ') hoặc Bullet ('- ', '  - ').
    """
    if not lines:
        return []
    merged: list[str] = []
    for line in lines:
        indent, body = _preserve_bullet_indent(line)
        s = body.strip()
        if not s:
            continue
        full_line = f"{indent}{s}"
        if not merged:
            merged.append(full_line)
            continue

        # Không bao giờ gộp dòng có đánh dấu cấu trúc Heading hoặc Bullet vào dòng trước
        if indent or re.match(r"^(?:#{1,6}\s|[-*•◦▪➢►+]\s)", s):
            merged.append(full_line)
            continue

        prev = merged[-1]
        starts_lower = bool(re.match(r"^[a-zà-ỹđ]", s))
        starts_closing_punct = s[0] in ")].,;:?!"
        prev_opens_bracket = prev.endswith(("(", "["))
        is_code_like = any(ch in prev or ch in s for ch in ("{", "}", "//", "/*", "*/")) or prev.endswith(";")

        if starts_closing_punct:
            sep = "" if s[0] in ".,;:?!)]" else " "
            merged[-1] = re.sub(r"(?<=\S)[ \t]+", " ", f"{prev}{sep}{s}").rstrip()
        elif prev_opens_bracket:
            merged[-1] = f"{prev}{s}"
        elif starts_lower and not is_code_like and not prev.endswith((".", "!", "?", ";", ":")):
            merged[-1] = f"{prev} {s}"
        else:
            merged.append(full_line)
    return merged


def clean_academic_text(text: str, filename: str = "") -> str:
    """
    Làm sạch toàn diện văn bản trích xuất từ slide/tài liệu học thuật, đồng thời bảo toàn
    ký hiệu cấu trúc phân cấp ('# Heading', '- Bullet', '  - Sub-bullet').
    """
    if not text or not text.strip():
        return ""

    raw = _strip_xml_leaks(text)
    raw = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", raw)

    raw_lines: list[str] = []
    for raw_l in raw.splitlines():
        indent, rest = _preserve_bullet_indent(raw_l)
        norm_rest = re.sub(r"[ \t]+", " ", rest).strip()
        raw_lines.append(f"{indent}{norm_rest}" if norm_rest else "")

    non_empty_lines = [line for line in raw_lines if line]
    repeated_templates = _detect_repeated_headers_footers(non_empty_lines)

    blocks: list[list[str]] = []
    current_block: list[str] = []

    for line in raw_lines:
        if not line:
            if current_block:
                blocks.append(current_block)
                current_block = []
            continue

        indent, body = _preserve_bullet_indent(line)
        body = _collapse_spaced_caps(body)
        if _is_slide_boundary_noise(body, repeated_templates):
            if current_block:
                blocks.append(current_block)
                current_block = []
            continue

        if is_metadata_or_noise_line(body, repeated_templates):
            continue

        cleaned_body = _INLINE_STUDY_MARKER_RE.sub(" ", body)
        cleaned_body = re.sub(r"^(#{1,6}\s+)?\[?\bSlide\s*\d+\]?\s*[:\-–.]?\s*", r"\1", cleaned_body, flags=re.IGNORECASE)
        cleaned_body = re.sub(r"[ \t]+", " ", cleaned_body).strip()
        if not cleaned_body or is_metadata_or_noise_line(cleaned_body, repeated_templates):
            continue

        if _strip_structural_prefix(cleaned_body).lower() in {"question", "answer", "characteristic", "description"}:
            continue

        current_block.append(f"{indent}{cleaned_body}")

    if current_block:
        blocks.append(current_block)

    kept_blocks: list[str] = []
    seen_blocks: set[str] = set()

    for idx, raw_block in enumerate(blocks):
        block = _merge_wrapped_lines(raw_block)
        if not block:
            continue

        if idx == 0 and _is_cover_block(block, is_first_block=True):
            continue

        while block and (
            _BARE_CHAPTER_MARKER_RE.match(_strip_structural_prefix(block[0]))
            or (idx <= 1 and _CHAPTER_WITH_TITLE_RE.match(_strip_structural_prefix(block[0])))
        ):
            block = block[1:]
        if not block:
            continue

        if _is_outline_or_skip_block(block):
            continue

        if len(block) == 1:
            only_plain = _strip_structural_prefix(block[0])
            if _CHAPTER_WITH_TITLE_RE.match(only_plain) or _COURSE_WITH_TITLE_RE.match(only_plain):
                continue
            if (
                len(only_plain.split()) <= 9
                and ":" not in only_plain
                and not only_plain.endswith((".", "?", "!"))
                and len(blocks) >= 5
            ):
                continue

        block_text = "\n".join(block).strip()
        norm_block = re.sub(r"\W+", " ", block_text.lower()).strip()
        if len(norm_block) < 8 or norm_block in seen_blocks:
            continue
        seen_blocks.add(norm_block)
        kept_blocks.append(block_text)

    result = "\n\n".join(kept_blocks).strip()
    if len(result) < 20:
        fallback_lines = _merge_wrapped_lines([
            line for line in non_empty_lines
            if not is_metadata_or_noise_line(line, repeated_templates)
        ])
        return "\n".join(fallback_lines).strip()
    return result
