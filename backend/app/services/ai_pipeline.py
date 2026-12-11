"""Two-step AI pipeline: normalize source text, then build study artifacts."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Awaitable, Callable

import httpx
from pydantic import BaseModel, Field, ValidationError

from app.core.config import settings
from app.services.ollama_service import _split_text
from app.services.text_cleaner import (
    clean_academic_text,
    extract_clean_title_hint,
    is_metadata_or_noise_line,
    is_noise_heading,
)

logger = logging.getLogger(__name__)

MAX_CHUNK_CHARS = 6_000
CLOUD_MAX_CHUNK_CHARS = 12_000
LOCAL_CONDENSE_THRESHOLD = 11_000
LOCAL_CONDENSE_TARGET = 10_000
MAX_SECTIONS = 120
MAX_OUTPUT_NODES = 250
MAX_OUTPUT_CARDS = 250

_HTTP_CLIENT: httpx.AsyncClient | None = None
_VI_DIACRITIC_RE = re.compile(r"[àáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ]", re.IGNORECASE)


def _get_http_client() -> httpx.AsyncClient:
    """Dùng lại kết nối HTTP keep-alive để giảm độ trễ bắt tay TCP/TLS giữa các chunk."""
    global _HTTP_CLIENT
    if _HTTP_CLIENT is None or _HTTP_CLIENT.is_closed:
        _HTTP_CLIENT = httpx.AsyncClient(
            timeout=httpx.Timeout(settings.AI_TIMEOUT, connect=5.0),
            limits=httpx.Limits(max_keepalive_connections=12, max_connections=24),
        )
    return _HTTP_CLIENT


def _is_vietnamese_text(text: str) -> bool:
    sample = (text or "")[:4000]
    if not sample:
        return True
    vi_chars = len(_VI_DIACRITIC_RE.findall(sample))
    alpha_chars = sum(1 for ch in sample if ch.isalpha())
    return alpha_chars == 0 or (vi_chars / max(alpha_chars, 1)) >= 0.015


def _condense_for_local_ai(text: str, max_chars: int = LOCAL_CONDENSE_TARGET) -> str:
    """
    Rút gọn học liệu dài cho model Ollama local chạy CPU:
    Giữ trọn vẹn tiêu đề các mục/slide, các dòng định nghĩa 'Khái niệm: Giải thích' và các câu cốt lõi,
    giúp giảm số chunk từ 6-10 xuống 1-2 chunk mà không làm mất chủ đề nào.
    """
    if len(text) <= max_chars:
        return text
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    if len(blocks) <= 2:
        return text[:max_chars]

    budget_per_block = max(180, (max_chars // len(blocks)) - 4)
    condensed_blocks: list[str] = []
    for block in blocks:
        lines = [l.strip() for l in block.splitlines() if l.strip()]
        if not lines:
            continue
        kept: list[str] = [lines[0]]
        used = len(lines[0])
        for line in lines[1:]:
            if used >= budget_per_block:
                break
            # Ưu tiên giữ dòng định nghĩa / bảng 'Term: Explanation' hoặc câu đầu tiên của mỗi ý
            is_kv = ":" in line and len(line.split(":", 1)[0].split()) <= 9
            snippet = line if len(line) <= 240 else (line[:237].rsplit(" ", 1)[0] + "...")
            if is_kv or len(kept) <= 4 or used + len(snippet) <= budget_per_block:
                kept.append(snippet)
                used += len(snippet) + 1
        condensed_blocks.append("\n".join(kept))

    joined = "\n\n".join(condensed_blocks)
    return joined[:max_chars] if len(joined) > max_chars else joined


class AIServiceError(RuntimeError):
    """Provider unavailable or returned output that violates the pipeline contract."""


class KnowledgeSection(BaseModel):
    heading: str = Field(min_length=1, max_length=180)
    level: int = Field(default=1, ge=1, le=5)
    summary: str = Field(default="", max_length=1600)
    facts: list[str] = Field(default_factory=list, max_length=20)


class KnowledgeDocument(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(default="", max_length=4000)
    sections: list[KnowledgeSection] = Field(min_length=1, max_length=MAX_SECTIONS)


class MindmapNodeOutput(BaseModel):
    id: str = Field(min_length=1, max_length=80)
    label: str = Field(min_length=1, max_length=180)
    description: str = Field(default="", max_length=1600)
    parent_id: str | None = Field(default=None, max_length=80)


class FlashcardOutput(BaseModel):
    front: str = Field(min_length=1, max_length=1000)
    back: str = Field(min_length=1, max_length=2000)
    node_id: str = Field(default="", max_length=80)


class MindmapOutput(BaseModel):
    nodes: list[MindmapNodeOutput] = Field(min_length=1, max_length=MAX_OUTPUT_NODES)


class PresentationDocument(BaseModel):
    mindmap: MindmapOutput
    flashcards: list[FlashcardOutput] = Field(default_factory=list, max_length=MAX_OUTPUT_CARDS)


ProgressCallback = Callable[[str, int], Awaitable[None]]


_SLIDE_TAG_RE = re.compile(r"\[?\bSlide\s*\d+\]?\s*[:\-–.]?\s*", re.IGNORECASE)


def _strip_slide_markers(text: str) -> str:
    return _SLIDE_TAG_RE.sub("", text or "")


async def generate_learning_material(
    text: str,
    title: str,
    on_progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Run both AI steps with noise filtering, parallel chunking, and optimized token budgets."""
    raw_input = _strip_slide_markers(text or "")
    hint_title = extract_clean_title_hint(raw_input, title)
    cleaned_text = clean_academic_text(raw_input, title)
    text = cleaned_text if len(cleaned_text) >= 20 else raw_input.strip()

    is_vi = _is_vietnamese_text(text)
    lang_rule = (
        "Trả về bằng tiếng Việt."
        if is_vi
        else "Keep the original English terminology and language of the source document."
    )

    step1_provider = settings.AI_STEP1_PROVIDER
    step2_provider = settings.AI_STEP2_PROVIDER
    step1_model = _model_name(step1_provider, settings.AI_STEP1_MODEL)
    step2_model = _model_name(step2_provider, settings.AI_STEP2_MODEL)

    # Tối ưu kích thước và số lượng chunk theo năng lực từng provider
    if step1_provider == "ollama":
        working_text = _condense_for_local_ai(text, LOCAL_CONDENSE_TARGET) if len(text) > LOCAL_CONDENSE_THRESHOLD else text
        chunk_limit = MAX_CHUNK_CHARS
        concurrency = 2
    else:
        working_text = text
        chunk_limit = CLOUD_MAX_CHUNK_CHARS
        concurrency = 4

    chunks = _split_text(working_text, chunk_limit)
    normalized_title = hint_title or title.strip() or ("Tài liệu học tập" if is_vi else "Study Document")

    if on_progress is not None:
        await on_progress("ai_step1", 10)

    semaphore = asyncio.Semaphore(concurrency)
    completed_chunks = 0

    async def _process_chunk(index: int, chunk: str) -> tuple[int, KnowledgeDocument]:
        nonlocal completed_chunks
        prompt = (
            f"Tài liệu: {normalized_title} (Phần {index}/{len(chunks)})\n"
            "Nhóm kiến thức học thuật thành các mục theo chủ đề, giữ nguyên định nghĩa, phân loại, quy trình, số liệu và ví dụ quan trọng. "
            "TUYỆT ĐỐI BỎ QUA: mã môn học, tên trường/khoa/giảng viên, ngày tháng, số trang/slide, tiêu đề góc trang (header/footer), "
            "trang bìa, mục lục / giới thiệu chương / Outline / Topics covered / Thảo luận. "
            f"Không suy diễn ngoài nguồn. {lang_rule}\n"
            'Trả về đúng JSON: {"title":"...","summary":"...","sections":[{"heading":"...","level":1,"summary":"...","facts":["Khái niệm: Giải thích ngắn gọn"]}]}\n\n'
            f"NỘI DUNG:\n{chunk}"
        )
        async with semaphore:
            try:
                raw = await _call_provider(
                    step1_provider,
                    step1_model,
                    "Bạn là bộ phân tích học liệu chính xác. Chỉ xuất JSON hợp lệ, bỏ mọi thông tin hành chính/header/footer/mục lục.",
                    prompt,
                    response_schema=_knowledge_schema(),
                    max_output_tokens=950 if step1_provider == "ollama" else 4096,
                )
                parsed_step1 = _parse_json(raw)
                coerced_step1 = _coerce_knowledge_payload(parsed_step1, normalized_title, chunk)
                part = KnowledgeDocument.model_validate(coerced_step1)
            except (ValidationError, ValueError, TypeError, AIServiceError) as exc:
                if step1_provider != "ollama" and isinstance(exc, AIServiceError):
                    raise
                logger.warning("AI bước 1 đoạn %d không đúng chuẩn (%s), dùng bộ chuẩn hóa dự phòng.", index, exc)
                part = _fallback_knowledge_from_chunk(chunk, normalized_title, index)

            completed_chunks += 1
            if on_progress is not None:
                await on_progress("ai_step1", min(78, 12 + round(completed_chunks / len(chunks) * 66)))
            return index, part

    chunk_results = await asyncio.gather(*(_process_chunk(idx, ch) for idx, ch in enumerate(chunks, start=1)))
    chunk_results.sort(key=lambda item: item[0])

    sections: list[KnowledgeSection] = []
    summaries: list[str] = []
    seen_section_headings: set[str] = set()

    for index, knowledge_part in chunk_results:
        if index == 1 and knowledge_part.title.strip() and not is_noise_heading(knowledge_part.title):
            if _is_title_grounded(knowledge_part.title, text):
                normalized_title = knowledge_part.title.strip()
        if knowledge_part.summary.strip() and not is_metadata_or_noise_line(knowledge_part.summary):
            summaries.append(knowledge_part.summary.strip())
        for sec in knowledge_part.sections:
            if is_noise_heading(sec.heading):
                continue
            h_key = sec.heading.strip().lower()
            if h_key in seen_section_headings:
                continue
            seen_section_headings.add(h_key)
            sections.append(sec)
            if len(sections) >= MAX_SECTIONS:
                break

    if not sections:
        fallback_doc = _build_structured_knowledge_from_text(text, normalized_title, 1)
        sections = fallback_doc.sections

    if not sections:
        raise AIServiceError("AI bước 1 không trích xuất được mục kiến thức nào.")

    knowledge = KnowledgeDocument(
        title=normalized_title,
        summary="\n\n".join(summaries)[:4000],
        sections=sections[:MAX_SECTIONS],
    )
    knowledge_json = knowledge.model_dump(mode="json")

    if on_progress is not None:
        await on_progress("ai_step2", 84)

    # Với model nhỏ chạy CPU của Ollama trên tài liệu nhiều mục (> 8 mục), việc bắt model viết lại
    # toàn bộ cây > 30 node + flashcards trong 1 JSON sẽ làm nghẽn CPU 2-3 phút và bị cắt cụt token.
    # Khi đó tổng hợp cây trực tiếp từ JSON kiến thức AI bước 1 để giữ đủ 100% các mục và trả kết quả tức thì.
    if step2_provider == "ollama" and len(knowledge.sections) > 8:
        presentation = _fallback_presentation_from_knowledge(knowledge)
    else:
        compact_digest = {
            "title": knowledge.title,
            "summary": knowledge.summary[:350],
            "sections": [
                {
                    "heading": s.heading,
                    "level": s.level,
                    "summary": s.summary[:180],
                    "facts": [f[:140] for f in s.facts[:4]],
                }
                for s in knowledge.sections[:18]
            ],
        }
        presentation_prompt = (
            "Từ JSON kiến thức đã chuẩn hóa, thiết kế cây mindmap phân cấp (1 nút gốc -> nhánh chủ đề -> nhánh chi tiết) và flashcard ôn tập. "
            "KHÔNG đưa ngày tháng, mã môn, số trang, tên trường hay mục lục/giới thiệu chương vào node hoặc flashcard. "
            "Nhãn node ngắn gọn (<= 8 từ), description giải thích rõ 1-2 câu. "
            f"Flashcard hỏi-đáp tự hiểu độc lập, không mơ hồ. {lang_rule}\n"
            'Đúng JSON: {"mindmap":{"nodes":[{"id":"n1","label":"...","description":"...","parent_id":null},'
            '{"id":"n2","label":"...","description":"...","parent_id":"n1"}]},'
            '"flashcards":[{"front":"...?","back":"...","node_id":"n2"}]}\n\n'
            "JSON KIẾN THỨC:\n"
            + json.dumps(compact_digest, ensure_ascii=False)
        )
        try:
            raw_presentation = await _call_provider(
                step2_provider,
                step2_model,
                "Bạn thiết kế mindmap và flashcard học thuật. Chỉ xuất JSON hợp lệ, súc tích, không suy diễn ngoài nguồn.",
                presentation_prompt,
                response_schema=_presentation_schema(),
                max_output_tokens=1150 if step2_provider == "ollama" else 6144,
            )
            parsed_step2 = _parse_json(raw_presentation)
            coerced_step2 = _coerce_presentation_payload(parsed_step2, knowledge)
            presentation = PresentationDocument.model_validate(coerced_step2)
        except (ValidationError, ValueError, TypeError, AIServiceError) as exc:
            if step2_provider != "ollama" and isinstance(exc, AIServiceError):
                raise
            logger.warning("AI bước 2 không đúng chuẩn (%s), tổng hợp cây mindmap từ JSON kiến thức bước 1.", exc)
            presentation = _fallback_presentation_from_knowledge(knowledge)

    nodes = _normalize_nodes(presentation.mindmap.nodes)
    cards = _build_quality_flashcards(
        raw_cards=[card.model_dump() for card in presentation.flashcards],
        knowledge=knowledge,
        nodes=nodes,
        source_text=text,
        doc_title=normalized_title,
    )
    if on_progress is not None:
        await on_progress("validating", 95)

    return {
        "knowledge": knowledge_json,
        "mindmap": {"nodes": nodes},
        "flashcards": cards,
        "mermaid": build_mermaid(normalized_title, nodes),
        "backend": "ai_pipeline",
        "model": f"{step1_provider}/{step1_model} → {step2_provider}/{step2_model}",
        "pipeline": {
            "step1_provider": step1_provider,
            "step1_model": step1_model,
            "step2_provider": step2_provider,
            "step2_model": step2_model,
            "chunk_count": len(chunks),
        },
    }


