"""End-to-end V1.7 regression using a temporary native Word template and local model fixtures."""

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pymupdf
from docx import Document
from fastapi.testclient import TestClient
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from backend.core.doc_com_engine import clean_paragraph_text, open_native_doc
from backend.core.doc_converter import convert_to_legacy_doc
from backend.core.schemas import AppSettings
from backend.main import create_app


EXPERIMENTS = ("实验一：频谱分析", "实验二：外部中断", "实验三：定时器")
PURPOSE = "一、实验目的"
HEADINGS = {"code": "二、实验内容（程序）", "result": "三、实验结果", "summary": "四、实验小结"}
COVER = {"major": "电子信息工程", "class_name": "实验验收一班", "student_id": "20260000", "student_name": "示例学生"}


def checked(response):
    if not response.is_success:
        raise AssertionError(f"{response.request.method} {response.request.url.path}: {response.status_code} {response.text}")
    return response.json()


def make_template(source: Path) -> None:
    document = Document()
    document.sections[0].header.paragraphs[0].add_run("V17_HEADER_LOCKED")
    document.add_paragraph("实验报告封面")
    cover = document.add_table(rows=2, cols=2)
    cover.style = "Table Grid"
    for row, label in enumerate(("专业", "学生班级")):
        cover.cell(row, 0).paragraphs[0].add_run(label)
    document.add_paragraph("学生学号：__________    学生姓名：__________")

    def heading(text):
        paragraph = document.add_paragraph()
        paragraph.add_run(text).bold = True

    for index, parent in enumerate(EXPERIMENTS, 1):
        document.add_page_break()
        heading(parent)
        heading(PURPOSE)
        document.add_paragraph(f"锁定目的 V17_PURPOSE_{index}，保留原始描述与格式。")
        document.add_paragraph()
        heading(HEADINGS["code"])
        document.add_paragraph("（在此粘贴程序代码）")
        heading(HEADINGS["result"])
        document.add_paragraph()
        heading(HEADINGS["summary"])
        if index != len(EXPERIMENTS):
            document.add_paragraph()
    document.save(source)


def prepare_materials(client: TestClient) -> dict:
    presentation = Presentation()
    for index, parent in enumerate(EXPERIMENTS, 1):
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        text = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(7), Inches(2)).text_frame
        text.text = f"{parent}\nGUIDE_ONLY_V17_{index}\n编写程序并核对对应实验的仿真截图。"
    file = BytesIO()
    presentation.save(file)
    guide = checked(client.post("/api/guides/upload", files={"file": ("三实验指导书.pptx", file.getvalue())}))
    assert guide["page_count"] == 3

    images, codes = [], []
    for index, color in enumerate(("blue", "green", "orange"), 1):
        image = BytesIO()
        Image.new("RGB", (360, 100), color).save(image, "PNG")
        images.extend(checked(client.post("/api/upload/image", files={"files": (f"result_{index}.png", image.getvalue())})))
        code = f"#include <stdint.h>\n// V17_CODE_{index}\nint test_{index}(void) {{ return {index}; }}\n"
        codes.extend(checked(client.post("/api/upload/code", files={"files": (f"exp_{index}.c", code.encode("utf-8"))})))
    return {"guides": [{"guide_id": guide["guide_id"], "selected_pages": [1, 2, 3]}], "images": images, "code_assets": codes}


