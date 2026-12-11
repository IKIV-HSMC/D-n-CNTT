from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from app.services.text_cleaner import (
    clean_academic_text,
    extract_clean_title_hint,
    is_noise_heading,
)
from app.services.mindmap_engine import generate as engine_generate
from app.services.ai_pipeline import generate_learning_material
from app.services.text_extractor import _extract_pptx


SAMPLE_TDTU_SLIDES = """502045
Software Engineering
Chapter 01
Lesson 01: Introduction to Software Engineering
July 30, 2020
502045 - Introduction to Software Engineering
1
Topics covered
Definition
Software costs
Software products
Specification
502045 - Introduction to Software Engineering
2
July 30, 2020
Software engineering
Software engineering is an
engineering discipline
that is concerned with all
aspects of software production.
Engineering discipline
Using appropriate theories and methods to solve problems bearing in mind organizational and financial constraints.
502045 - Introduction to Software Engineering
3
July 30, 2020
Software costs
Software costs often dominate computer system costs.
Software costs more to maintain than it does to develop.
502045 - Introduction to Software Engineering
4
July 30, 2020
Software products
Generic products
Stand-alone systems that are marketed and sold to any customer who wishes to buy them.
Customized products
Software that is commissioned by a specific customer to meet their own needs.
502045 - Introduction to Software Engineering
5
July 30, 2020
Discussion (20’)
Discuss about some applications: training management, Caro game application.
502045 - Introduction to Software Engineering
6
July 30, 2020
"""


def test_clean_tdtu_slide_noise_and_extract_title():
    title = extract_clean_title_hint(SAMPLE_TDTU_SLIDES, "01_Introduction to Software Engineering.pptx")
    assert title == "Introduction to Software Engineering"

    cleaned = clean_academic_text(SAMPLE_TDTU_SLIDES, "01_Introduction to Software Engineering.pptx")
    assert "July 30, 2020" not in cleaned
    assert "502045" not in cleaned
    assert "Chapter 01" not in cleaned
    assert "Topics covered" not in cleaned
    assert "Discussion" not in cleaned
    # Kiểm tra nối dòng bị ngắt vụn và giữ đầy đủ kiến thức cốt lõi
    assert "Software engineering is an engineering discipline" in cleaned
    assert "Generic products" in cleaned
    assert "Customized products" in cleaned


def test_clean_vietnamese_slide_boilerplate():
    vi_slides = """ĐẠI HỌC TÔN ĐỨC THẮNG
KHOA CÔNG NGHỆ THÔNG TIN
IT004
Chương 2
Bài 02: Kiến trúc Phần mềm Phân tán
Giảng viên: TS. Nguyễn Văn A
Ngày 08 tháng 12 năm 2026
IT004 - Kiến trúc Phần mềm Phân tán
Trang 1/15

Giới thiệu chương
Khái niệm hệ phân tán
Kiến trúc Microservices
Ưu và nhược điểm
IT004 - Kiến trúc Phần mềm Phân tán
Trang 2/15

Hệ thống phân tán
Hệ thống phân tán: Tập hợp các máy tính độc lập giao tiếp qua mạng và xuất hiện trước người dùng như một hệ thống thống nhất.
Tính trong suốt: Che giấu sự phân tán vật lý khỏi người sử dụng cuối.
IT004 - Kiến trúc Phần mềm Phân tán
Trang 3/15

Kiến trúc Microservices
Chia ứng dụng thành các dịch vụ nhỏ độc lập, triển khai riêng biệt và giao tiếp qua API nhẹ.
IT004 - Kiến trúc Phần mềm Phân tán
Trang 4/15

Cảm ơn các bạn đã lắng nghe!
"""
    title = extract_clean_title_hint(vi_slides, "Chuong2.pptx")
    assert title == "Kiến trúc Phần mềm Phân tán"

    cleaned = clean_academic_text(vi_slides, "Chuong2.pptx")
    assert "ĐẠI HỌC TÔN ĐỨC THẮNG" not in cleaned
    assert "Giảng viên:" not in cleaned
    assert "Ngày 08 tháng 12" not in cleaned
    assert "IT004" not in cleaned
    assert "Giới thiệu chương" not in cleaned
    assert "Cảm ơn" not in cleaned
    assert "Hệ thống phân tán:" in cleaned
    assert "Kiến trúc Microservices" in cleaned


