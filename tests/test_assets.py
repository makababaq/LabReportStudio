import tempfile
import unittest
from pathlib import Path


class BuiltinAssetsTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.data_dir = Path(self.temp_dir.name) / "data"

    def test_initialization_preserves_user_files_and_restores_missing_assets(self):
        from backend.core.initialization import initialize_data

        initialize_data(self.data_dir)
        for directory in (
            "skills/builtin",
            "skills/custom",
            "templates/builtin",
            "templates/custom",
            "presets",
            "contexts",
            "drafts/uploads",
            "outputs",
        ):
            with self.subTest(directory=directory):
                self.assertTrue((self.data_dir / directory).is_dir())

        skill_path = self.data_dir / "skills/builtin/01_strict_data_fidelity.md"
        original_skill = skill_path.read_bytes()
        first_write_time = skill_path.stat().st_mtime_ns
        custom_path = self.data_dir / "skills/custom/my-skill.md"
        custom_path.write_text("保持自定义文件", encoding="utf-8")
        initialize_data(self.data_dir)
        self.assertEqual(skill_path.stat().st_mtime_ns, first_write_time)

        skill_path.unlink()
        initialize_data(self.data_dir)
        self.assertEqual(skill_path.read_bytes(), original_skill)
        self.assertEqual(custom_path.read_text(encoding="utf-8"), "保持自定义文件")

    def test_skill_catalog_parses_body_and_protects_builtin_ids(self):
        from backend.core.catalog import list_skills
        from backend.core.initialization import initialize_data

        initialize_data(self.data_dir)
        custom = self.data_dir / "skills/custom"
        (custom / "01-shadow.md").write_text(
            "---\nid: strict-data-fidelity\nname: shadow\ncategory: tone\n---\n",
            encoding="utf-8",
        )
        (custom / "of-my-own.md").write_text(
            "---\nid: of-my-own\nname: 我的 Skill\ncategory: tone\npriority: 80\n"
            "readonly: true\n---\n\n## Principles\n- 自定义写作要求\n",
            encoding="utf-8",
        )
        skills = list_skills(self.data_dir)
        self.assertEqual(
            [skill.id for skill in skills],
            [
                "strict-data-fidelity",
                "academic-plain-deai",
                "stem-symbol-unit",
                "figure-table-ref",
                "deep-error-analysis",
                "of-my-own",
            ],
        )
        strict = skills[0]
        self.assertTrue(strict.readonly)
        self.assertIn("[待补充: 示波器型号]", strict.raw_markdown)
        self.assertTrue(strict.principles)
        self.assertTrue(strict.prohibitions)
        self.assertFalse(skills[-1].readonly)
        self.assertEqual(skills[-1].principles, ["自定义写作要求"])

    def test_builtin_templates_are_usable_catalog_assets(self):
        from PIL import Image
        from docx import Document

        from backend.core.catalog import list_templates
        from backend.core.initialization import initialize_data

        initialize_data(self.data_dir)
        items = list_templates(self.data_dir)
        self.assertEqual(
            [(item.id, item.engine, item.layout_type) for item in items],
            [("builtin_docx_table", "docx", "table"), ("builtin_latex_paper", "latex", "paper")],
        )
        self.assertTrue(all(item.readonly for item in items))
        for item in items:
            pdf_path = self.data_dir / item.preview_url.split("?", 1)[0].removeprefix("/static/")
            self.assertTrue(pdf_path.read_bytes().startswith(b"%PDF-"))
            self.assertGreater(item.synced_mtime, 0)
            preview_path = self.data_dir / item.thumbnail_url.removeprefix("/static/")
            with Image.open(preview_path) as preview:
                self.assertEqual(preview.format, "PNG")
                preview.verify()
        docx = Document(self.data_dir / "templates/builtin/builtin_docx_table.docx")
        self.assertEqual(len(docx.tables), 2)
        self.assertEqual(docx.styles["LabReport Data Table"].name, "LabReport Data Table")
        self.assertIn("{{p objective.rendered_blocks }}", docx.tables[1].cell(0, 1).text)
        self.assertIn("{{ title }}", [paragraph.text for paragraph in docx.paragraphs])

        latex_path = self.data_dir / "templates/builtin/builtin_latex_paper.tex.j2"
        self.assertTrue(latex_path.is_file())

    def test_builtin_docx_keeps_outer_table_grid_when_inserting_a_wider_table(self):
        from docx import Document

        from backend.core.docx_renderer import render_docx
        from backend.core.initialization import initialize_data
        from backend.core.schemas import LabReportDraft

        initialize_data(self.data_dir)
        draft = LabReportDraft.model_validate({
            "draft_id": "nested-table",
            "title": "实验报告",
            "data_analysis": {"tables": [{
                "table_id": "tbl_1",
                "caption": "表 1 测量值",
                "headers": ["A", "B", "C"],
                "rows": [["1", "2", "3"]],
            }]},
        })
        output = self.data_dir / "outputs/report.docx"
        template = self.data_dir / "templates/builtin/builtin_docx_table.docx"
        render_docx(draft, template, output, {})

        section_table = Document(output).tables[1]
        self.assertEqual(len(section_table.columns), 2)
        data_table = section_table.cell(4, 1).tables[0]
        self.assertEqual([cell.text for cell in data_table.rows[1].cells], ["1", "2", "3"])


if __name__ == "__main__":
    unittest.main()