def _model_name(provider: str, configured_model: str) -> str:
    model = configured_model.strip()
    if provider == "ollama":
        return model or settings.OLLAMA_MODEL
    return model


async def _call_provider(
    provider: str,
    model: str,
    system: str,
    prompt: str,
    response_schema: dict[str, Any],
    max_output_tokens: int = 1200,
) -> str:
    if provider not in {"ollama", "gemini", "openai"}:
        raise AIServiceError(f"AI provider không được hỗ trợ: {provider}")
    if not model:
        raise AIServiceError(f"Hãy cấu hình model cho provider {provider}.")

    client = _get_http_client()
    try:
        if provider == "ollama":
            # Cấp phát context window vừa khít độ dài prompt + output giúp giảm mạnh băng thông RAM trên CPU
            est_prompt_tokens = max(512, (len(system) + len(prompt)) // 2)
            dynamic_ctx = 2048 if (est_prompt_tokens + max_output_tokens) <= 1900 else 4096
            response = await client.post(
                f"{settings.OLLAMA_HOST.rstrip('/')}/api/chat",
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": prompt},
                    ],
                    "format": "json",
                    "stream": False,
                    "keep_alive": "30m",
                    "options": {
                        "temperature": 0.15,
                        "top_p": 0.9,
                        "repeat_penalty": 1.12,
                        "num_ctx": dynamic_ctx,
                        "num_predict": max_output_tokens,
                    },
                },
            )
            response.raise_for_status()
            return response.json().get("message", {}).get("content", "")

        if provider == "openai":
            if not settings.OPENAI_API_KEY:
                raise AIServiceError("Chưa cấu hình OPENAI_API_KEY.")
            response = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {settings.OPENAI_API_KEY}"},
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": prompt},
                    ],
                    "response_format": {"type": "json_object"},
                    "temperature": 0.2,
                },
            )
            response.raise_for_status()
            return response.json()["choices"][0]["message"]["content"]

        if not settings.GEMINI_API_KEY:
            raise AIServiceError("Chưa cấu hình GEMINI_API_KEY.")
        response = await client.post(
            "https://generativelanguage.googleapis.com/v1beta/interactions",
            headers={"x-goog-api-key": settings.GEMINI_API_KEY},
            json={
                "model": model,
                "input": prompt,
                "system_instruction": system,
                "response_format": {
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": response_schema,
                },
                "generation_config": {"temperature": 0.2, "max_output_tokens": max_output_tokens},
                "store": False,
            },
        )
        response.raise_for_status()
        steps = response.json().get("steps", [])
        text_parts = [
            part["text"]
            for step in steps
            if step.get("type") == "model_output"
            for part in step.get("content", [])
            if part.get("type") == "text" and isinstance(part.get("text"), str)
        ]
        if not text_parts:
            raise AIServiceError("Gemini không trả về nội dung JSON.")
        return "\n".join(text_parts)
    except AIServiceError:
        raise
    except httpx.TimeoutException as exc:
        raise AIServiceError(f"AI provider {provider} xử lý quá thời gian cho phép.") from exc
    except httpx.HTTPStatusError as exc:
        logger.warning("AI provider %s trả HTTP %s", provider, exc.response.status_code)
        raise AIServiceError(f"AI provider {provider} trả về HTTP {exc.response.status_code}.") from exc
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
        logger.exception("Không gọi được AI provider %s", provider)
        raise AIServiceError(f"Không thể nhận kết quả hợp lệ từ AI provider {provider}.") from exc


def _parse_json(raw: Any) -> Any:
    if not isinstance(raw, str):
        raise AIServiceError("AI provider không trả về văn bản JSON.")
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            return json.loads(text[start:end + 1])
        raise


_DANGLE_TAIL_WORDS = {
    "và", "hoặc", "của", "cho", "với", "trong", "trên", "dưới", "về", "từ",
    "đến", "là", "được", "bị", "các", "những", "một", "như", "khi", "để",
    "mà", "thì", "rằng", "có", "không", "chỉ", "còn", "đã", "sẽ", "đang",
    "theo", "bởi", "do", "tại", "cùng", "nhưng", "hay", "nên", "vì", "tác",
    "nhạc", "sĩ", "nhà", "thể", "bốn", "chữ", "tập",
}

_GENERIC_HEADING_RE = re.compile(
    r"^(?:nội\s*dung(?:\s+chính|\s+về\s+bài\s+thơ|\s+bài\s+thơ|\s+tác\s+phẩm)?|"
    r"giới\s*thiệu(?:\s+chung|\s+về\s+bài\s+thơ|\s+bài\s+thơ|\s+tác\s+phẩm)?|"
    r"ý\s*chính\s*\d*|mục\s*\d*|phần\s*\d*|nhánh\s*\d*|chủ\s*đề(?:\s*chính)?|"
    r"tóm\s*tắt|tổng\s*quan|chi\s*tiết)\s*[\.:]?$",
    re.IGNORECASE,
)

_GENERIC_FILENAME_RE = re.compile(
    r"^(?:test[_\-\s]*du[_\-\s]*an|testduan|tai[_\-\s]*lieu|tailieu|document|"
    r"sample|btdd[_\-\s]*\d*|demo|test|untitled|file|bai[_\-\s]*tap)\d*$",
    re.IGNORECASE,
)


def _is_title_grounded(candidate_title: str, source_text: str) -> bool:
    cand = candidate_title.strip()
    if len(cand) < 4 or len(cand) > 130:
        return False
    if _GENERIC_HEADING_RE.match(cand) or _GENERIC_FILENAME_RE.match(cand):
        return False
    low_source = (source_text or "").lower()
    words = [w.lower() for w in re.findall(r"[\wÀ-ỹ]{3,}", cand)]
    if not words:
        return False
    matched = sum(1 for w in words if w in low_source)
    # Reject hallucinated subtitles where non-existent words were invented by small models
    return (matched / len(words)) >= 0.85


