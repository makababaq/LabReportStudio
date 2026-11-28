import json
import subprocess
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pymupdf
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

from backend.core.context_parser import MAX_CONTEXT_BYTES, load_context, parse_context
from backend.core.errors import ApiError
from backend.core.system_tools import find_soffice


class ContextParserTest(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_full_text_supports_chinese_encodings_and_returns_cache_metadata(self):
        source = "# 实验目的\r\n测量电压与电流。"
        expected = "# 实验目的\n测量电压与电流。"
        for encoding in ("utf-8-sig", "utf-16", "gb18030"):
            with self.subTest(encoding=encoding):
                result = parse_context(self.data, r"C:\fakepath\指导书.MD", source.encode(encoding), "full")
                self.assertEqual(result.filename, "指导书.MD")
                self.assertEqual(result.char_count, len(expected))
                self.assertEqual(result.preview_text, expected)
                self.assertGreater(result.estimated_tokens, 0)
                self.assertEqual(load_context(self.data, result.context_id), {
                    "context_id": result.context_id, "filename": "指导书.MD", "extract_mode": "full", "text": expected,
                })

    def test_summary_extracts_relevant_passages_and_preserves_source_order(self):
        guide = "\n\n".join([
            "一、实验步骤\n" + "调节仪器旋钮。" * 900,
            "二、实验目的\n测量截止频率。",
            "三、基本原理\n时间常数由电阻与电容决定。",
            "四、结果记录\n预期波形会变化。\n$$f_c=1/(2\\pi RC)$$",
            "五、思考题\n误差来自哪里？",
            "六、评分细则\n记录完整性占 10 分。",
        ])
        result = parse_context(self.data, "guide.txt", guide.encode(), "summary")
        summary = load_context(self.data, result.context_id)["text"]
        excerpts = ("测量截止频率。", "时间常数由电阻与电容决定。", "$$f_c=1/(2\\pi RC)$$",
                    "误差来自哪里？", "记录完整性占 10 分。")
        self.assertEqual([summary.index(text) for text in excerpts], sorted(summary.index(text) for text in excerpts))
        self.assertNotIn("调节仪器旋钮", summary)
        self.assertNotIn("预期波形会变化", summary)
        self.assertEqual(result.extract_mode, "summary")
        self.assertEqual(result.char_count, len(summary))
        self.assertLess(result.char_count, len(guide))

    def test_summary_preserves_multiline_formulas_within_its_budget(self):
        formula = "$$\n  f_c=1/(2\\pi RC)\n$$"
        guide = "# 实验原理\n" + ("定量关系由以下条件决定。" * 80 + "\n") * 10 + formula
        result = parse_context(self.data, "guide.md", guide.encode(), "summary")
        summary = load_context(self.data, result.context_id)["text"]
        self.assertIn(formula, summary)
        self.assertLessEqual(result.char_count, 4000)

    def test_summary_of_unstructured_text_returns_a_verbatim_excerpt(self):
        note = " " * 2000 + "电容标记需在文件保存前复核。"
        result = parse_context(self.data, "notes.txt", note.encode(), "summary")
        self.assertEqual(result.preview_text, "电容标记需在文件保存前复核。")

    def test_docx_keeps_paragraph_table_and_formula_order(self):
        document = Document()
        document.add_paragraph("前言")
        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "电流"
        table.cell(0, 1).text = "电压"
        formula = document.add_paragraph("公式：")
        formula._p.append(parse_xml(
            f'<m:oMath {nsdecls("m")}><m:r><m:t>U=</m:t></m:r>'
            '<m:rad><m:deg/><m:e><m:r><m:t>IR</m:t></m:r></m:e></m:rad></m:oMath>'
        ))
        document.add_paragraph("记录说明")
        source = BytesIO()
        document.save(source)
        result = parse_context(self.data, "guide.docx", source.getvalue(), "full")
        self.assertEqual(result.preview_text, "前言\n电流 | 电压\n公式：U=√(IR)\n记录说明")

    def test_legacy_doc_keeps_its_filename_and_supports_both_extract_modes(self):
        soffice = find_soffice()
        if soffice is None:
            self.skipTest("LibreOffice is required for the legacy DOC fixture")
        document = Document()
        document.add_paragraph("实验目的")
        document.add_paragraph("测量截止频率。")
        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "电压"
        table.cell(0, 1).text = "电流"
        document.add_paragraph("实验步骤")
        document.add_paragraph("调节旋钮。")
        source = self.data / "guide.docx"
        document.save(source)
        subprocess.run(
            [soffice, f"-env:UserInstallation={(self.data / 'profile').as_uri()}", "--headless",
             "--convert-to", "doc:MS Word 97", "--outdir", str(self.data), str(source)],
            check=True, capture_output=True, timeout=45,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        content = source.with_suffix(".doc").read_bytes()
        for mode, expected in (
            ("full", "实验目的\n测量截止频率。\n电压 | 电流\n实验步骤\n调节旋钮。"),
            ("summary", "实验目的\n测量截止频率。\n电压 | 电流"),
        ):
            with self.subTest(mode=mode):
                result = parse_context(self.data, "指导书.DOC", content, mode)
                cached = load_context(self.data, result.context_id)
                self.assertEqual(cached["filename"], "指导书.DOC")
                self.assertEqual(cached["extract_mode"], mode)
                self.assertEqual(cached["text"], expected)

    def test_pdf_extracts_text_in_visual_and_page_order(self):
        with pymupdf.open() as document:
            first = document.new_page()
            first.insert_text((72, 150), "Text lower on the first page")
            first.insert_text((72, 72), "Title on the first page")
            document.new_page().insert_text((72, 72), "Text on the second page")
            source = document.tobytes()
        result = parse_context(self.data, "guide.pdf", source, "full")
        saved = load_context(self.data, result.context_id)["text"]
        self.assertEqual(saved.split(), "Title on the first page Text lower on the first page Text on the second page".split())

    def test_empty_pdf_directs_the_user_to_ocr_and_encrypted_pdf_to_unlock(self):
        with pymupdf.open() as document:
            document.new_page().draw_rect(pymupdf.Rect(72, 72, 144, 144))
            blank = document.tobytes()
            encrypted = document.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="reader")
        for source, message in ((blank, "OCR"), (encrypted, "密码")):
            with self.subTest(message=message), self.assertRaisesRegex(ApiError, message) as failure:
                parse_context(self.data, "guide.pdf", source, "full")
            self.assertEqual(failure.exception.status_code, 422)
        self.assertEqual(list(self.data.glob("contexts/*.json")), [])

    def test_corrupt_and_unsupported_uploads_leave_no_cache(self):
        for filename, content in (("bad.pdf", b"invalid"), ("bad.docx", b"invalid"), ("bad.doc", b"invalid"),
                                  ("bad.txt", b"\x00\x01\x02"), ("empty.md", b" \r\n  "), ("guide.bin", b"text")):
            with self.subTest(filename=filename), self.assertRaises(ApiError) as failure:
                parse_context(self.data, filename, content, "full")
            self.assertEqual(failure.exception.status_code, 422)
        self.assertEqual(list(self.data.glob("contexts/*.json")), [])

    def test_structurally_invalid_word_document_has_a_parse_error(self):
        original = BytesIO()
        invalid = BytesIO()
        Document().save(original)
        with ZipFile(original) as standard, ZipFile(invalid, "w") as malformed:
            for name in standard.namelist():
                content = f"<w:document {nsdecls('w')}/>".encode() if name == "word/document.xml" else standard.read(name)
                malformed.writestr(name, content)
        with self.assertRaises(ApiError) as failure:
            parse_context(self.data, "invalid.docx", invalid.getvalue(), "full")
        self.assertEqual(failure.exception.status_code, 422)

    def test_oversized_context_is_rejected_before_writing(self):
        with self.assertRaises(ApiError) as failure:
            parse_context(self.data, "too-large.txt", b"x" * (MAX_CONTEXT_BYTES + 1), "full")
        self.assertEqual(failure.exception.status_code, 413)
        self.assertEqual(list(self.data.glob("contexts/*.json")), [])

    def test_legacy_cache_keeps_defaults_and_requested_id(self):
        folder = self.data / "contexts"
        folder.mkdir()
        (folder / "ctx_legacy.json").write_text(json.dumps({"context_id": "other", "text": "legacy"}), encoding="utf-8")
        self.assertEqual(load_context(self.data, "ctx_legacy"), {
            "context_id": "ctx_legacy", "filename": "ctx_legacy", "extract_mode": "full", "text": "legacy",
        })

    def test_invalid_context_ids_and_caches_keep_structured_errors(self):
        folder = self.data / "contexts"
        folder.mkdir()
        (folder / "ctx_invalid.json").write_text('{"text": 123}', encoding="utf-8")
        for context_id, status, error in (("../ctx_invalid", 400, "INVALID_ID"),
                                          ("ctx_missing", 404, "CONTEXT_NOT_FOUND"),
                                          ("ctx_invalid", 500, "INVALID_CONTEXT")):
            with self.subTest(context_id=context_id), self.assertRaises(ApiError) as failure:
                load_context(self.data, context_id)
            self.assertEqual((failure.exception.status_code, failure.exception.code), (status, error))
