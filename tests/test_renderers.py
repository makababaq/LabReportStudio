import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from docx import Document
from PIL import Image

from backend.core.docx_renderer import _word_to_pdf, docx_to_pdf, render_docx
from backend.core.initialization import BUILTIN_SOURCE
from backend.core.latex_renderer import compile_latex, latex_to_docx, render_latex, tex
from backend.core.schemas import LabReportDraft, StructuredTable


class RendererTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.workspace = Path(workspace.name)
        self.image = self.workspace / "过程照片.webp"
        Image.new("RGB", (80, 40), "lightblue").save(self.image)
        self.draft = LabReportDraft.model_validate(
            {
                "draft_id": "draft_test",
                "title": "实验 <A> & B",
                "generation_options": {"allow_subheadings": True},
                "cover_meta": {"student_name": "示例学生 & 助教"},
                "objective": {"content": "### 测量\n用 $x_i=\\frac{2}{3}$ 计算。\n\n$$y = \\sqrt{x}$$"},
                "equipment": ["设备甲", "设备乙"],
                "steps": [
                    {
                        "step_id": "step_abc",
                        "step_title": "接线",
                        "description": "图 1 展示了接线",
                        "figures": [{"img_id": "img_abc", "caption": "图 1 连线图"}],
                    }
                ],
                "data_analysis": {
                    "tables": [
                        {"table_id": "table_1", "caption": "表 1 数据", "headers": ["A"], "rows": [["1", "2"]]}
                    ]
                },
            }
        )

    def test_docx_keeps_headings_figures_tables_and_native_equations(self):
        template = Document()
        for paragraph in (
            "{{ title }}",
            "{{ cover_meta.student_name }}",
            "{{p objective.rendered_blocks }}",
            "{{p equipment_blocks }}",
            "{{p steps_blocks }}",
            "{{p data_analysis.rendered_blocks }}",
        ):
            template.add_paragraph(paragraph)
        template_path = self.workspace / "template.docx"
        template.save(template_path)
        output = self.workspace / "report.docx"

        render_docx(self.draft, template_path, output, {"img_abc": self.image})

        report = Document(output)
        self.assertEqual(report.paragraphs[0].text, self.draft.title)
        self.assertEqual(report.paragraphs[1].text, self.draft.cover_meta.student_name)
        self.assertIn(("测量", "Heading 3"), [(p.text, p.style.name) for p in report.paragraphs])
        self.assertEqual(len(report.inline_shapes), 1)
        self.assertEqual(len(report.element.xpath(".//m:oMath")), 2)
        self.assertEqual(len(report.element.xpath(".//m:f")), 1)
        self.assertEqual(len(report.element.xpath(".//m:oMathPara")), 1)
        self.assertEqual([cell.text for cell in report.tables[0].rows[0].cells], ["A", ""])
        self.assertEqual([cell.text for cell in report.tables[0].rows[1].cells], ["1", "2"])

    def test_disabled_subheadings_appear_as_plain_text(self):
        self.draft.generation_options.allow_subheadings = False
        latex_template = self.workspace / "template.tex.j2"
        latex_template.write_text(r"\VAR{objective.content | tex_rich}", encoding="utf-8")
        latex_output = self.workspace / "report.tex"
        render_latex(self.draft, latex_template, latex_output, {"img_abc": self.image})
        self.assertEqual(latex_output.read_text(encoding="utf-8").splitlines()[0], "测量")

        word_template = self.workspace / "template.docx"
        document = Document()
        document.add_paragraph("{{p objective.rendered_blocks }}")
        document.save(word_template)
        word_output = self.workspace / "report.docx"
        render_docx(self.draft, word_template, word_output, {"img_abc": self.image})
        paragraph = Document(word_output).paragraphs[0]
        self.assertEqual((paragraph.text, paragraph.style.name), ("测量", "Normal"))

    def test_latex_escapes_text_and_writes_portable_figure_and_table_context(self):
        template = self.workspace / "template.tex.j2"
        template.write_text(
            r"""\VAR{title | tex}
\VAR{objective.content | tex_rich}
\BLOCK{for step in steps}\BLOCK{for fig in step.figures}
\VAR{step.index}: \VAR{fig.path}: \VAR{fig.caption | tex}
\BLOCK{endfor}\BLOCK{endfor}
\BLOCK{for tbl in data_analysis.tables}\VAR{tbl.headers | length}
\BLOCK{endfor}""",
            encoding="utf-8",
        )
        output = self.workspace / "report.tex"

        render_latex(self.draft, template, output, {"img_abc": self.image})

        source = output.read_text(encoding="utf-8")
        self.assertIn(r"实验 <A> \& B", source)
        self.assertIn(r"\subsubsection{测量}", source)
        self.assertIn(r"$x_i=\frac{2}{3}$", source)
        self.assertIn(r"$$y = \sqrt{x}$$", source)
        self.assertIn("1: figures/img_1.jpg: 图 1 连线图", source)
        self.assertEqual(source.strip().splitlines()[-1], "2")
        with Image.open(output.parent / "figures" / "img_1.jpg") as figure:
            self.assertEqual(figure.format, "JPEG")

    @unittest.skipUnless(shutil.which("pandoc"), "Pandoc is required for LaTeX-to-DOCX conversion")
    def test_builtin_latex_to_docx_preserves_numeric_table_cells(self):
        self.draft.data_analysis.tables = [
            StructuredTable(
                table_id="table_1",
                caption="表 1 数据",
                headers=["频率", "幅度", "计数"],
                rows=[["10 kHz", "0.78 V", "42"], ["12.5%", "-2.50 V", "0"]],
            )
        ]
        template = BUILTIN_SOURCE / "templates" / "builtin_latex_paper.tex.j2"
        source = self.workspace / "report.tex"
        output = self.workspace / "report.docx"

        render_latex(self.draft, template, source, {"img_abc": self.image})
        latex_to_docx(source, output)

        table = Document(output).tables[-1]
        self.assertEqual(
            [[cell.text for cell in row.cells] for row in table.rows],
            [["频率", "幅度", "计数"], ["10 kHz", "0.78 V", "42"], ["12.5%", "-2.50 V", "0"]],
        )

    def test_math_commands_outside_supported_notation_are_escaped(self):
        self.assertEqual(tex(r"$\mathrm{m\,s^{-1}}$"), r"$\mathrm{m\,s^{-1}}$")
        self.assertEqual(tex(r"\[\begin{aligned}x&=1\\y&=2\end{aligned}\]"),
                         r"\[\begin{aligned}x&=1\\y&=2\end{aligned}\]")
        self.assertIn(r"\textbackslash{}input", tex(r"$\input{untrusted}$"))
        self.assertIn(r"\textasciicircum{}", tex(r"$^^5cinput{untrusted}$"))
        self.assertIn(r"\textbackslash{}begin", tex(r"$\begin{untrusted}x\end{untrusted}$"))
        self.assertEqual(tex(r"\$5 & 10%"), r"\$5 \& 10\%")

    def test_compiler_runs_twice_in_isolation_and_publishes_pdf(self):
        source = self.workspace / "实验.tex"
        source.write_text("document", encoding="utf-8")
        figures = self.workspace / "figures"
        figures.mkdir()
        (figures / "img_1.jpg").write_bytes(self.image.read_bytes())
        output = self.workspace / "report.pdf"
        compile_dirs = []

        def run(args, **kwargs):
            path = kwargs["cwd"]
            compile_dirs.append(path)
            self.assertTrue(str(path).isascii())
            self.assertEqual((path / "report.tex").read_text(encoding="utf-8"), "document")
            self.assertTrue((path / "figures" / "img_1.jpg").is_file())
            self.assertIn("-no-shell-escape", args)
            self.assertGreater(kwargs["timeout"], 0)
            (path / "report.pdf").write_bytes(b"%PDF-1.7")
            return subprocess.CompletedProcess(args, 0, "")

        with patch.dict(os.environ, {"LABREPORT_TEX_TMPDIR": str(self.workspace)}), \
             patch("backend.core.latex_renderer.shutil.which", return_value="xelatex"), \
             patch("backend.core.latex_renderer.subprocess.run", side_effect=run):
            self.assertIsNone(compile_latex(source, output))
        self.assertEqual(len(compile_dirs), 2)
        self.assertEqual(compile_dirs[0], compile_dirs[1])
        self.assertFalse(compile_dirs[0].exists())
        self.assertEqual(output.read_bytes(), b"%PDF-1.7")

    def test_compiler_reports_tex_error_with_source_lines(self):
        source = self.workspace / "report.tex"
        broken = "first\nsecond\nthird\nfourth\n"
        source.write_text(broken, encoding="utf-8")
        output = self.workspace / "report.pdf"
        log = "./report.tex:3: Undefined control sequence.\nl.3 \\badcmd\n"
        with patch("backend.core.latex_renderer.shutil.which", return_value="xelatex"), \
             patch("backend.core.latex_renderer.subprocess.run", return_value=subprocess.CompletedProcess([], 1, log)):
            detail = compile_latex(source, output)
        self.assertEqual(detail.error_line, 3)
        self.assertEqual(detail.error_summary, "Undefined control sequence.")
        self.assertEqual(detail.broken_tex, broken)
        self.assertIn("third", [item.text for item in detail.code_snippet])
        self.assertFalse(output.exists())

    def test_compiler_preserves_text_and_byte_logs_from_timeouts(self):
        source = self.workspace / "report.tex"
        output = self.workspace / "report.pdf"
        source.write_text("first\nsecond\n", encoding="utf-8")
        log = "./report.tex:2: Undefined control sequence.\n"
        for timed_out_log in (log, log.encode("utf-8")):
            with self.subTest(log_type=type(timed_out_log)), \
                 patch("backend.core.latex_renderer.find_xelatex", return_value="xelatex"), \
                 patch("backend.core.latex_renderer.subprocess.run",
                       side_effect=subprocess.TimeoutExpired(["xelatex"], 90, output=timed_out_log)):
                detail = compile_latex(source, output)
            self.assertEqual(detail.error_line, 2)
            self.assertIn("Undefined control sequence.", detail.log_tail)
        self.assertFalse(output.exists())

    def test_word_com_is_released_when_conversion_raises(self):
        events = Mock()
        events.docx2pdf.convert.side_effect = RuntimeError("Word unavailable")
        with patch.dict("sys.modules", {"pythoncom": events.pythoncom, "docx2pdf": events.docx2pdf}):
            with self.assertRaisesRegex(RuntimeError, "Word unavailable"):
                _word_to_pdf(self.workspace / "report.docx", self.workspace / "report.pdf")
        self.assertEqual(
            [str(call).split("(")[0] for call in events.mock_calls],
            ["call.pythoncom.CoInitialize", "call.docx2pdf.convert", "call.pythoncom.CoUninitialize"],
        )
        self.assertTrue(events.docx2pdf.convert.call_args.kwargs["keep_active"])

    def test_word_pdf_uses_libreoffice_with_an_isolated_profile(self):
        source = self.workspace / "实验.docx"
        output = self.workspace / "report.pdf"
        source.touch()

        def run(args, **kwargs):
            output_dir = Path(args[args.index("--outdir") + 1])
            self.assertTrue(args[1].startswith("-env:UserInstallation=file:"))
            self.assertGreater(kwargs["timeout"], 0)
            (output_dir / "实验.pdf").write_bytes(b"%PDF-1.7")
            return subprocess.CompletedProcess(args, 0, "", "")

        with patch("backend.core.docx_renderer._word_to_pdf", side_effect=RuntimeError("Word unavailable")), \
             patch("backend.core.docx_renderer.find_soffice", return_value="soffice"), \
             patch("backend.core.docx_renderer.subprocess.run", side_effect=run):
            docx_to_pdf(source, output)
        self.assertEqual(output.read_bytes(), b"%PDF-1.7")