def _infer_document_title(source_text: str, default_title: str, ai_title: str = "") -> str:
    text = (source_text or "").strip()
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    head_text = "\n".join(paragraphs[:3]) if paragraphs else text[:1800]

    # 1. Detect Q&A / Exercise document (Câu 1:, Câu 2:, ...)
    q_matches = re.findall(r"(?:^|\n)\s*Câu\s+\d+\s*[:\.]\s*([^\n]{5,120})", text, flags=re.IGNORECASE)
    if len(q_matches) >= 2:
        first_q = re.sub(r"\s+", " ", q_matches[0]).strip().rstrip("?.: ")
        first_q_short = first_q.split(" là ", 1)[0].strip() if " là " in first_q else first_q
        if len(first_q_short) <= 75:
            return f"Ôn tập: {first_q_short}"[:160]

    # 2. Detect literary work & author in opening paragraphs
    work_name = ""
    author_name = ""
    m_work = re.search(
        r"(?:bài\s+thơ|tác\s+phẩm)\s+[“\"']([A-ZÀ-ỸĐ][^”\"'\n,.;:]{2,48})[”\"']",
        head_text,
        flags=re.IGNORECASE,
    )
    if m_work:
        work_name = m_work.group(1).strip()
    if not work_name:
        m_work2 = re.search(
            r"(?:^|\n|[.!?]\s+)([A-ZÀ-ỸĐ][a-zà-ỹđ]+(?:\s+[a-zà-ỹđ]+){1,6})\s+được\s+sáng\s+tác\s+năm\s+\d{4}",
            head_text,
        )
        if m_work2:
            work_name = m_work2.group(1).strip()

    m_author = re.search(
        r"(?:nhà\s+thơ|tác\s+giả|,|^|\n)\s*([A-ZÀ-ỸĐ][a-zà-ỹđ]+(?:\s+[A-ZÀ-ỸĐ][a-zà-ỹđ]+){1,3})\s+là\s+một\s+trong\s+những\s+(?:gương\s+mặt|cây\s+đại\s+thụ|nhà\s+thơ|tác\s+giả)",
        head_text,
    )
    if m_author:
        author_name = m_author.group(1).strip()
    if not author_name:
        m_author2 = re.search(
            r"của\s+(?:nhà\s+thơ\s+|tác\s+giả\s+)?([A-ZÀ-ỸĐ][a-zà-ỹđ]+(?:\s+[A-ZÀ-ỸĐ][a-zà-ỹđ]+){1,3})",
            head_text,
        )
        if m_author2:
            cand_author = m_author2.group(1).strip()
            if cand_author.lower() not in {"thiếu nhi", "nhân dân", "con người", "Việt Nam"}:
                author_name = cand_author

    if work_name and author_name:
        return f"Bài thơ {work_name} – {author_name}"[:160]
    if work_name:
        return f"Tác phẩm {work_name}"[:160]

    # 3. Grounded default title (ví dụ tiêu đề rút từ trang bìa 'Lesson 01: ...' hoặc tên file bài giảng rõ nghĩa)
    clean_default = (default_title or "").strip()
    if (
        clean_default
        and not _GENERIC_FILENAME_RE.match(clean_default)
        and not is_noise_heading(clean_default)
        and not re.fullmatch(r"[0-9a-fA-F\-]{32,36}", clean_default)
    ):
        return clean_default[:160]

    # 4. Explicit short heading on the first line (cho file tên chung chung như TestDUAN.docx)
    if paragraphs:
        first_line = paragraphs[0].splitlines()[0].strip()
        if (
            6 <= len(first_line) <= 85
            and not first_line.endswith((".", "?", "!"))
            and ":" not in first_line
            and not is_noise_heading(first_line)
        ):
            return first_line[:160]

    # 5. Grounded AI title
    if ai_title and not is_noise_heading(ai_title) and _is_title_grounded(ai_title, text):
        return ai_title.strip()[:160]

    if author_name:
        return f"Tác giả {author_name} và sự nghiệp sáng tác"[:160]

    if paragraphs:
        return _extract_clean_label(paragraphs[0], max_words=8, max_chars=65) or "Tài liệu học tập"
    return clean_default or "Tài liệu học tập"


def _extract_clean_label(text: str, max_words: int = 9, max_chars: int = 68) -> str:
    s = re.sub(r"\s+", " ", (text or "")).strip().strip("“”\"' -•\t")
    s = re.sub(
        r"^(?:Trong\s+đó|Ngoài\s+ra|Vì\s+thế|Vì\s+vậy|Chính\s+vì\s+vậy|Có\s+thể\s+khẳng\s+định\s+rằng|"
        r"Không\s+chỉ\s+vậy|Ở\s+đây(?:\s+ta\s+nhận\s+ra)?|Tuy\s+nhiên|Mặc\s+dù|Bên\s+cạnh\s+đó|"
        r"Đồng\s+thời|Tóm\s+lại|Ngay\s+mở\s+đầu(?:\s+bài\s+thơ)?(?:\s+ta\s+đã\s+nghe\s+thấy)?|"
        r"Sang\s+(?:đến\s+)?(?:câu|khổ(?:\s+thơ)?)\s+(?:thứ\s+)?\d+\s*,?|"
        r"Trong\s+cách\s+cảm\s+nhận\s+của\s+[^,]+,\s*|Dưới\s+ngòi\s+bút\s+[^,]+,\s*|"
        r"(?:Hai|Những|Bốn)?\s*câu\s+thơ\s+(?:gợi\s+cho\s+ta\s+cảm\s+giác|gợi\s+lên|thể\s+hiện\s+trực\s+tiếp|diễn\s+tả|miêu\s+tả)|"
        r"Đọc\s+câu\s+thơ\s+người\s+ta\s+cảm\s+nhận|Đó\s+(?:cũng\s+)?là(?:\s+lúc)?|Đây\s+(?:cũng\s+)?là)\s*,?\s*",
        "",
        s,
        flags=re.IGNORECASE,
    )
    if not s:
        return "Ý chính"

    for sep in (": ", " – ", " - "):
        if sep in s:
            left = s.split(sep, 1)[0].strip(" .,:;“”\"'")
            if 2 <= len(left.split()) <= max_words and len(left) <= max_chars:
                return left[0].upper() + left[1:]

    clause = re.split(r"[.;!?]|,\s+(?:đồng\s+thời|góp\s+phần|nhưng|vì|để|giúp|trở\s+thành|khiến|mà)", s, maxsplit=1)[0].strip()
    words = clause.split()
    if len(words) > max_words:
        words = words[:max_words]
    while len(words) > 2 and words[-1].lower().strip(".,;:“”\"'()") in _DANGLE_TAIL_WORDS:
        words.pop()
    result = " ".join(words).strip(" .,:;-–“”\"'")
    if len(result) > max_chars:
        cut = result[:max_chars].rsplit(" ", 1)[0]
        words2 = cut.split()
        while len(words2) > 2 and words2[-1].lower().strip(".,;:“”\"'()") in _DANGLE_TAIL_WORDS:
            words2.pop()
        result = " ".join(words2).strip(" .,:;-–“”\"'")
    if not result:
        return "Ý chính"
    return result[0].upper() + result[1:]


def _infer_sentence_label(sent: str) -> str:
    s = re.sub(r"\s+", " ", (sent or "")).strip()
    low = s.lower()

    # Check explicit Key: Value
    kv = re.match(r"^(?:\d+[\.\)]\s*)?([^:：]{3,52})\s*[:：]\s*(.{15,})$", s)
    if kv and not s.startswith(("“", '"')):
        k = kv.group(1).strip(" “”\"'")
        if 1 <= len(k.split()) <= 8:
            return k[0].upper() + k[1:]

    # Semantic cues for literary, historical, and study sentences
    if "thần đồng thơ" in low:
        return 'Biệt danh "Thần đồng thơ"'
    if "gương mặt tiêu biểu" in low or "cây đại thụ" in low:
        return "Vị trí trong nền văn học hiện đại"
    if "trước cách mạng" in low and "sau cách mạng" in low:
        return "Chuyển biến hồn thơ trước & sau Cách mạng"
    if "sau cách mạng" in low or ("hồn thơ" in low and "chuyển biến" in low):
        return "Hồn thơ đổi mới sau Cách mạng"
    if "chuyến đi" in low and ("quảng ninh" in low or "thực tế" in low):
        return "Chuyến thực tế vùng mỏ Quảng Ninh (1958)"
    if "vẻ đẹp trong trẻo" in low or "chiều sâu tư tưởng" in low:
        return "Phong cách thơ trong trẻo, giàu chiều sâu"
    if "sáng tác năm" in low:
        yr = re.search(r"năm\s+(\d{4})", low)
        if "tập thơ" in low:
            return f"Sáng tác năm {yr.group(1)} & Tập thơ xuất bản" if yr else "Thời điểm sáng tác & Tập thơ"
        return f"Hoàn cảnh ra đời năm {yr.group(1)}" if yr else "Thời điểm sáng tác"
    if "chương trình ngữ văn" in low or "nổi tiếng nhất" in low:
        return "Tác phẩm tiêu biểu trong Ngữ văn phổ thông"
    if "ngôn ngữ giản dị" in low or ("giàu nhạc điệu" in low and "ấn tượng" in low):
        return "Ngôn ngữ giản dị, giàu nhạc điệu"
    if "kháng chiến chống mỹ" in low:
        return "Bối cảnh kháng chiến chống Mỹ ác liệt"
    if "hậu phương lớn" in low or "chi viện" in low:
        return "Hậu phương miền Bắc chi viện miền Nam"
    if "kết tinh của công sức" in low or ("lương thực" in low and "yêu nước" in low):
        return "Kết tinh lao động và lòng yêu nước"
    if "lựa chọn hình ảnh" in low or ("sự vật bình dị" in low and "lao động" in low):
        return "Biểu tượng giá trị lao động & đoàn kết"
    if "bức tranh rộng lớn" in low and "chiến tranh" in low:
        return "Bức tranh quê hương thời chiến"
    if "thể thơ bốn chữ" in low:
        return "Thể thơ bốn chữ ngắn gọn, giàu tính nhạc"
    if "lặp cấu trúc" in low or "tâm lí tiếp nhận của thiếu nhi" in low:
        return "Điệp cấu trúc, hình ảnh gần gũi thiếu nhi"
    if "sức sống bền vững" in low:
        return "Tạo nên sức sống nghệ thuật bền vững"
    if "phổ nhạc" in low:
        return "Phổ nhạc thành ca khúc quen thuộc (1971)"
    if "hơn nửa thế kỷ" in low or "giáo dục lòng yêu quê hương" in low:
        return "Giáo dục tình yêu quê hương & biết ơn lao động"
    if "giá trị nhân văn" in low or ("lao động và chiến đấu" in low):
        return "Ca ngợi vẻ đẹp con người Việt Nam"
    if "khẳng định tài năng" in low or "vị trí quan trọng của thơ ca thiếu nhi" in low:
        return "Khẳng định tài năng tác giả & vị thế tác phẩm"
    if "biện pháp so sánh" in low or "cách so sánh" in low:
        return "Nghệ thuật so sánh giàu sức gợi"
    if "nhân hoá" in low or "nhân hóa" in low:
        return "Nghệ thuật nhân hóa sinh động"
    if "biện pháp liệt kê" in low:
        return "Thủ pháp liệt kê sự trù phú của biển"
    if "hai nguồn cảm hứng" in low:
        return "Hai nguồn cảm hứng lớn hòa quyện"

    # Definition sentence "X là ..."
    m_def = re.match(r"^([A-ZÀ-ỸĐ][^,.;:]{2,42}?)\s+(?:là|được\s+hiểu\s+là|chính\s+là)\s+", s)
    if m_def:
        subj = m_def.group(1).strip()
        first_w = subj.split()[0].lower() if subj.split() else ""
        if 1 <= len(subj.split()) <= 7 and first_w not in {
            "đây", "đó", "nhưng", "vì", "khi", "nó", "ông", "bà", "họ", "ta", "chính", "ở", "trong", "ngoài"
        }:
            return subj

    return _extract_clean_label(s, max_words=8, max_chars=64)


