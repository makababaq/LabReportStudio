import tempfile
import unittest
from pathlib import Path

from PIL import Image

from backend.core.errors import ApiError
from backend.core.latex_renderer import render_latex
from backend.core.schemas import LabReportDraft


class LatexTemplateTest(unittest.TestCase):
    def setUp(self):
        self.workdir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.workdir / "upload.tex"

    def render(self, source, draft, updates=None, images=None):
        from backend.core.latex_template import calibrate_latex, detect_latex_slots, validate_latex_source

        self.source.write_text(source, encoding="utf-8")
        slots, _ = detect_latex_slots(self.source)
        mappings = {slot.slot_key: slot.mapped_field for slot in slots}
        mappings.update({slot.slot_key: updates[slot.mapped_field]
                         for slot in slots if updates and slot.mapped_field in updates})
        template = self.workdir / "custom.tex.j2"
        output = self.workdir / "report.tex"
        calibrate_latex(self.source, template, mappings)
        render_latex(LabReportDraft.model_validate(draft), template, output, images or {})
        result = output.read_text(encoding="utf-8")
        validate_latex_source(result)
        return slots, result

    def test_mapped_sections_preserve_the_fixed_layout_and_ignore_keeps_sample_text(self):
        slots, output = self.render(r"""\documentclass[a4paper,12pt]{ctexart}
\usepackage[margin=25mm]{geometry}
\title{模板名称}
\author{模板姓名}
\begin{document}
\maketitle
\begin{center}
\textbf{大学实验中心}
\begin{tabular}{ll}
指导教师： & 原指导老师
\end{tabular}
\end{center}
\textbf{学号：} \underline{旧学号}\quad 班级：旧班级\\
\section*[目的]{一、实验目的}
\label{sect:objective}
示例目的
\clearpage
\section{安全守则}
固定内容
\section{实验原理}
保留的示例原理
\end{document}
""", {
            "draft_id": "draft_latex", "title": "电路实验",
            "cover_meta": {"student_name": "示例学生", "student_id": "2026", "class_name": "A班", "instructor": "示例教师"},
            "data_analysis": {"content": "测量结果 $U=2\\,\\mathrm{V}$"},
            "principle": {"content": "不应覆盖"},
        }, updates={"objective": "data_analysis", "principle": "ignore"})
        self.assertEqual(
            [slot.mapped_field for slot in slots],
            ["title", "cover_meta.student_name", "cover_meta.instructor", "cover_meta.student_id",
             "cover_meta.class_name", "objective", "principle"],
        )
        for text in [
            r"\title{电路实验}", r"\author{示例学生}", r"\textbf{大学实验中心}", "指导教师： & 示例教师",
            r"\textbf{学号：} \underline{2026}\quad 班级：A班\\",
            r"\section*[目的]{一、实验目的}", r"\label{sect:objective}", r"\clearpage",
            r"测量结果 $U=2\,\mathrm{V}$", "固定内容", "保留的示例原理",
        ]:
            self.assertIn(text, output)
        self.assertNotIn("示例目的", output)
        self.assertNotIn("不应覆盖", output)

    def test_sections_render_equipment_steps_figures_and_tables(self):
        photo = self.workdir / "experiment.png"
        Image.new("RGB", (8, 6), "white").save(photo)
        _, output = self.render(r"""\documentclass{article}
\begin{document}
\section{Experimental equipment}
\section{Procedure}
\section{Results and analysis}
\end{document}
""", {
            "draft_id": "draft_latex", "title": "Equipment trial", "equipment": ["Oscilloscope"],
            "steps": [{"step_id": "s1", "step_title": "Record waveform", "description": "Observe signal output.",
                       "figures": [{"img_id": "test_photo", "caption": "Measured signal"}]}],
            "data_analysis": {"tables": [{"table_id": "t1", "caption": "Measured values",
                                          "headers": ["Voltage", "Current"], "rows": [["2", "3"]]}]},
        }, images={"test_photo": photo})
        for text in [
            r"\item Oscilloscope", "Record waveform", r"{figures/img_1.jpg}",
            r"\caption{Measured signal}", r"\toprule", r"\midrule", r"\bottomrule", "Voltage & Current",
            r"\usepackage[UTF8,scheme=plain]{ctex}",
        ]:
            self.assertIn(text, output)
        self.assertTrue((self.workdir / "figures/img_1.jpg").is_file())

    def test_legacy_markers_are_converted_and_ignored_markers_are_removed(self):
        slots, output = self.render(r"""\documentclass{ctexart}
\title{\VAR{title | tex}}
\begin{document}
\begin{tabular}{ll}
姓名 & {{ cover_meta.student_name }}
\end{tabular}
\section{自定标题}
\VAR{objective.content | tex_rich}
\section{待校准}
{{ principle.content }}
\end{document}
""", {
            "draft_id": "draft_latex", "title": "实验标题", "cover_meta": {"student_name": "示例学生"},
            "objective": {"content": "填入的目的"},
        }, updates={"principle": "ignore"})
        self.assertEqual([slot.mapped_field for slot in slots], ["title", "cover_meta.student_name", "objective", "principle"])
        self.assertIn(r"\title{实验标题}", output)
        self.assertIn("姓名 & 示例学生", output)
        self.assertIn("填入的目的", output)
        self.assertNotIn("principle.content", output)

    def test_guard_rejects_unapproved_commands_packages_options_and_assets(self):
        from backend.core.latex_template import validate_latex_source

        for source in [
            r"\input{data/settings.json}", r"\newcommand{\sample}{X}", r"\write18{unexpected}",
            r"\usepackage{fontspec}", r"\usepackage{../graphicx}",
            r"\documentclass[fontset=other]{ctexart}", r"\begin{verbatim}",
            r"\includegraphics{../img_1.jpg}", r"\includegraphics[ext=.svg]{figures/img_1.jpg}",
            r"\usepackage[xetex]{graphicx}", r"\label{bad label}", "^^", r"\#{ title }",
        ]:
            with self.subTest(source=source), self.assertRaises(ApiError) as error:
                validate_latex_source(source)
            self.assertEqual(error.exception.code, "UNSUPPORTED_LATEX_SOURCE")

    def test_guard_accepts_comments_safe_math_and_nonexecuting_syntax_errors(self):
        from backend.core.latex_template import validate_latex_source

        validate_latex_source(r"""\documentclass[UTF8,a4paper]{ctexart}
% Notes may quote \input{example}.
\usepackage{amsmath,graphicx}
\begin{document}
\includegraphics[width=0.75\textwidth]{figures/img_1.jpg}
\(\frac{\alpha}{2}\)
\textbf{missing brace
\end{document}
""")

    def test_unknown_jinja_source_is_rejected_even_inside_a_tex_comment(self):
        from backend.core.latex_template import detect_latex_slots

        self.source.write_text(r"""\documentclass{article}
% \BLOCK{for x in steps}
\begin{document}
\section{Objective}
\end{document}
""", encoding="utf-8")
        with self.assertRaises(ApiError) as error:
            detect_latex_slots(self.source)
        self.assertEqual(error.exception.code, "UNSUPPORTED_LATEX_SOURCE")