def test_pptx_extractor_skips_date_footer_and_reads_table():
    footer_shape = MagicMock()
    footer_shape.name = "Footer Placeholder 3"
    footer_shape.is_placeholder = True
    footer_shape.placeholder_format.type = 15
    footer_shape.has_text_frame = True

    date_shape = MagicMock()
    date_shape.name = "Date Placeholder 1"
    date_shape.is_placeholder = True
    date_shape.placeholder_format.type = 16
    date_shape.has_text_frame = True

    title_para = MagicMock()
    title_para.text = "Essential attributes of good software"
    title_shape = MagicMock()
    title_shape.name = "Title 1"
    title_shape.is_placeholder = True
    title_shape.placeholder_format.type = 1
    title_shape.has_text_frame = True
    title_shape.has_table = False
    title_shape.text_frame.paragraphs = [title_para]

    h1, h2 = MagicMock(), MagicMock()
    h1.text, h2.text = "Characteristic", "Description"
    row_header = MagicMock()
    row_header.cells = [h1, h2]

    c1, c2 = MagicMock(), MagicMock()
    c1.text = "Maintainability"
    c2.text = "Software should be written so that it can evolve to meet changing needs."
    row_data = MagicMock()
    row_data.cells = [c1, c2]

    table_shape = MagicMock()
    table_shape.name = "Content Table"
    table_shape.is_placeholder = False
    table_shape.has_text_frame = False
    table_shape.has_table = True
    table_shape.table.rows = [row_header, row_data]

    slide = MagicMock()
    slide.shapes = [date_shape, footer_shape, title_shape, table_shape]
    slide.has_notes_slide = False

    prs = MagicMock()
    prs.slides = [slide]

    with patch("app.services.text_extractor.Presentation", return_value=prs):
        extracted, count = _extract_pptx(b"PK\x03\x04 fake")

    assert count == 1
    assert "Maintainability: Software should be written" in extracted
    assert "Characteristic: Description" not in extracted


def test_engine_mode_excludes_metadata_and_outline():
    result = engine_generate(
        {"extracted_text": SAMPLE_TDTU_SLIDES, "original_filename": "01_Introduction to Software Engineering.pptx"}
    )
    labels = [n["label"] for n in result["mindmap"]["nodes"]]
    joined = " | ".join(labels)
    assert "502045" not in joined
    assert "July 30" not in joined
    assert "Topics covered" not in joined
    assert "Chapter 01" not in joined
    assert any("Software" in lbl or "Generic" in lbl for lbl in labels)