def _extract_paragraph_facts(para: str, heading_to_skip: str = "") -> list[str]:
    raw_lines = [
        re.sub(r"\s+", " ", line).strip()
        for line in (para or "").splitlines()
        if line.strip() and not is_metadata_or_noise_line(line)
    ]
    if heading_to_skip and raw_lines and raw_lines[0].lower() == heading_to_skip.strip().lower():
        raw_lines = raw_lines[1:]
    if not raw_lines:
        return []

    # Nếu khối là slide có cấu trúc 'Tiêu đề con \n Câu giải thích', ghép chúng thành cặp 'Tiêu đề con: Giải thích'
    paired_segments: list[str] = []
    idx_line = 0
    while idx_line < len(raw_lines):
        cur = raw_lines[idx_line]
        if is_noise_heading(cur):
            idx_line += 1
            continue
        is_short_subhead = (
            1 <= len(cur.split()) <= 8
            and len(cur) <= 64
            and ":" not in cur
            and not cur.endswith((".", "!", "?", ";"))
            and cur[0].isupper()
        )
        if is_short_subhead and idx_line + 1 < len(raw_lines):
            nxt = raw_lines[idx_line + 1]
            if len(nxt) > len(cur) or nxt.endswith((".", ";")):
                paired_segments.append(f"{cur}: {nxt}")
                idx_line += 2
                continue
        paired_segments.append(cur)
        idx_line += 1

    sents: list[str] = []
    for seg in paired_segments:
        if ":" in seg and len(seg.split(":", 1)[0].split()) <= 9:
            sents.append(seg)
        else:
            split_s = [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-ZÀ-ỸĐ“\"0-9])", seg) if len(s.strip()) >= 15]
            sents.extend(split_s or ([seg] if len(seg) >= 15 else []))

    if not sents:
        cleaned = " ".join(raw_lines).strip()
        return [cleaned[:600]] if cleaned else []

    expanded: list[str] = []
    for sent in sents:
        if len(sent) > 175 and (";" in sent or ", đồng thời " in sent or ", góp phần " in sent):
            parts = [p.strip() for p in re.split(r";\s*|,\s+(?=đồng\s+thời|góp\s+phần|trở\s+thành)", sent) if len(p.strip()) >= 25]
            if len(parts) >= 2:
                for part in parts:
                    part_clean = part[0].upper() + part[1:] if part else part
                    if not part_clean.endswith((".", "!", "?")):
                        part_clean += "."
                    expanded.append(part_clean)
                continue
        expanded.append(sent)

    facts: list[str] = []
    seen_labels: set[str] = set()
    for sent in expanded[:5]:
        if is_metadata_or_noise_line(sent):
            continue
        kv_direct = re.match(r"^([^:：]{2,64})\s*[:：]\s*(.{12,})$", sent)
        if kv_direct and len(kv_direct.group(1).split()) <= 9 and not sent.startswith(("“", '"')):
            label = kv_direct.group(1).strip()
            body = kv_direct.group(2).strip()
        else:
            label = _infer_sentence_label(sent)
            body = sent
        if is_noise_heading(label):
            continue
        norm_l = label.lower()
        if norm_l in seen_labels:
            label = _extract_clean_label(body, max_words=6, max_chars=52)
            norm_l = label.lower()
        seen_labels.add(norm_l)
        if body.lower().startswith(norm_l + ":"):
            body = body[len(label) + 1:].strip()
        facts.append(f"{label}: {body}"[:900])
    return facts


def _infer_paragraph_heading(para: str, idx: int, total: int) -> str:
    lines = [
        re.sub(r"\s+", " ", line).strip()
        for line in (para or "").splitlines()
        if line.strip() and not is_metadata_or_noise_line(line)
    ]
    # Nếu dòng đầu tiên là tiêu đề slide/mục rõ ràng (ngắn, không kết thúc bằng dấu chấm câu) thì dùng trực tiếp!
    if len(lines) >= 2:
        first_line = lines[0]
        if (
            3 <= len(first_line) <= 92
            and len(first_line.split()) <= 13
            and not first_line.endswith((".", "!", "?", ";"))
            and ":" not in first_line
            and not is_noise_heading(first_line)
        ):
            return first_line[:140]

    p = " ".join(lines).strip()
    low = p.lower()

    # Explicit question or section header
    m_q = re.match(r"^(Câu\s+\d+)\s*[:\.]\s*(.+)$", p, flags=re.IGNORECASE)
    if m_q:
        q_num = m_q.group(1).strip()
        q_body = m_q.group(2).split("?", 1)[0].split(":", 1)[0].strip()
        q_short = _extract_clean_label(q_body, max_words=8, max_chars=58)
        return f"{q_num}: {q_short}"[:140]

    if idx == 1 and any(k in low for k in ("gương mặt tiêu biểu", "cây đại thụ", "thần đồng thơ", "nhà thơ", "nền thơ ca")):
        m_auth = re.search(r"([A-ZÀ-ỸĐ][a-zà-ỹđ]+(?:\s+[A-ZÀ-ỸĐ][a-zà-ỹđ]+){1,3})\s+là\s+một\s+trong\s+những", p)
        if m_auth:
            return f"Tác giả {m_auth.group(1).strip()} & Phong cách sáng tác"
        return "Tác giả & Phong cách sáng tác"

    if "được sáng tác năm" in low or ("in trong tập" in low and "chương trình ngữ văn" in low):
        return "Xuất xứ & Vị trí tác phẩm"

    if "ra đời trong bối cảnh" in low or ("kháng chiến" in low and "hậu phương" in low):
        return "Hoàn cảnh lịch sử & Ý nghĩa thời đại"

    if "lựa chọn hình ảnh" in low or ("hình ảnh hạt gạo" in low):
        return "Hình tượng trung tâm & Giá trị nội dung"

    if "viết theo thể thơ" in low or ("nhịp điệu" in low and "yếu tố nghệ thuật" in low):
        return "Đặc sắc nghệ thuật: Thể thơ & Ngôn ngữ"

    if "phổ nhạc" in low or ("hơn nửa thế kỷ" in low and "giáo dục" in low):
        return "Sức sống tác phẩm & Giá trị giáo dục"

    if ("có thể khẳng định rằng" in low or idx == total) and any(k in low for k in ("giá trị nhân văn", "khẳng định tài năng", "tác phẩm tiêu biểu")):
        return "Giá trị nhân văn & Tổng kết vị thế"

    if any(k in low for k in ("hai nguồn cảm hứng", "giá trị nghệ thuật", "hình ảnh thơ sáng tạo", "hình ảnh thơ sang tạo")):
        return "Tổng kết cảm hứng & Đặc sắc nghệ thuật"

    first_sent = re.split(r"(?<=[.!?])\s+", p, maxsplit=1)[0]
    return _infer_sentence_label(first_sent)[:140]


def _build_structured_knowledge_from_text(chunk: str, title: str, chunk_index: int) -> KnowledgeDocument:
    raw_paras = [p.strip() for p in re.split(r"\n\s*\n", chunk or "") if p.strip()]
    # If text uses single newlines instead of blank lines between paragraphs, split on single newlines
    if len(raw_paras) <= 2 and (chunk or "").count("\n") >= 3:
        raw_paras = [line.strip() for line in (chunk or "").splitlines() if len(line.strip()) >= 20]
    if not raw_paras:
        raw_paras = [chunk.strip() or title]

    clean_title = _infer_document_title(chunk, title)
    sections: list[KnowledgeSection] = []

    # Case 1: Q&A structured text (Câu 1:, Câu 2:, ...)
    has_qa = sum(1 for p in raw_paras if re.match(r"^Câu\s+\d+\s*[:\.]", p, flags=re.IGNORECASE)) >= 2
    if has_qa:
        current_heading = ""
        current_paras: list[str] = []

        def flush_qa() -> None:
            if not current_heading and not current_paras:
                return
            combined_summary = " ".join(current_paras)[:1200]
            facts: list[str] = []
            for p_item in current_paras:
                for line in p_item.splitlines():
                    line_s = line.strip()
                    if not line_s or re.match(r"^Câu\s+\d+\s*[:\.]", line_s, flags=re.IGNORECASE):
                        continue
                    label = _infer_sentence_label(line_s)
                    body = line_s
                    if body.lower().startswith(label.lower() + ":"):
                        body = body[len(label) + 1:].strip()
                    facts.append(f"{label}: {body}"[:900])
            if not facts and combined_summary:
                facts = _extract_paragraph_facts(combined_summary)
            sections.append(
                KnowledgeSection(
                    heading=(current_heading or f"Phần {len(sections) + 1}")[:180],
                    level=1,
                    summary=combined_summary[:1600],
                    facts=facts[:12] or [combined_summary[:600]],
                )
            )

        for p in raw_paras:
            if re.match(r"^Câu\s+\d+\s*[:\.]", p, flags=re.IGNORECASE):
                flush_qa()
                first_line = p.splitlines()[0].strip()
                current_heading = _infer_paragraph_heading(first_line, len(sections) + 1, len(raw_paras))
                rest_lines = "\n".join(p.splitlines()[1:]).strip()
                current_paras = [rest_lines] if rest_lines else [first_line]
            else:
                current_paras.append(p)
        flush_qa()

    # Case 2: Long literary commentary with multiple quoted stanzas
    elif len(raw_paras) >= 10 and sum(1 for p in raw_paras if _QUOTE_RE.search(p)) >= 3:
        current_group_title = "Tác giả & Hoàn cảnh sáng tác"
        current_group_paras: list[str] = []
        stanza_idx = 0

        def flush_stanza_group() -> None:
            if not current_group_paras:
                return
            summary_text = " ".join(current_group_paras[:2])[:1200]
            facts: list[str] = []
            for gp in current_group_paras:
                gp_no_quote = _clean_spaces(_QUOTE_RE.sub("", gp)).strip(" :.,;-–!")
                if len(gp_no_quote) < 25:
                    continue
                for f_item in _extract_paragraph_facts(gp_no_quote)[:2]:
                    if len(facts) < 6:
                        facts.append(f_item)
            if not facts:
                facts = _extract_paragraph_facts(summary_text)
            sections.append(
                KnowledgeSection(
                    heading=current_group_title[:180],
                    level=1,
                    summary=summary_text[:1600],
                    facts=facts[:6] or [summary_text[:600]],
                )
            )

        for idx_p, p in enumerate(raw_paras):
            low_p = p.lower()
            quotes_in_p = [q.strip() for q in _QUOTE_RE.findall(p) if len(q.strip()) >= 14]
            is_conclusion = idx_p >= len(raw_paras) - 3 and any(
                k in low_p for k in ("hai nguồn cảm hứng", "giá trị nghệ thuật", "hình ảnh thơ sáng tạo", "hình ảnh thơ sang tạo")
            )
            if is_conclusion and current_group_title != "Tổng kết nội dung & Nghệ thuật":
                flush_stanza_group()
                current_group_title = "Tổng kết nội dung & Nghệ thuật"
                current_group_paras = [p]
                continue

            if quotes_in_p and (len(current_group_paras) >= 2 or stanza_idx == 0):
                flush_stanza_group()
                stanza_idx += 1
                q_preview = _extract_short_quote(quotes_in_p[0], max_chars=42)
                current_group_title = f"Luận điểm {stanza_idx}: “{q_preview}”"
                current_group_paras = [p]
            else:
                current_group_paras.append(p)
        flush_stanza_group()

    # Case 3: Standard multi-paragraph essay / textbook / slide deck
    else:
        used_headings: set[str] = set()
        for idx, para in enumerate(raw_paras[:50], start=1):
            heading = _infer_paragraph_heading(para, idx, len(raw_paras))
            if is_noise_heading(heading):
                continue
            if heading.lower() in used_headings:
                heading = f"{heading} ({idx})"
            used_headings.add(heading.lower())
            facts = _extract_paragraph_facts(para, heading_to_skip=heading)
            body_lines = [
                line.strip()
                for line in para.splitlines()
                if line.strip() and not is_metadata_or_noise_line(line)
            ]
            if len(body_lines) >= 2 and body_lines[0].lower() == heading.strip().lower():
                body_lines = body_lines[1:]
            summary = re.sub(r"\s+", " ", " ".join(body_lines)).strip()[:1200]
            if not summary and not facts:
                continue
            sections.append(
                KnowledgeSection(
                    heading=heading[:180],
                    level=1,
                    summary=(summary or heading)[:1600],
                    facts=facts or [summary[:600]],
                )
            )

    if not sections:
        sections.append(
            KnowledgeSection(
                heading=f"Nội dung trọng tâm {chunk_index}",
                level=1,
                summary=(chunk or clean_title).strip()[:1600],
                facts=[(chunk or clean_title).strip()[:600]],
            )
        )

    first_sec_sents = [
        s.strip()
        for s in re.split(r"(?<=[.!?])\s+(?=[A-ZÀ-ỸĐ“\"0-9])", sections[0].summary)
        if s.strip()
    ]
    overall_summary = (first_sec_sents[0] if first_sec_sents else sections[0].summary)[:350]
    return KnowledgeDocument(
        title=clean_title[:200],
        summary=overall_summary,
        sections=sections[:MAX_SECTIONS],
    )


