import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from backend.core.catalog import list_skills
from backend.core.errors import ApiError
from backend.core.initialization import initialize_data
from backend.core.schemas import CoursePreset, LabReportDraft, SkillUpsertRequest


class AssetStoreTests(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        initialize_data(self.data)

    def test_draft_overwrite_preserves_creation_date_and_replaces_client_update_time(self):
        from backend.core.asset_store import get_draft, save_draft

        original = {"draft_id": "legacy", "title": "原始草稿", "created_at": "2026-01-01T10:30:00"}
        (self.data / "drafts/legacy.json").write_text(json.dumps(original), encoding="utf-8")
        edited = LabReportDraft(draft_id="legacy", title="修订草稿", created_at="wrong", updated_at="wrong")

        saved = save_draft(self.data, "legacy", edited)

        self.assertEqual(saved, get_draft(self.data, "legacy"))
        self.assertEqual(saved.title, "修订草稿")
        self.assertEqual(saved.created_at, "2026-01-01T10:30:00")
        self.assertNotEqual(saved.updated_at, "wrong")
        self.assertEqual(edited.updated_at, "wrong")
        with self.assertRaises(ApiError) as mismatch:
            save_draft(self.data, "different-id", edited)
        self.assertEqual(mismatch.exception.status_code, 400)

    def test_draft_history_orders_by_instant_and_combines_successful_formats(self):
        from backend.core.asset_store import list_drafts

        for draft_id, date in (("older", "2026-11-26T09:00:00+08:00"), ("newer", "2026-11-26T03:00:00Z")):
            draft = {
                "draft_id": draft_id, "title": draft_id, "updated_at": date,
                "steps": [{"step_id": "s1", "step_title": "实测", "description": "",
                           "figures": [{"img_id": img_id, "caption": "图注"} for img_id in ("A", "A", "B")]}],
            }
            (self.data / f"drafts/{draft_id}.json").write_text(json.dumps(draft), encoding="utf-8")
        (self.data / "drafts/damaged.json").write_text("{", encoding="utf-8")
        for index, (draft_id, formats) in enumerate((
            ("newer", ["docx"]), ("newer", ["pdf", "docx", "tex"]), ("older", ["tex"]),
        )):
            export = self.data / f"outputs/export_{index}"
            export.mkdir()
            for extension in formats:
                (export / f"report.{extension}").touch()
            (export / ".export.json").write_text(json.dumps({"draft_id": draft_id, "formats": formats}))
        (self.data / "outputs/export_legacy").mkdir()

        with self.assertLogs("backend.core.asset_store", level="WARNING"):
            newer, older = list_drafts(self.data)

        self.assertEqual([newer.draft_id, older.draft_id], ["newer", "older"])
        self.assertEqual(newer.template_name, "表格式实验报告")
        self.assertEqual(newer.img_count, 2)
        self.assertEqual(newer.formats, ["pdf", "docx", "tex"])
        self.assertEqual(older.formats, ["tex"])

    def test_draft_deletion_keeps_uploads_and_published_files(self):
        from backend.core.asset_store import delete_draft, get_draft, save_draft

        draft = LabReportDraft(draft_id="remove-me", title="删除草稿")
        save_draft(self.data, draft.draft_id, draft)
        image = self.data / "drafts/uploads/img_1.png"
        export = self.data / "outputs/old-report.docx"
        image.touch()
        export.touch()

        delete_draft(self.data, draft.draft_id)

        self.assertTrue(image.is_file())
        self.assertTrue(export.is_file())
        with self.assertRaises(ApiError) as missing:
            get_draft(self.data, draft.draft_id)
        self.assertEqual(missing.exception.status_code, 404)

    def test_skill_catalog_reads_raw_markdown_and_explicit_form_fields(self):
        from backend.core.asset_store import create_skill, delete_skill, update_skill

        body = "\r\n## 核心原则\r\n- 保持测量顺序\r\n\r\n## 禁止行为\r\n- 禁止捏造读数\r\n"
        created = create_skill(self.data, SkillUpsertRequest(
            name="顺序: 说明", category="fidelity", principles=["以表单为准"],
            example_good="测量值\n---\n记录顺序", raw_markdown=body,
        ))
        updated = update_skill(self.data, created.id, SkillUpsertRequest(name="复核顺序"))
        catalog = {skill.id: skill for skill in list_skills(self.data)}

        self.assertEqual(updated, catalog[created.id])
        self.assertEqual(updated.name, "复核顺序")
        self.assertEqual(updated.category, "fidelity")
        self.assertEqual(updated.raw_markdown, body)
        self.assertEqual(updated.principles, ["以表单为准"])
        self.assertEqual(updated.prohibitions, ["禁止捏造读数"])
        self.assertEqual(updated.example_good, "测量值\n---\n记录顺序")
        self.assertEqual(updated.priority, 60)
        delete_skill(self.data, created.id)
        self.assertNotIn(created.id, {skill.id for skill in list_skills(self.data)})

    def test_skill_lookup_uses_metadata_id_and_protects_builtin_and_custom_ids(self):
        from backend.core.asset_store import delete_skill, update_skill

        custom_path = self.data / "skills/custom/old-filename.md"
        custom_path.write_bytes(
            "---\nid: older-skill\nname: 旧名称\ncategory: tone\n---\n\n旧内容\n".encode("utf-8"),
        )
        with self.assertRaises(ApiError) as readonly:
            delete_skill(self.data, "strict-data-fidelity")
        self.assertEqual(readonly.exception.status_code, 403)
        with self.assertRaises(ApiError) as rename:
            update_skill(self.data, "older-skill", SkillUpsertRequest(id="different", name="新名称"))
        self.assertEqual(rename.exception.status_code, 400)

        updated = update_skill(self.data, "older-skill", SkillUpsertRequest(name="新名称"))

        self.assertEqual(updated.name, "新名称")
        self.assertEqual(updated.raw_markdown, "\n旧内容\n")
        self.assertIn("新名称", custom_path.read_text(encoding="utf-8"))

    def test_skill_creation_with_same_id_is_serialized(self):
        from backend.core.asset_store import create_skill

        def create(index):
            try:
                return create_skill(self.data, SkillUpsertRequest(id="one-id", name=str(index))).name
            except ApiError as error:
                return error.status_code

        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(create, range(8)))

        names = [outcome for outcome in outcomes if isinstance(outcome, str)]
        self.assertEqual(outcomes.count(409), 7)
        self.assertEqual(len(names), 1)
        skill, = [item for item in list_skills(self.data) if item.id == "one-id"]
        self.assertEqual(skill.name, names[0])

    def test_preset_upsert_keeps_references_and_validates_ids(self):
        from backend.core.asset_store import delete_preset, list_presets, save_preset

        preset = CoursePreset.model_validate({
            "preset_id": "course_rc", "name": "电路实验", "template_id": "builtin_latex_paper",
            "generation_options": {"include_formulas": False}, "skill_ids": ["strict-data-fidelity"],
            "context_ids": ["ctx_1"], "cover_meta": {"student_name": "示例学生"},
        })
        save_preset(self.data, preset)
        modified = preset.model_copy(update={"name": "电路基础实验"})
        save_preset(self.data, modified)

        self.assertEqual(list_presets(self.data), [modified])
        for preset_id in ("../outside", "AUX", "lPt3"):
            with self.subTest(preset_id=preset_id), self.assertRaises(ApiError) as invalid:
                save_preset(self.data, preset.model_copy(update={"preset_id": preset_id}))
            self.assertEqual(invalid.exception.status_code, 400)
        delete_preset(self.data, preset.preset_id)
        self.assertEqual(list_presets(self.data), [])

    @unittest.skipUnless(os.name == "nt", "Windows uses case-insensitive filenames by default")
    def test_windows_snapshot_ids_cannot_address_another_id_by_different_case(self):
        from backend.core.asset_store import delete_draft, delete_preset, get_draft, list_presets, save_draft, save_preset

        draft = LabReportDraft(draft_id="draft_lower", title="草稿")
        preset = CoursePreset(preset_id="preset_lower", name="课程", template_id="builtin_docx_table")
        saved = save_draft(self.data, draft.draft_id, draft)
        save_preset(self.data, preset)

        with self.assertRaises(ApiError) as wrong_draft:
            delete_draft(self.data, "DRAFT_LOWER")
        self.assertEqual(wrong_draft.exception.status_code, 404)
        with self.assertRaises(ApiError) as wrong_preset:
            delete_preset(self.data, "PRESET_LOWER")
        self.assertEqual(wrong_preset.exception.status_code, 404)
        with self.assertRaises(ApiError) as conflicting_preset:
            save_preset(self.data, preset.model_copy(update={"preset_id": "PRESET_LOWER"}))
        self.assertEqual(conflicting_preset.exception.status_code, 409)
        self.assertEqual(get_draft(self.data, draft.draft_id), saved)
        self.assertEqual(list_presets(self.data), [preset])