@pytest.mark.asyncio
async def test_ai_pipeline_strips_hallucinated_noise_and_generates_english_cards():
    noisy_step1 = """{
      "title": "502045",
      "summary": "July 30, 2020",
      "sections": [
        {"heading": "Topics covered", "level": 1, "summary": "Outline", "facts": ["Definition", "Software costs"]},
        {"heading": "July 30, 2020", "level": 1, "summary": "502045 - Introduction to Software Engineering", "facts": ["1"]},
        {"heading": "Software Engineering Fundamentals", "level": 1,
         "summary": "Engineering discipline concerned with all aspects of software production.",
         "facts": ["Engineering discipline: Applies theories and methods within organizational and financial constraints.",
                   "Maintenance cost: Software often costs more to maintain than to develop."]},
        {"heading": "Software Products", "level": 1,
         "summary": "Two main categories of software products delivered to users.",
         "facts": ["Generic products: Stand-alone systems marketed and sold to any customer.",
                   "Customized products: Systems commissioned by a specific customer to meet their own needs."]}
      ]
    }"""
    noisy_step2 = """{
      "mindmap": {
        "nodes": [
          {"id": "n1", "label": "Introduction to Software Engineering", "description": "Core concepts", "parent_id": null},
          {"id": "n_noise1", "label": "Topics covered", "description": "Chapter outline", "parent_id": "n1"},
          {"id": "n_noise2", "label": "502045 - Introduction to Software Engineering", "description": "July 30, 2020", "parent_id": "n1"},
          {"id": "n2", "label": "Software Engineering Fundamentals", "description": "Engineering discipline covering all aspects of software production.", "parent_id": "n1"},
          {"id": "n3", "label": "Engineering Discipline", "description": "Uses theories and methods within constraints.", "parent_id": "n2"},
          {"id": "n4", "label": "Software Products", "description": "Generic vs Customized products.", "parent_id": "n1"},
          {"id": "n5", "label": "Generic Products", "description": "Stand-alone systems sold to general market.", "parent_id": "n4"}
        ]
      },
      "flashcards": [
        {"front": "What are the topics covered?", "back": "Definition and Software costs", "node_id": "n_noise1"},
        {"front": "How do generic products differ from customized products?", "back": "Generic products are stand-alone systems sold to any customer, whereas customized products are commissioned for a specific customer.", "node_id": "n5"}
      ]
    }"""

    with patch("app.services.ai_pipeline._call_provider", new=AsyncMock(side_effect=[noisy_step1, noisy_step2])):
        res = await generate_learning_material(
            SAMPLE_TDTU_SLIDES,
            "01_Introduction to Software Engineering",
        )

    labels = [n["label"] for n in res["mindmap"]["nodes"]]
    assert all(not is_noise_heading(lbl) for lbl in labels[1:])
    assert "Topics covered" not in labels
    assert "502045 - Introduction to Software Engineering" not in labels
    assert "Software Products" in labels

    card_fronts = [c["front"] for c in res["flashcards"]]
    assert all("topics covered" not in f.lower() for f in card_fronts)
    assert len(card_fronts) >= 3


def test_pure_algorithm_nested_bullets_and_continuation_slides():
    pptx_structured = """# Software Process Models
- The waterfall model
  - Separate and distinct phases of specification and development.
  - Suitable when requirements are stable and well-understood.
- Incremental development
  - Specification, development and validation are interleaved.
  - Easier to get customer feedback early.

# Application types
- Stand-alone applications: Run on a local computer without needing a network.
- Interactive transaction-based applications: Execute on a remote server accessed from user terminals.

# Application types (cont.)
- Embedded control systems: Software systems that control and manage hardware devices.
- Batch processing systems: Designed to process data in large batches.
"""
    res = engine_generate({"extracted_text": pptx_structured, "original_filename": "02_Software Process.pptx"})
    nodes = res["mindmap"]["nodes"]
    labels = [n["label"] for n in nodes]

    # Hai slide 'Application types' và 'Application types (cont.)' phải được gộp làm 1 nhánh duy nhất
    assert labels.count("Application types") == 1

    app_node = next(n for n in nodes if n["label"] == "Application types")
    app_children = [n["label"] for n in nodes if n["parent_id"] == app_node["id"]]
    assert "Stand-alone applications" in app_children
    assert "Embedded control systems" in app_children
    assert "Batch processing systems" in app_children

    # Cây bullet đa cấp: 'The waterfall model' là con của 'Software Process Models' và có các lá chi tiết
    spm_node = next(n for n in nodes if n["label"] == "Software Process Models")
    wf_node = next(n for n in nodes if n["label"] == "The waterfall model")
    assert wf_node["parent_id"] == spm_node["id"]
    wf_children = [n for n in nodes if n["parent_id"] == wf_node["id"]]
    assert len(wf_children) == 2

    # Sinh được thẻ liệt kê cấu trúc cho nhánh có >= 3 thành phần con
    assert any("Application types" in c["front"] for c in res["flashcards"])