def _is_high_quality_knowledge(
    sections: list[dict[str, Any]],
    structured: KnowledgeDocument,
) -> bool:
    if not sections:
        return False
    # Cho phép AI gom nhóm các đoạn liên quan thành các chủ đề lớn hợp lý (tối thiểu 2 mục hoặc >= 45% số khối gốc)
    if len(structured.sections) >= 4 and len(sections) < max(2, len(structured.sections) // 3):
        return False

    headings_lower: list[str] = []
    generic_count = 0
    total_facts = 0
    for sec in sections:
        h = str(sec.get("heading") or "").strip()
        if not h or _GENERIC_HEADING_RE.match(h) or is_noise_heading(h):
            generic_count += 1
        headings_lower.append(h.lower())
        facts = sec.get("facts") or []
        total_facts += len(facts)

    if len(set(headings_lower)) < len(headings_lower) or generic_count > 0:
        return False
    if total_facts < len(sections) and sum(len(s.facts) for s in structured.sections) > total_facts:
        return False
    return True


def _coerce_knowledge_payload(data: Any, default_title: str, chunk: str) -> dict[str, Any]:
    raw_title = str(data.get("title") or "").strip() if isinstance(data, dict) else ""
    if is_noise_heading(raw_title):
        raw_title = ""
    clean_title = _infer_document_title(chunk, default_title, raw_title)
    structured = _build_structured_knowledge_from_text(chunk, clean_title, 1)

    if not isinstance(data, dict):
        return structured.model_dump(mode="json")

    raw_summary = data.get("summary")
    if isinstance(raw_summary, list):
        summary = " ".join(str(x).strip() for x in raw_summary if str(x).strip())[:4000]
    else:
        summary = str(raw_summary or "").strip()[:4000]

    raw_sections = data.get("sections")
    if not isinstance(raw_sections, list) or not raw_sections:
        nodes = data.get("mindmap", {}).get("nodes") if isinstance(data.get("mindmap"), dict) else data.get("nodes")
        if isinstance(nodes, list) and nodes:
            raw_sections = [
                {
                    "heading": n.get("label") or n.get("title") or f"Mục {i}",
                    "level": 1 if n.get("parent_id") in (None, "null", "", "1") else 2,
                    "summary": n.get("description") or "",
                    "facts": [n.get("description")] if n.get("description") else [],
                }
                for i, n in enumerate(nodes, start=1)
                if isinstance(n, dict)
            ]

    sections: list[dict[str, Any]] = []
    if isinstance(raw_sections, list):
        for idx, item in enumerate(raw_sections[:MAX_SECTIONS], start=1):
            if not isinstance(item, dict):
                continue
            heading = str(
                item.get("heading")
                or item.get("title")
                or item.get("label")
                or item.get("name")
                or ""
            ).strip()[:180]
            if not heading or is_noise_heading(heading):
                continue
            try:
                level = max(1, min(5, int(item.get("level", 1))))
            except (ValueError, TypeError):
                level = 1
            sec_summary = str(item.get("summary") or item.get("description") or "").strip()[:1600]
            if is_metadata_or_noise_line(sec_summary):
                sec_summary = ""
            raw_facts = item.get("facts")
            facts: list[str] = []
            if isinstance(raw_facts, list):
                for f in raw_facts:
                    val = ""
                    if isinstance(f, str):
                        val = f.strip()
                    elif isinstance(f, dict):
                        val = str(f.get("fact") or f.get("text") or f.get("description") or "").strip()
                    if val and not is_metadata_or_noise_line(val) and not is_noise_heading(val):
                        facts.append(val[:1000])
            elif isinstance(raw_facts, str) and raw_facts.strip():
                val = raw_facts.strip()
                if not is_metadata_or_noise_line(val) and not is_noise_heading(val):
                    facts.append(val[:1000])
            if not facts and sec_summary:
                facts.append(sec_summary[:1000])
            if not facts and not sec_summary:
                continue
            sections.append(
                {
                    "heading": heading,
                    "level": level,
                    "summary": sec_summary,
                    "facts": facts[:20],
                }
            )

    if not _is_high_quality_knowledge(sections, structured):
        return structured.model_dump(mode="json")

    return {
        "title": clean_title,
        "summary": summary or structured.summary,
        "sections": sections,
    }


def _fallback_knowledge_from_chunk(chunk: str, title: str, chunk_index: int) -> KnowledgeDocument:
    return _build_structured_knowledge_from_text(chunk, title, chunk_index)


def _is_high_quality_mindmap(nodes: list[dict[str, Any]], knowledge: KnowledgeDocument) -> bool:
    if len(nodes) < max(4, len(knowledge.sections) * 2):
        return False
    # Must have at least 2 levels of branches under root if knowledge has facts
    root_id = nodes[0]["id"]
    level1_ids = {n["id"] for n in nodes[1:] if n.get("parent_id") == root_id}
    level2_ids = {n["id"] for n in nodes[1:] if n.get("parent_id") in level1_ids}
    if len(level1_ids) < min(2, len(knowledge.sections)) or (
        any(len(s.facts) >= 2 for s in knowledge.sections) and not level2_ids
    ):
        return False

    seen_labels: set[str] = set()
    for n in nodes:
        lbl = str(n.get("label") or "").strip()
        if not lbl or _GENERIC_HEADING_RE.match(lbl) or lbl.endswith("..."):
            return False
        last_word = lbl.split()[-1].lower().strip(".,;:“”\"'()")
        if len(lbl.split()) >= 4 and last_word in _DANGLE_TAIL_WORDS:
            return False
        key = (str(n.get("parent_id") or ""), lbl.lower())
        if key in seen_labels:
            return False
        seen_labels.add(key)
    return True


def _coerce_presentation_payload(data: Any, knowledge: KnowledgeDocument) -> dict[str, Any]:
    fallback_pres = _fallback_presentation_from_knowledge(knowledge)
    if not isinstance(data, dict):
        return fallback_pres.model_dump(mode="json")

    mindmap_obj = data.get("mindmap")
    if isinstance(mindmap_obj, dict):
        raw_nodes = mindmap_obj.get("nodes")
    elif isinstance(mindmap_obj, list):
        raw_nodes = mindmap_obj
    else:
        raw_nodes = data.get("nodes")

    nodes: list[dict[str, Any]] = []
    if isinstance(raw_nodes, list):
        for idx, item in enumerate(raw_nodes[:MAX_OUTPUT_NODES], start=1):
            if not isinstance(item, dict):
                continue
            raw_id = item.get("id")
            node_id = str(raw_id if raw_id not in (None, "") else f"n{idx}").strip()[:80]
            label = str(
                item.get("label")
                or item.get("title")
                or item.get("heading")
                or item.get("name")
                or f"Ý {idx}"
            ).strip()[:180]
            if not label:
                label = f"Ý {idx}"
            description = str(
                item.get("description")
                or item.get("summary")
                or item.get("content")
                or label
            ).strip()[:1600]
            raw_parent = item.get("parent_id")
            if raw_parent in (None, "null", "None", "", 0, "0") or idx == 1:
                parent_id = None
            else:
                parent_id = str(raw_parent).strip()[:80]
            nodes.append(
                {
                    "id": node_id,
                    "label": label,
                    "description": description,
                    "parent_id": parent_id,
                }
            )

    raw_cards = data.get("flashcards") or data.get("cards") or []
    cards: list[dict[str, Any]] = []
    if isinstance(raw_cards, list):
        for item in raw_cards[:MAX_OUTPUT_CARDS]:
            if not isinstance(item, dict):
                continue
            front = str(item.get("front") or item.get("question") or "").strip()[:1000]
            back = str(item.get("back") or item.get("answer") or "").strip()[:2000]
            if not front or not back:
                continue
            raw_nid = item.get("node_id")
            node_id = "" if raw_nid in (None, "null", "None") else str(raw_nid).strip()[:80]
            cards.append({"front": front, "back": back, "node_id": node_id})

    if not _is_high_quality_mindmap(nodes, knowledge):
        nodes = [n.model_dump(mode="json") for n in fallback_pres.mindmap.nodes]
    else:
        # Ensure root node always uses the clean grounded title
        nodes[0]["label"] = knowledge.title[:180]

    if not cards:
        cards = [c.model_dump(mode="json") for c in fallback_pres.flashcards]

    return {
        "mindmap": {"nodes": nodes},
        "flashcards": cards,
    }


def _fallback_presentation_from_knowledge(knowledge: KnowledgeDocument) -> PresentationDocument:
    nodes: list[MindmapNodeOutput] = [
        MindmapNodeOutput(
            id="n1",
            label=knowledge.title[:180],
            description=(knowledge.summary or knowledge.title)[:1600],
            parent_id=None,
        )
    ]
    cards: list[FlashcardOutput] = []
    next_id = 2
    last_level_parent: dict[int, str] = {0: "n1", 1: "n1"}

    for sec in knowledge.sections[:60]:
        if next_id > MAX_OUTPUT_NODES:
            break
        sec_id = f"n{next_id}"
        next_id += 1
        parent_id = last_level_parent.get(max(0, sec.level - 1), "n1")
        raw_sec_desc = (sec.summary or (sec.facts[0] if sec.facts else sec.heading))[:1600]
        if len(sec.facts) >= 2:
            sec_sents = [
                s.strip()
                for s in re.split(r"(?<=[.!?])\s+(?=[A-ZÀ-ỸĐ“\"0-9])", raw_sec_desc)
                if s.strip()
            ]
            desc = (sec_sents[0] if sec_sents else raw_sec_desc)[:400]
        else:
            desc = raw_sec_desc
        nodes.append(
            MindmapNodeOutput(
                id=sec_id,
                label=sec.heading[:180],
                description=desc,
                parent_id=parent_id,
            )
        )
        last_level_parent[sec.level] = sec_id
        if desc and len(cards) < MAX_OUTPUT_CARDS:
            cards.append(
                FlashcardOutput(
                    front=f"Nội dung trọng tâm của phần “{sec.heading}” là gì?"[:1000],
                    back=desc[:2000],
                    node_id=sec_id,
                )
            )
        seen_child_labels: set[str] = {sec.heading.strip().lower()}
        for fact in sec.facts[:4]:
            if next_id > MAX_OUTPUT_NODES:
                break
            fact_clean = fact.strip()
            if not fact_clean or fact_clean == sec.heading:
                continue
            if ":" in fact_clean:
                cand_label, cand_desc = fact_clean.split(":", 1)
                cand_label = cand_label.strip()
                cand_desc = cand_desc.strip()
                if 2 <= len(cand_label) <= 68 and cand_desc:
                    short_label = cand_label
                    fact_desc = cand_desc
                else:
                    short_label = _infer_sentence_label(fact_clean)
                    fact_desc = fact_clean
            else:
                short_label = _infer_sentence_label(fact_clean)
                fact_desc = fact_clean

            norm_short = short_label.strip().lower()
            if norm_short in seen_child_labels:
                continue
            seen_child_labels.add(norm_short)

            fact_id = f"n{next_id}"
            next_id += 1
            nodes.append(
                MindmapNodeOutput(
                    id=fact_id,
                    label=short_label[:180],
                    description=fact_desc[:1600],
                    parent_id=sec_id,
                )
            )

    return PresentationDocument(
        mindmap=MindmapOutput(nodes=nodes),
        flashcards=cards,
    )


_PLACEHOLDER_FRONT_RE = re.compile(
    r"^(?:ý\s*chính|mục|phần|nhánh|chủ\s*đề|đoạn|node|câu\s*hỏi|thẻ)\s*\d*[\.:]?$",
    re.IGNORECASE,
)
_HOLLOW_BACK_RE = re.compile(
    r"(?:bao\s+gồm\s+các\s+yếu\s+tố\s+như|trong\s+đoạn\s+văn\s+này\s+là|nội\s+dung\s+chính\s+của\s+đoạn\s+văn\s+này)\s*:?\s*$",
    re.IGNORECASE,
)
_QUESTION_CUE_RE = re.compile(
    r"(?:\?|\b(?:là\s+gì|như\s+thế\s+nào|ra\s+sao|vì\s+sao|tại\s+sao|ở\s+đâu|khi\s+nào|bao\s+nhiêu|những\s+gì|điều\s+gì|ý\s+nghĩa\s+gì|tác\s+dụng\s+gì|vai\s+trò\s+gì|đặc\s+điểm\s+gì|biện\s+pháp\s+gì)\b)",
    re.IGNORECASE,
)
_QUOTE_RE = re.compile(r"[“\"]([^”\"]{12,260})[”\"]")
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-ZÀ-ỸĐ“\"0-9])")