def build_fixture(template: dict, materials: dict):
    cover_keys = {item["cover_meta_key"] for item in template["slots_schema"] if item["slot_role"] == "cover_meta"}
    assert set(COVER) <= cover_keys, cover_keys
    body_slots = [item for item in template["slots_schema"] if item["slot_role"] in HEADINGS]
    assert len(body_slots) == 9, [(item["label"], item["slot_role"]) for item in template["slots_schema"]]
    assert not any(PURPOSE in item["label"] for item in template["slots_schema"])
    targets = {(item["parent_heading"], item["slot_role"]): item for item in body_slots}
    outline, sections = [], []
    for index, parent in enumerate(EXPERIMENTS, 1):
        for role, heading in HEADINGS.items():
            slot = targets[parent, role]
            assert parent in slot["label"] and heading in slot["label"], slot
            assert slot["locator"]["anchor_text"] == heading, slot
            section_id = f"sub_{index}_{role}"
            image_id = materials["images"][index - 1]["img_id"] if role == "result" else None
            code_id = materials["code_assets"][index - 1]["code_id"] if role == "code" else None
            outline.append({
                "section_id": section_id, "target_slot_id": slot["slot_id"], "title": f"子题 V17_SUB_{index}_{role.upper()}",
                "level": 2, "requirement_summary": {"code": "编写程序", "result": "整理仿真图", "summary": "归纳实验"}[role],
                "assigned_img_ids": [image_id] if image_id else [], "assigned_code_ids": [code_id] if code_id else [],
            })
            sections.append({
                "section_id": section_id,
                "content": "" if role == "code" else f"记录 V17_{role.upper()}_{index}。与原实验条件核对。",
                "figures": [{"img_id": image_id, "caption": f"V17_CAPTION_{index}"}] if image_id else [],
                "code_blocks": [{"code_id": code_id, "code": "", "source_mode": "verbatim"}] if code_id else [],
            })
        if index == 2:
            extra = {**outline[-2], "section_id": "sub_2_result_extra", "title": "补充子题 V17_EXTRA_RESULT",
                     "assigned_img_ids": []}
            outline.insert(-1, extra)
            sections.insert(-1, {"section_id": extra["section_id"], "content": "记录补充仿真。核对变化趋势。"})
    return outline, sections


def verify_native_document(path: Path) -> None:
    with open_native_doc(path, read_only=True) as (_, document):
        entries = []
        for paragraph in document.Paragraphs:
            paragraph_range = paragraph.Range
            text = clean_paragraph_text(paragraph_range.Text)
            if "V17_SUB_" in text:
                assert paragraph.OutlineLevel == 10, text
                assert paragraph_range.ListFormat.ListType == 0, text
            entries.append((text, paragraph_range.Start))
        del paragraph, paragraph_range
        text = [value for value, _ in entries]
        shapes = [shape.Range.Start for shape in document.InlineShapes]
        cover_text = "\n".join(text[:text.index(EXPERIMENTS[0])])
        assert all(value in cover_text for value in COVER.values()), cover_text
        assert len(shapes) == len(EXPERIMENTS), shapes
        assert not any("四、实验小结1" in line for line in text), text
        parent_positions = [text.index(parent) for parent in EXPERIMENTS]
        assert parent_positions == sorted(parent_positions), parent_positions

        for index, start in enumerate(parent_positions, 1):
            end = parent_positions[index] if index < len(parent_positions) else len(text)
            body = text[start:end]
            assert body.count(PURPOSE) == 1 and all(body.count(value) == 1 for value in HEADINGS.values()), body
            boundaries = [body.index(name) for name in (PURPOSE, *HEADINGS.values())] + [len(body)]
            assert boundaries == sorted(boundaries), body
            assert f"锁定目的 V17_PURPOSE_{index}，保留原始描述与格式。" in body[boundaries[0]:boundaries[1]]
            for position, role in enumerate(HEADINGS, 1):
                paragraph_range = body[boundaries[position] + 1:boundaries[position + 1]]
                assembled = " ".join(paragraph_range)
                assert f"V17_SUB_{index}_{role.upper()}" in assembled, paragraph_range
                marker = f"V17_{role.upper()}_{index}"
                assert marker in assembled, (marker, paragraph_range)
                if role == "result":
                    lower = entries[start + boundaries[position]][1]
                    upper = entries[start + boundaries[position + 1]][1]
                    assert sum(lower < shape < upper for shape in shapes) == 1
                    assert f"V17_CAPTION_{index}" in assembled
                    assert ("V17_EXTRA_RESULT" in assembled) == (index == 2)
                if role != "code":
                    assert "#include" not in assembled