def test_pure_algorithm_numbered_outline_and_prose_fallback():
    numbered_doc = """1. Kiến trúc hệ thống
1.1. Tầng giao diện
Next.js là framework React hỗ trợ kết xuất phía máy chủ và định tuyến App Router hiện đại.
1.2. Tầng xử lý nghiệp vụ
FastAPI là framework Python hiệu năng cao dùng để xây dựng RESTful API bất đồng bộ.
2. Bảo mật dữ liệu
- Mã hóa mật khẩu: Sử dụng thuật toán scrypt chống tấn công vét cạn trên GPU.
- Phiên đăng nhập: Lưu băm SHA-256 của session token trong cookie HTTPOnly.
"""
    res_outline = engine_generate({"extracted_text": numbered_doc, "original_filename": "ThietKeHeThong.docx"})
    nodes = res_outline["mindmap"]["nodes"]
    l1_Arch = next(n for n in nodes if "1. Kiến trúc hệ thống" in n["label"])
    l2_UI = next(n for n in nodes if "1.1" in n["label"])
    assert l2_UI["parent_id"] == l1_Arch["id"]
    assert len(res_outline["flashcards"]) >= 3

    # Văn bản thuần văn xuôi hoàn toàn không có Heading hay Bullet vẫn phải dựng được cây Mindmap đa nhánh
    pure_prose = (
        "Điện toán đám mây là mô hình cung cấp tài nguyên máy tính theo nhu cầu qua mạng Internet với chi phí linh hoạt theo mức sử dụng. "
        "Doanh nghiệp không cần đầu tư máy chủ vật lý ban đầu mà vẫn có thể mở rộng quy mô tức thì khi lưu lượng tăng đột biến.\n\n"
        "Ảo hóa phần cứng đóng vai trò nền tảng cốt lõi giúp chia tách một máy chủ vật lý thành nhiều máy ảo độc lập về môi trường thực thi. "
        "Nhờ lớp Hypervisor điều phối tài nguyên CPU và bộ nhớ, hiệu suất khai thác phần cứng tại trung tâm dữ liệu được tối ưu hóa vượt trội."
    )
    res_prose = engine_generate({"extracted_text": pure_prose, "original_filename": "DienToanDamMay.pdf"})
    assert len(res_prose["mindmap"]["nodes"]) >= 4
    assert len(res_prose["flashcards"]) >= 2