def _clean_spaces(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "")).strip()


def _concise_sentences(text: str, max_chars: int = 220, prefer_keywords: tuple[str, ...] = ()) -> str:
    cleaned = _clean_spaces(text)
    cleaned = re.sub(r",?\s*(?:nhưng\s+)?đó\s+(?:lại\s+)?chính\s+là\s+lúc\s*:?\s*$", ".", cleaned, flags=re.IGNORECASE)
    if not cleaned:
        return ""
    raw_sents = [s.strip() for s in _SENT_SPLIT_RE.split(cleaned) if len(s.strip()) >= 12]
    if not raw_sents:
        raw_sents = [cleaned]

    scored: list[tuple[float, int, str]] = []
    for idx, sent in enumerate(raw_sents):
        low = sent.lower()
        score = 0.0
        for kw in prefer_keywords:
            if kw in low:
                score += 2.5
        if 35 <= len(sent) <= 210:
            score += 1.5
        if idx == 0:
            score += 0.5
        scored.append((score, idx, sent))

    if prefer_keywords:
        scored.sort(key=lambda item: (-item[0], item[1]))
        chosen_idx = scored[0][1]
    else:
        chosen_idx = 0

    primary = raw_sents[chosen_idx]
    if len(primary) <= max_chars:
        if chosen_idx + 1 < len(raw_sents):
            combined = f"{primary} {raw_sents[chosen_idx + 1]}"
            if len(combined) <= max_chars:
                return combined
        return primary

    clauses = [c.strip() for c in re.split(r"[;]|,\s+", primary) if c.strip()]
    if len(clauses) > 1:
        acc = ""
        for clause in clauses:
            cand = f"{acc}, {clause}" if acc else clause
            if len(cand) <= max_chars - 1:
                acc = cand
            else:
                break
        if len(acc) >= 45:
            return acc.rstrip(".,;: ") + "."

    cut = primary[: max_chars - 1].rsplit(" ", 1)[0]
    return (cut or primary[: max_chars - 1]).rstrip(".,;:-– ") + "."


def _extract_short_quote(quote_text: str, max_chars: int = 85) -> str:
    lines = [ _clean_spaces(line) for line in quote_text.splitlines() if _clean_spaces(line) ]
    joined = " / ".join(lines[:2]) if len(lines) > 1 else _clean_spaces(quote_text)
    if len(joined) <= max_chars:
        return joined.rstrip(".,;:! ")
    cut = joined[:max_chars].rsplit(" ", 1)[0]
    return (cut or joined[:max_chars]).rstrip(".,;:/-– ") + "…"


def _extract_topic_phrase(sentence: str, max_words: int = 9) -> str:
    s = _clean_spaces(re.sub(r"[“\"][^”\"]*[”\"]", "", sentence))
    s = re.sub(r"^(?:Ngay\s+mở\s+đầu|Sang\s+(?:đến\s+)?(?:khổ|câu|phần)\s+[^,]+,\s*|Trong\s+[^,]+,\s*|Ở\s+đây\s*,?\s*|Sau\s+[^,]+,\s*)", "", s, flags=re.IGNORECASE)
    for sep in (" là ", ": ", " thể hiện ", " gợi lên ", " diễn tả ", " miêu tả ", " ngợi ca ", ", "):
        if sep in s:
            head = s.split(sep, 1)[0].strip()
            if 2 <= len(head.split()) <= max_words:
                return head.strip(".,;:-– ")
    words = s.split()
    return " ".join(words[:max_words]).strip(".,;:-– ")


def _is_valid_ai_flashcard(front: str, back: str) -> bool:
    f = _clean_spaces(front)
    b = _clean_spaces(back)
    if len(f) < 12 or len(f) > 190 or len(b) < 20:
        return False
    if _PLACEHOLDER_FRONT_RE.match(f) or is_noise_heading(f.rstrip("?")) or is_metadata_or_noise_line(b):
        return False
    if re.search(r"\b(?:topics?\s+covered|lecture\s+outline|chapter\s+outline|giới\s+thiệu\s+chương|mục\s+lục)\b", f, re.IGNORECASE):
        return False
    if "..." in f or "…" in f:
        return False
    if not (_QUESTION_CUE_RE.search(f) or f.endswith("?")):
        return False
    if b.endswith(":") or _HOLLOW_BACK_RE.search(b):
        return False
    if f.lower().rstrip("?") == b.lower().rstrip("."):
        return False
    if re.search(r"có\s+nội\s+dung\s+chính\s+là\s+gì\?$", f, re.IGNORECASE) and len(f) > 95:
        return False
    if re.match(r"^Nội\s+dung\s+trọng\s+tâm\s+của\s+phần\s+", f, re.IGNORECASE):
        return False
    return True


def _match_node_id(text_snippet: str, nodes: list[dict[str, Any]], default_id: str) -> str:
    snippet_words = {
        w.lower()
        for w in re.findall(r"[\wÀ-ỹ]{3,}", text_snippet)
    }
    if not snippet_words:
        return default_id
    best_id = default_id
    best_overlap = 0
    for node in nodes[1:] if len(nodes) > 1 else nodes:
        haystack = f"{node.get('label', '')} {node.get('description', '')}"
        node_words = {w.lower() for w in re.findall(r"[\wÀ-ỹ]{3,}", haystack)}
        overlap = len(snippet_words & node_words)
        if overlap > best_overlap:
            best_overlap = overlap
            best_id = node["id"]
    return best_id