def run(root: Path) -> None:
    docx, source = root / "source.docx", root / "source.doc"
    make_template(docx)
    convert_to_legacy_doc(docx, source)
    original = source.read_bytes()
    config = root / "config.json"
    config.write_text(AppSettings(api_key="local-fixture", vision_model="local-fixture").model_dump_json(), encoding="utf-8")
    with TestClient(create_app(root / "data", config)) as client:
        imported = checked(client.post("/api/templates/import", data={"name": "三实验原生验收"},
                                       files={"file": ("三实验.doc", original)}))
        assert imported["engine"] == "doc_native" and imported["layout_mode"] == "fine_slots", imported
        template = checked(client.post("/api/templates/confirm", json={"temp_id": imported["temp_id"], "name": "三实验原生验收"}))
        materials = prepare_materials(client)
        fixture_outline, fixture_sections = build_fixture(template, materials)
        request = {"title": "三实验报告", "template_id": template["id"], **materials}
        dry_run = checked(client.post("/api/draft/plan-outline", json={**request, "dry_run": True}))
        layer_text = " ".join(layer["content"] for layer in dry_run["assembled_prompt_layers"])
        assert "target_slot_id" in layer_text and all(item["slot_id"] in layer_text for item in template["slots_schema"]
                                                        if item["enabled"])
        orphan = [{**fixture_outline[0], "target_slot_id": None}]
        with patch("backend.core.guide_planner.request_json_completion", return_value={"outline": orphan}):
            response = client.post("/api/draft/plan-outline", json=request)
            assert response.status_code == 502, response.text
        with patch("backend.core.guide_planner.request_json_completion", return_value={"outline": fixture_outline}):
            confirmed = checked(client.post("/api/draft/plan-outline", json=request))["outline"]
        assert [section["target_slot_id"] for section in confirmed] == [section["target_slot_id"] for section in fixture_outline]
        generate = {**request, "cover_meta": COVER, "mode": "guide_planned", "outline": confirmed}
        with patch("backend.core.guide_planner.request_json_completion", return_value={"planned_sections": fixture_sections}):
            draft = checked(client.post("/api/draft/generate", json=generate))["draft"]
        assert draft["mode"] == "template_slots" and not draft["planned_sections"], draft
        assert sum(len(slot["sub_items"]) for slot in draft["slots"]) == len(confirmed)
        wrong = [*fixture_sections]
        wrong[-1] = {**wrong[-1], "content": "1 #include\n记录现象。核对读数。"}
        with patch("backend.core.guide_planner.request_json_completion", return_value={"planned_sections": wrong}):
            response = client.post("/api/draft/generate", json=generate)
            assert response.status_code == 502, response.text

        stale_draft = {**draft, "mode": "guide_planned", "slots": [], "planned_sections": [
            {"section_id": "legacy", "title": "禁止追加到末尾", "content": "旧无绑定草稿"},
        ]}
        blocked = client.post("/api/export", json={"draft_id": draft["draft_id"], "template_id": template["id"],
                                                  "formats": ["doc"], "draft": stale_draft})
        assert blocked.status_code == 422, blocked.text

        exported = checked(client.post("/api/export", json={"draft_id": draft["draft_id"], "template_id": template["id"],
                                                            "formats": ["doc", "pdf"], "draft": draft}))
        assert exported["status"] == "success", exported
        files = {item["format"]: client.get(item["download_url"]).content for item in exported["files"]}
        report = root / "report.doc"
        report.write_bytes(files["doc"])
        verify_native_document(report)
        with pymupdf.open(stream=files["pdf"], filetype="pdf") as pdf:
            report_text = "\n".join(page.get_text() for page in pdf)
            assert all(f"V17_CODE_{index}" in report_text for index in range(1, 4)), report_text
            assert "GUIDE_ONLY_V17" not in report_text
            assert sum(len(page.get_image_info()) for page in pdf) == 3
        stored = root / "data" / "templates" / "custom" / template["id"] / "source.doc"
        assert stored.read_bytes() == original == source.read_bytes()
    print("PASS: native cover, locked objectives, nine scoped slots, nested tasks, three result figures, code fragment guard and DOC/PDF export.")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="labreport-v17-native-") as directory:
        run(Path(directory))