def test_pure_algorithm_vietnamese_prose_docx():
    import io
    from docx import Document as DocxDocument
    from app.services.text_extractor import extract_text_from_bytes

    paragraphs = [
        'Trong nền thơ ca Việt Nam hiện đại, Trần Đăng Khoa là một trong những gương mặt tiêu biểu với nhiều sáng tác giàu cảm xúc về quê hương, đất nước và tuổi thơ. Ông được biết đến như một "thần đồng thơ" khi sớm bộc lộ năng khiếu sáng tác từ nhỏ. Các tác phẩm của Trần Đăng Khoa mang vẻ đẹp trong trẻo, gần gũi nhưng vẫn chứa đựng chiều sâu tư tưởng, góp phần làm phong phú nền văn học thiếu nhi Việt Nam.',
        "Hạt gạo làng ta được sáng tác năm 1969, khi tác giả mới 11 tuổi và sau đó được in trong tập thơ Góc sân và khoảng trời. Đây là một trong những bài thơ nổi tiếng nhất của Trần Đăng Khoa, đồng thời cũng là tác phẩm quen thuộc trong chương trình Ngữ văn ở trường phổ thông. Với ngôn ngữ giản dị, giàu nhạc điệu và hình ảnh gần gũi, bài thơ đã để lại nhiều ấn tượng sâu sắc trong lòng nhiều thế hệ bạn đọc.",
        "Tác phẩm ra đời trong bối cảnh cuộc kháng chiến chống Mỹ cứu nước diễn ra vô cùng ác liệt. Miền Bắc vừa phải duy trì sản xuất, vừa làm hậu phương lớn chi viện cho chiến trường miền Nam. Vì thế, hạt gạo không chỉ là lương thực phục vụ đời sống mà còn là kết tinh của công sức lao động, tinh thần vượt khó và tình yêu nước của nhân dân.",
        "Nhà thơ đã lựa chọn hình ảnh hạt gạo – một sự vật bình dị, quen thuộc trong đời sống nông thôn – để gửi gắm những suy ngẫm sâu sắc về giá trị của lao động, sự hi sinh của con người và sức mạnh đoàn kết dân tộc. Từ một hình ảnh rất nhỏ bé, tác giả đã mở ra bức tranh rộng lớn về quê hương, đất nước trong những năm tháng chiến tranh.",
        "Bài thơ được viết theo thể thơ bốn chữ với nhịp điệu ngắn gọn, linh hoạt, giàu tính nhạc. Cách lặp cấu trúc, sử dụng nhiều hình ảnh giàu sức gợi cùng ngôn ngữ mộc mạc giúp tác phẩm dễ đọc, dễ nhớ và phù hợp với tâm lí tiếp nhận của thiếu nhi. Chính những yếu tố nghệ thuật ấy đã góp phần làm nên sức sống bền vững của bài thơ.",
        "Không chỉ được yêu thích trong sách giáo khoa, Hạt gạo làng ta còn được nhạc sĩ Trần Viết Bính phổ nhạc vào năm 1971, trở thành ca khúc quen thuộc đối với nhiều thế hệ học sinh. Qua hơn nửa thế kỷ, tác phẩm vẫn giữ nguyên giá trị về nội dung và nghệ thuật, góp phần giáo dục lòng yêu quê hương, biết ơn người lao động và trân trọng những thành quả do con người tạo nên.",
        "Có thể khẳng định rằng, Hạt gạo làng ta không chỉ là một bài thơ hay dành cho thiếu nhi mà còn là tác phẩm giàu giá trị nhân văn, phản ánh vẻ đẹp của con người Việt Nam trong lao động và chiến đấu. Đây là một trong những tác phẩm tiêu biểu góp phần khẳng định tài năng của Trần Đăng Khoa và vị trí quan trọng của thơ ca thiếu nhi trong nền văn học Việt Nam.",
    ]

    doc = DocxDocument()
    for p in paragraphs:
        doc.add_paragraph(p)
    buf = io.BytesIO()
    doc.save(buf)

    extracted, para_count = extract_text_from_bytes("docx", buf.getvalue())
    assert para_count == 7
    assert len([blk for blk in extracted.split("\n\n") if blk.strip()]) == 7

    res = engine_generate({"extracted_text": extracted, "original_filename": "TestDuan_docx.docx"})
    assert "TestDuan" not in res["title"]
    assert "Hạt gạo làng ta" in res["title"]
    assert "Trần Đăng Khoa" in res["title"]
    assert res["stats"]["sections"] == 7

    nodes = res["mindmap"]["nodes"]
    assert len(nodes) >= 20
    root_id = nodes[0]["id"]
    l1_nodes = [n for n in nodes if n["parent_id"] == root_id]
    assert len(l1_nodes) == 7
    for l1 in l1_nodes:
        l2_children = [n for n in nodes if n["parent_id"] == l1["id"]]
        assert len(l2_children) >= 2, f"Branch {l1['label']} has < 2 children"

    for n in nodes:
        lbl = n["label"]
        assert lbl.count('"') % 2 == 0, f"Unbalanced quotes in label: {lbl}"
        assert lbl.count("“") == lbl.count("”"), f"Unbalanced smart quotes in label: {lbl}"

    assert len(res["flashcards"]) >= 8
    for card in res["flashcards"]:
        distractors = card.get("distractors", [])
        assert len(distractors) == 3, f"Expected 3 distractors for card: {card['front']}"
        assert all(d.lower() != card["back"].lower() for d in distractors)
        kind = card.get("kind")
        if kind == "cloze":
            # Đáp án điền khuyết ngắn (2..5 từ) chỉ được ghép với các phương án nhiễu cũng là cụm ngắn 2..6 từ
            assert all(2 <= len(d.split()) <= 6 and "•" not in d for d in distractors), distractors
        elif kind == "enumeration":
            # Đáp án liệt kê bullet '•' chỉ được ghép với các phương án nhiễu cũng là danh sách bullet '•'
            corr_bullets = card["back"].count("•")
            assert corr_bullets >= 3
            assert all(d.count("•") >= 2 for d in distractors), distractors
        elif kind == "milestone":
            # Câu hỏi hỏi theo mốc năm không được để lộ lại năm 4 chữ số trong đáp án đúng hay phương án nhiễu
            assert "1969" not in card["back"] and "1971" not in card["back"]
            assert all("•" not in d and len(d.split()) >= 4 for d in distractors), distractors
        else:
            # Thẻ định nghĩa: các phương án nhiễu phải là mệnh đề hoàn chỉnh (>= 4 từ, không trộn cụm 2 từ hay bullet)
            assert all("•" not in d and len(d.split()) >= 4 for d in distractors), distractors