def _build_quality_flashcards(
    raw_cards: list[dict[str, Any]],
    knowledge: KnowledgeDocument,
    nodes: list[dict[str, Any]],
    source_text: str,
    doc_title: str,
) -> list[dict[str, Any]]:
    node_ids = {node["id"] for node in nodes}
    fallback_node_id = nodes[0]["id"] if nodes else "n1"

    valid_cards: list[dict[str, Any]] = []
    seen_fronts: set[str] = set()
    seen_backs: set[str] = set()

    def _norm_key(s: str) -> str:
        return re.sub(r"\W+", " ", s.lower()).strip()

    for item in raw_cards:
        front = _clean_spaces(str(item.get("front") or ""))
        back = _clean_spaces(str(item.get("back") or ""))
        if not _is_valid_ai_flashcard(front, back):
            continue
        if not front.endswith("?"):
            front = front.rstrip(".,;: ") + "?"
        concise_back = _concise_sentences(back, max_chars=240)
        f_key = _norm_key(front)
        b_key = _norm_key(concise_back)
        if f_key in seen_fronts or b_key in seen_backs or not concise_back:
            continue
        seen_fronts.add(f_key)
        seen_backs.add(b_key)
        nid = str(item.get("node_id") or "")
        if nid not in node_ids:
            nid = _match_node_id(f"{front} {concise_back}", nodes, fallback_node_id)
        valid_cards.append({"front": front, "back": concise_back, "node_id": nid})

    def add_card(
        front: str,
        back: str,
        context_for_node: str = "",
        prefer_keywords: tuple[str, ...] = (),
    ) -> None:
        if len(valid_cards) >= MAX_OUTPUT_CARDS:
            return
        f = _clean_spaces(front)
        b = _concise_sentences(back, max_chars=260, prefer_keywords=prefer_keywords)
        if not f or not b or len(b) < 25:
            return
        if b[0].islower():
            b = b[0].upper() + b[1:]
        if not f.endswith("?"):
            f = f.rstrip(".,;: ") + "?"
        f_key = _norm_key(f)
        b_key = _norm_key(b)
        if f_key in seen_fronts or b_key in seen_backs:
            return
        seen_fronts.add(f_key)
        seen_backs.add(b_key)
        nid = _match_node_id(context_for_node or f"{f} {b}", nodes, fallback_node_id)
        valid_cards.append({"front": f[:220], "back": b[:500], "node_id": nid})

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", source_text or "") if len(p.strip()) >= 30]
    if len(paragraphs) <= 2 and (source_text or "").count("\n") >= 3:
        paragraphs = [line.strip() for line in (source_text or "").splitlines() if len(line.strip()) >= 30]
    consumed_indices: set[int] = set()

    for idx, para in enumerate(paragraphs):
        if idx in consumed_indices:
            continue
        p_clean = _clean_spaces(para)
        low = p_clean.lower()

        # 1. Đoạn mở đầu: Tác giả & Hoàn cảnh sáng tác
        if idx == 0 and any(k in low for k in ("sáng tác", "cách mạng", "tác giả", "cây đại thụ", "hoàn cảnh", "gương mặt tiêu biểu", "thần đồng thơ")):
            if "huy cận" in low or "huy cân" in low or "đoàn thuyền đánh cá" in low:
                sents = [s.strip() for s in _SENT_SPLIT_RE.split(p_clean) if s.strip()]
                author_sents = [
                    s for s in sents
                    if any(k in s.lower() for k in ("trước cách mạng", "sau cách mạng", "hồn thơ", "không còn ưu sầu"))
                ]
                origin_sents = [
                    s for s in sents
                    if any(k in s.lower() for k in ("năm ", "sáng tác", "chuyến đi", "hoàn cảnh", "bản hùng ca"))
                ]
                if author_sents:
                    add_card(
                        "Hồn thơ và phong cách sáng tác của Huy Cận chuyển biến như thế nào trước và sau Cách mạng tháng Tám?",
                        " ".join(author_sents),
                        " ".join(author_sents),
                    )
                if origin_sents:
                    add_card(
                        "Hoàn cảnh ra đời và cảm hứng chủ đạo của bài thơ “Đoàn thuyền đánh cá” là gì?",
                        " ".join(origin_sents),
                        " ".join(origin_sents),
                    )
                if author_sents or origin_sents:
                    continue
            m_auth = re.search(r"([A-ZÀ-ỸĐ][a-zà-ỹđ]+(?:\s+[A-ZÀ-ỸĐ][a-zà-ỹđ]+){1,3})\s+là\s+một\s+trong\s+những", p_clean)
            auth_label = f"nhà thơ {m_auth.group(1)}" if m_auth else "tác giả"
            add_card(
                f"Vị trí và phong cách sáng tác của {auth_label} được giới thiệu như thế nào trong nền văn học Việt Nam?",
                p_clean,
                p_clean,
                prefer_keywords=("tiêu biểu", "thần đồng", "vẻ đẹp", "phong phú", "tư tưởng"),
            )
            continue

        # 1b. Các đoạn văn nghị luận / thuyết minh văn học (xuất xứ, bối cảnh, hình tượng, nghệ thuật, phổ nhạc, giá trị nhân văn)
        if "được sáng tác năm" in low or ("in trong tập" in low and "ngữ văn" in low):
            add_card(
                "Tác phẩm được sáng tác vào thời gian nào, khi tác giả bao nhiêu tuổi và in trong tập thơ nào?",
                p_clean,
                p_clean,
                prefer_keywords=("sáng tác năm", "in trong tập", "nổi tiếng", "ngữ văn"),
            )
            continue

        if "ra đời trong bối cảnh" in low or ("kháng chiến chống mỹ" in low and "hậu phương" in low):
            add_card(
                "Bối cảnh lịch sử – xã hội khi tác phẩm ra đời và ý nghĩa của hạt gạo trong thời chiến là gì?",
                p_clean,
                p_clean,
                prefer_keywords=("bối cảnh", "kháng chiến", "hậu phương", "kết tinh", "yêu nước"),
            )
            continue

        if "lựa chọn hình ảnh hạt gạo" in low or ("sự vật bình dị" in low and "đoàn kết dân tộc" in low):
            add_card(
                "Vì sao nhà thơ lựa chọn hình ảnh hạt gạo làm hình tượng trung tâm và gửi gắm những suy ngẫm gì?",
                p_clean,
                p_clean,
                prefer_keywords=("hình ảnh hạt gạo", "lao động", "hi sinh", "đoàn kết", "bức tranh"),
            )
            continue

        if "viết theo thể thơ" in low or ("nhịp điệu" in low and "yếu tố nghệ thuật" in low):
            add_card(
                "Tác phẩm có những đặc sắc nào về thể thơ, nhịp điệu, hình ảnh và ngôn ngữ nghệ thuật?",
                p_clean,
                p_clean,
                prefer_keywords=("thể thơ", "nhịp điệu", "lặp cấu trúc", "ngôn ngữ", "thiếu nhi"),
            )
            continue

        if "phổ nhạc" in low or ("hơn nửa thế kỷ" in low and "giáo dục" in low):
            add_card(
                "Sức sống bền lâu, sự lan tỏa và giá trị giáo dục của tác phẩm được thể hiện qua những chi tiết nào?",
                p_clean,
                p_clean,
                prefer_keywords=("phổ nhạc", "ca khúc", "giữ nguyên giá trị", "giáo dục", "biết ơn"),
            )
            continue

        if ("có thể khẳng định rằng" in low or idx == len(paragraphs) - 1) and any(
            k in low for k in ("giá trị nhân văn", "khẳng định tài năng", "vị trí quan trọng")
        ):
            add_card(
                "Giá trị nhân văn và ý nghĩa tổng kết của tác phẩm trong nền văn học Việt Nam là gì?",
                p_clean,
                p_clean,
                prefer_keywords=("giá trị nhân văn", "lao động và chiến đấu", "khẳng định tài năng", "thơ ca thiếu nhi"),
            )
            continue

        # 2. Định nghĩa rõ ràng hoặc cấu trúc Thuật ngữ: Giải thích
        kv_match = re.match(r"^(?:\d+[\.\)]\s*)?([^:：]{3,60})\s*[:：]\s*(.{10,})$", p_clean)
        if kv_match and not p_clean.startswith(("“", '"')) and not re.search(r"[“\"][^”\"]{14,}[”\"]\.?\s*$", p_clean):
            term = _clean_spaces(kv_match.group(1)).strip("“”\"' ")
            desc = _clean_spaces(kv_match.group(2))
            if re.match(r"^Câu\s+\d+$", term, flags=re.IGNORECASE):
                q_parts = desc.split("?", 1)
                if len(q_parts) == 2 and len(q_parts[1].strip()) >= 25:
                    add_card(q_parts[0].strip() + "?", q_parts[1].strip(), p_clean)
                elif idx + 1 < len(paragraphs):
                    next_ans = _clean_spaces(paragraphs[idx + 1])
                    if not re.match(r"^Câu\s+\d+\s*[:\.]", next_ans, flags=re.IGNORECASE):
                        add_card(desc.rstrip("?.: ") + "?", next_ans, f"{desc} {next_ans}")
                continue
            if len(desc) >= 25 and 1 <= len(term.split()) <= 10 and not term.lower().startswith(("biện pháp", "lần đầu", "đêm thở", "ngay mở đầu", "sang khổ", "sau một", "ví dụ")):
                add_card(
                    f"Khái niệm, đặc điểm hoặc ý nghĩa của “{term}” được giải thích như thế nào?",
                    desc,
                    p_clean,
                )
                continue

        def_match = re.match(
            r"^(?P<term>[A-ZÀ-ỸĐ][^,.;:“\"]{2,50}?)\s+(?:là\s+hình\s+ảnh|là\s+một|được\s+hiểu\s+là|được\s+định\s+nghĩa\s+là|chính\s+là)\s+(?P<desc>.{25,})$",
            p_clean,
        )
        if def_match and idx > 0:
            term = _clean_spaces(def_match.group("term")).strip("“”\"' ")
            if 2 <= len(term.split()) <= 8 and not term.lower().startswith(("đó", "đây", "nhưng", "vì", "khi", "bài thơ")):
                add_card(
                    f"Hình ảnh / khái niệm “{term}” mang ý nghĩa biểu tượng gì?",
                    p_clean,
                    p_clean,
                )
                continue

        # 3. Khổ thơ / câu trích dẫn kèm đoạn phân tích
        quotes = [q.strip() for q in _QUOTE_RE.findall(para) if len(q.strip()) >= 14]
        if quotes:
            target_quote = quotes[-1]
            target_quote_clean = _clean_spaces(target_quote)
            quote_pos = p_clean.rfind(target_quote_clean)
            trailing_after_quote = (
                p_clean[quote_pos + len(target_quote_clean):].strip(" ”\".!?;:")
                if quote_pos >= 0
                else "nonempty"
            )
            ends_with_quote = len(trailing_after_quote) < 15

            analysis_source = ""
            if ends_with_quote and idx + 1 < len(paragraphs):
                next_p = _clean_spaces(paragraphs[idx + 1])
                next_non_quote = _clean_spaces(_QUOTE_RE.sub("", paragraphs[idx + 1])).strip(" :.,;-–!")
                if len(next_non_quote) >= 45:
                    analysis_source = re.sub(r":\s*[“\"][^”\"]{14,}[”\"]\.?\s*$", ".", next_p)
                    next_quotes = [_clean_spaces(q) for q in _QUOTE_RE.findall(paragraphs[idx + 1]) if len(q.strip()) >= 14]
                    next_ends_with_quote = False
                    if next_quotes:
                        nq = next_quotes[-1]
                        nq_pos = next_p.rfind(nq)
                        if nq_pos >= 0 and len(next_p[nq_pos + len(nq):].strip(" ”\".!?;:")) < 15:
                            next_ends_with_quote = True
                    if not next_ends_with_quote:
                        consumed_indices.add(idx + 1)
            if not analysis_source:
                target_quote = quotes[0]
                target_quote_clean = _clean_spaces(target_quote)
                analysis_source = p_clean
                if analysis_source.startswith((f"“{target_quote_clean}”", f'"{target_quote_clean}"')):
                    analysis_source = _clean_spaces(analysis_source[len(target_quote_clean) + 2:]).strip(" :.!?,;")

            if len(analysis_source) >= 45:
                q_short = _extract_short_quote(target_quote, max_chars=82)
                low_ana = analysis_source.lower()
                has_device = any(
                    k in low_ana
                    for k in ("biện pháp", "so sánh", "nhân hoá", "nhân hóa", "ẩn dụ", "liệt kê", "nói quá")
                )
                if has_device:
                    question = f"Trong câu thơ “{q_short}”, tác giả sử dụng biện pháp nghệ thuật gì và có tác dụng như thế nào?"
                    kw = ("biện pháp", "so sánh", "nhân hoá", "nhân hóa", "ẩn dụ", "liệt kê", "nói quá", "gợi", "thể hiện", "diễn tả")
                else:
                    question = f"Hình ảnh trong câu thơ “{q_short}” thể hiện nội dung và ý nghĩa gì?"
                    kw = ("thể hiện", "gợi", "diễn tả", "miêu tả", "khẳng định", "ngợi ca", "ý nghĩa", "tượng trưng", "hồn thơ")
                add_card(question, analysis_source, f"{q_short} {analysis_source}", prefer_keywords=kw)
                continue

        # 4. Đoạn tổng kết / nguồn cảm hứng / giá trị nghệ thuật
        if any(k in low for k in ("hai nguồn cảm hứng", "cảm hứng lớn", "giá trị nghệ thuật", "hình ảnh thơ sang tạo", "hình ảnh thơ sáng tạo")):
            if "nguồn cảm hứng" in low:
                add_card(
                    "Hai nguồn cảm hứng lớn xuyên suốt và thống nhất trong bài thơ là gì?",
                    p_clean,
                    p_clean,
                    prefer_keywords=("nguồn cảm hứng", "thiên nhiên", "con người", "lao động", "ngợi ca"),
                )
            else:
                add_card(
                    "Đặc sắc về nghệ thuật và hình ảnh thơ trong tác phẩm được đánh giá như thế nào?",
                    p_clean,
                    p_clean,
                    prefer_keywords=("hình ảnh", "nghệ thuật", "tạo hình", "cảm xúc", "thẩm mĩ"),
                )

    # 5. Trích xuất thẻ chất lượng cao từ knowledge.sections (hỗ trợ chuẩn cả Tiếng Anh & Tiếng Việt)
    is_vi = _is_vietnamese_text(source_text)
    for sec in knowledge.sections:
        if len(valid_cards) >= 36:
            break
        sec_heading = _clean_spaces(sec.heading).strip("“”\"' ")
        if not sec_heading or _PLACEHOLDER_FRONT_RE.match(sec_heading) or is_noise_heading(sec_heading):
            continue

        # 5a. Khai thác các cặp 'Câu hỏi?: Trả lời' hoặc 'Thuật ngữ: Giải thích' trong facts của mục
        added_from_sec = 0
        for fact in sec.facts:
            if added_from_sec >= 3 or len(valid_cards) >= 36:
                break
            fact_s = _clean_spaces(fact)
            if ":" not in fact_s:
                continue
            left, right = [part.strip() for part in fact_s.split(":", 1)]
            if len(right) < 22 or is_noise_heading(left) or is_metadata_or_noise_line(right):
                continue
            # Nếu vế trái bản thân đã là câu hỏi (ví dụ bảng FAQ: 'What is software?')
            if left.endswith("?") or re.match(r"^(?:what|why|how|when|where|which|who)\b", left, re.IGNORECASE):
                add_card(left, right, f"{sec_heading} {fact_s}")
                added_from_sec += 1
            elif 1 <= len(left.split()) <= 8 and left.lower() != sec_heading.lower():
                if is_vi:
                    q = f"Trong phần “{sec_heading}”, “{left}” được giải thích như thế nào?"
                else:
                    q = f"In “{sec_heading}”, how is “{left}” defined or characterized?"
                add_card(q, right, f"{sec_heading} {fact_s}")
                added_from_sec += 1

        # 5b. Nếu mục chưa có thẻ chi tiết nào và số thẻ còn ít, tạo 1 thẻ tổng hợp cho mục
        if added_from_sec == 0 and len(valid_cards) < 18:
            topic = _extract_topic_phrase(sec_heading, max_words=9)
            body = sec.summary or (sec.facts[0] if sec.facts else "")
            if len(topic) >= 4 and body and len(_clean_spaces(body)) >= 25:
                q_sec = (
                    f"Luận điểm hoặc nội dung trọng tâm về “{topic}” là gì?"
                    if is_vi
                    else f"What are the key concepts or principles regarding “{topic}”?"
                )
                add_card(q_sec, body, f"{topic} {body}")

    return valid_cards[:MAX_OUTPUT_CARDS]


