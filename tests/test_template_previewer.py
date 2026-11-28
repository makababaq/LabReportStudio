import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf

from backend.core.errors import ApiError
from backend.core.schemas import TemplateItem


class TemplatePreviewerTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.latex = TemplateItem(id="custom_example", name="样例", engine="latex", readonly=False)

    def test_guard_rejects_unbounded_jinja_before_invoking_compiler(self):
        from backend.core.template_previewer import generate_template_preview

        source = self.root / "source.tex.j2"
        line = r"\BLOCK{for item in range(100000)}\VAR{item}\BLOCK{endfor}"
        source.write_text("\n".join([r"\documentclass{article}", r"\begin{document}", line, r"\end{document}"]), encoding="utf-8")
        with patch("backend.core.template_previewer.compile_latex") as compile_pdf:
            error = generate_template_preview(self.root, self.latex, self.root / "preview.pdf", source=source)
        compile_pdf.assert_not_called()
        self.assertEqual(error.error_line, 3)
        self.assertIn(line, error.broken_tex)

    def test_dynamic_preview_uses_persisted_id_and_current_locator(self):
        from backend.core.latex_template import detect_latex_blank_slots
        from backend.core.template_previewer import generate_template_preview

        source = self.root / "source.tex"
        source.write_text("\\documentclass{article}\n\\begin{document}\n\\section{实验}\n% labreport-slot: 数据\n\\end{document}", encoding="utf-8")
        discovered = detect_latex_blank_slots(source)[0]
        saved = discovered.model_copy(update={"slot_id": "persisted_42", "label": "实测数据"})
        template = self.latex.model_copy(update={"mode": "template_slots", "slots_schema": [saved]})

        def compile_sample(tex: Path, preview: Path):
            self.assertIn("实测数据", tex.read_text(encoding="utf-8"))
            with pymupdf.open() as pdf:
                pdf.new_page()
                pdf.save(preview)

        with patch("backend.core.template_previewer.compile_latex", side_effect=compile_sample):
            error = generate_template_preview(self.root, template, self.root / "preview.pdf", source=source)
        self.assertIsNone(error)
        self.assertTrue((self.root / "preview.pdf").is_file())

    def test_missing_compiler_keeps_existing_preview_and_returns_editor_error(self):
        from backend.core.template_previewer import generate_template_preview

        raw = "\\documentclass{article}\n\\begin{document}\n样例\n\\end{document}"
        source = self.root / "source.tex.j2"
        source.write_text(raw, encoding="utf-8")
        preview = self.root / "preview.pdf"
        preview.write_bytes(b"previous preview")
        with patch("backend.core.template_previewer.compile_latex", side_effect=ApiError(503, "XELATEX_UNAVAILABLE", "未找到 XeLaTeX")):
            error = generate_template_preview(self.root, self.latex, preview, source=source)
        self.assertEqual(error.broken_tex, raw)
        self.assertIn("XeLaTeX", error.error_summary)
        self.assertEqual(preview.read_bytes(), b"previous preview")