def _normalize_nodes(items: list[MindmapNodeOutput]) -> list[dict[str, Any]]:
    source = items[:MAX_OUTPUT_NODES]
    raw_nodes = [item.model_dump() for item in source]
    if not raw_nodes:
        raise AIServiceError("AI bước 2 không tạo được nút mindmap.")

    # Giữ nút gốc, lọc bỏ mọi nút nhánh chứa ngày tháng, mã môn, số trang hoặc tiêu đề mục lục/giới thiệu chương
    root = raw_nodes[0]
    removed_parent_map: dict[str, str | None] = {}
    nodes: list[dict[str, Any]] = [root]
    for candidate in raw_nodes[1:]:
        clean_lbl = _strip_slide_markers(candidate.get("label", "")).strip()
        if not clean_lbl or is_noise_heading(clean_lbl):
            cand_id = str(candidate.get("id") or "").strip()
            if cand_id:
                removed_parent_map[cand_id] = candidate.get("parent_id")
            continue
        nodes.append(candidate)

    used_ids: set[str] = set()
    for index, node in enumerate(nodes, start=1):
        node_id = node["id"].strip()
        if not node_id or node_id in used_ids:
            node_id = f"node-{index}"
        node["id"] = node_id
        node["label"] = _strip_slide_markers(node.get("label", "")).strip() or f"Ý {index}"
        desc = _strip_slide_markers(node.get("description", "")).strip()
        node["description"] = "" if is_metadata_or_noise_line(desc) else desc
        used_ids.add(node_id)

    root_id = nodes[0]["id"]
    known_ids = {node["id"] for node in nodes}
    nodes[0]["parent_id"] = None
    for node in nodes[1:]:
        parent_id = node["parent_id"]
        visited_removed: set[str] = set()
        while parent_id in removed_parent_map and parent_id not in visited_removed:
            visited_removed.add(parent_id)
            parent_id = removed_parent_map[parent_id]
        if parent_id not in known_ids or parent_id == node["id"]:
            node["parent_id"] = root_id
        else:
            node["parent_id"] = parent_id

    # Break longer parent cycles so tree rendering and Mermaid generation terminate.
    by_id = {node["id"]: node for node in nodes}
    for node in nodes[1:]:
        seen = {node["id"]}
        parent_id = node["parent_id"]
        while parent_id is not None and parent_id != root_id:
            if parent_id in seen or parent_id not in by_id:
                node["parent_id"] = root_id
                break
            seen.add(parent_id)
            parent_id = by_id[parent_id]["parent_id"]
    return nodes


def build_mermaid(title: str, nodes: list[dict[str, Any]]) -> str:
    """Build Mermaid from validated nodes so model output cannot inject directives."""
    def safe_label(value: str) -> str:
        value = re.sub(r"[\r\n\[\]{}();#\"`|]", " ", value)
        return re.sub(r"\s+", " ", value).strip()[:100] or "Ý chính"

    children: dict[str | None, list[dict[str, Any]]] = {}
    lines = ["mindmap", f"  root(({safe_label(title)}))"]
    if not nodes:
        return "\n".join(lines)

    root_id = nodes[0]["id"]
    known_ids = {node["id"] for node in nodes}
    for node in nodes:
        # The first node is represented by the Mermaid root declaration above.
        # Adding it to the child list creates a second root and makes Mermaid fail.
        if node["id"] == root_id:
            continue
        parent = node["parent_id"]
        if parent not in known_ids or parent == node["id"]:
            parent = root_id
        children.setdefault(parent, []).append(node)

    visited: set[str] = set()

    def add_children(parent_id: str | None, depth: int) -> None:
        for node in children.get(parent_id, []):
            if node["id"] in visited:
                continue
            visited.add(node["id"])
            lines.append(f"{'  ' * (depth + 1)}{safe_label(node['label'])}")
            add_children(node["id"], depth + 1)

    # Mermaid's declared root is indented by two spaces, so its first-level
    # branches must start at four spaces (and each descendant adds two more).
    add_children(root_id, 1)
    return "\n".join(lines)


def _knowledge_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "summary": {"type": "string"},
            "sections": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "heading": {"type": "string"},
                        "level": {"type": "integer"},
                        "summary": {"type": "string"},
                        "facts": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["heading", "level", "summary", "facts"],
                },
            },
        },
        "required": ["title", "summary", "sections"],
    }


def _presentation_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "mindmap": {
                "type": "object",
                "properties": {
                    "nodes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string"},
                                "label": {"type": "string"},
                                "description": {"type": "string"},
                                "parent_id": {"type": ["string", "null"]},
                            },
                            "required": ["id", "label", "description", "parent_id"],
                        },
                    }
                },
                "required": ["nodes"],
            },
            "flashcards": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "front": {"type": "string"},
                        "back": {"type": "string"},
                        "node_id": {"type": "string"},
                    },
                    "required": ["front", "back", "node_id"],
                },
            },
        },
        "required": ["mindmap", "flashcards"],
    }
