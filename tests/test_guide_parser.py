import io
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pymupdf
from PIL import Image


class GuideParserTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_pdf_uses_separate_source_and_reads_only_selected_pages(self):
        from backend.core.guide_parser import load_guide_pages, upload_guide

        with pymupdf.open() as document:
            for page_no in range(1, 6):
                document.new_page(width=1800, height=1000).insert_text((40, 60), f"Task {page_no}")
            payload = document.tobytes()
        info = upload_guide(self.root, "Experiment.pdf", payload)
        self.assertEqual((info.file_type, info.page_count), ("pdf", 5))
        folder = self.root / "guides" / info.guide_id
        self.assertEqual(info.pages[1].thumbnail_url, f"/static/guides/{info.guide_id}/page_2.jpg")
        self.assertEqual(info.pages[1].text_excerpt, "Task 2")
        self.assertFalse((self.root / "drafts" / "uploads").exists())
        (folder / "page_4.jpg").unlink()
        selection = SimpleNamespace(guide_id=info.guide_id, selected_pages=[3, 2, 5])
        pages = load_guide_pages(self.root, [selection])
        self.assertEqual([page.page_num for page in pages], [3, 2, 5])
        self.assertEqual([page.text for page in pages], ["Task 3", "Task 2", "Task 5"])
        for page in pages:
            with Image.open(page.image_path) as thumbnail:
                self.assertEqual(thumbnail.format, "JPEG")
                self.assertEqual(max(thumbnail.size), 1024)

    def test_picture_is_a_single_guide_page_with_an_opaque_jpeg(self):
        from backend.core.guide_parser import upload_guide

        data = io.BytesIO()
        Image.new("RGBA", (1600, 350), (0, 0, 0, 0)).save(data, format="PNG")
        guide = upload_guide(self.root, "Experiment.PNG", data.getvalue())
        self.assertEqual((guide.filename, guide.file_type, guide.page_count), ("Experiment.PNG", "png", 1))
        self.assertEqual(guide.pages[0].text_excerpt, "")
        with Image.open(self.root / "guides" / guide.guide_id / "page_1.jpg") as page:
            self.assertEqual(page.size[0], 1024)
            self.assertEqual(page.getpixel((0, 0)), (255, 255, 255))

    def test_invalid_pdf_is_not_published(self):
        from backend.core.errors import ApiError
        from backend.core.guide_parser import upload_guide

        with self.assertRaises(ApiError) as failure:
            upload_guide(self.root, "invalid.pdf", b"not an uploaded PDF")
        self.assertEqual(failure.exception.status_code, 422)
        self.assertEqual(list((self.root / "guides").glob("guide_*")), [])

    def test_native_save_as_fallback_leaves_existing_presentations_open(self):
        from backend.core.guide_parser import _powerpoint_pdf

        source = self.root / "course.pptx"
        target = self.root / "slides.pdf"
        presentation = Mock()
        presentation.ExportAsFixedFormat.side_effect = AttributeError("Unavailable")
        app = SimpleNamespace(
            Presentations=SimpleNamespace(Count=1, Open=Mock(return_value=presentation)),
            AutomationSecurity=2, Quit=Mock(),
        )

        def save_as(destination, file_format):
            self.assertEqual(file_format, 32)
            self.assertEqual(app.AutomationSecurity, 3)
            Path(destination).write_bytes(b"%PDF-1.7")

        presentation.SaveAs.side_effect = save_as
        with patch("backend.core.guide_parser._cancel_com_after", side_effect=lambda seconds: nullcontext()):
            self.assertTrue(_powerpoint_pdf(Mock(return_value=app), "PowerPoint.Application", source, target,
                                            (AttributeError, OSError)))
        app.Presentations.Open.assert_called_once_with(str(source.resolve()), ReadOnly=-1, WithWindow=0)
        presentation.Close.assert_called_once_with()
        app.Quit.assert_not_called()
        self.assertEqual(app.AutomationSecurity, 2)

    def test_powerpoint_fallback_with_real_slides_and_thumbnail_content(self):
        from pptx import Presentation
        from pptx.util import Inches

        from backend.core.guide_parser import load_guide_pages, upload_guide
        from backend.core.system_tools import find_soffice

        if find_soffice() is None:
            self.skipTest("LibreOffice Impress is unavailable")
        slides = Presentation()
        for page_no in range(1, 6):
            slide = slides.slides.add_slide(slides.slide_layouts[6])
            box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(5), Inches(2))
            box.text = f"Visible task {page_no}"
            if page_no == 2:
                picture = io.BytesIO()
                Image.new("RGB", (260, 160), (8, 40, 230)).save(picture, format="PNG")
                slide.shapes.add_picture(io.BytesIO(picture.getvalue()), Inches(4), Inches(3), width=Inches(3))
        data = io.BytesIO()
        slides.save(data)
        with patch("backend.core.guide_parser._convert_powerpoint", return_value=False):
            guide = upload_guide(self.root, "Tasks.pptx", data.getvalue())
        self.assertTrue(any("LibreOffice" in warning for warning in guide.warnings))
        self.assertEqual(guide.page_count, 5)
        pages = load_guide_pages(self.root, [SimpleNamespace(guide_id=guide.guide_id, selected_pages=[2, 3, 5])])
        self.assertEqual([page.text for page in pages], ["Visible task 2", "Visible task 3", "Visible task 5"])
        with Image.open(pages[0].image_path) as preview:
            r, g, b = preview.getpixel((int(preview.width * 0.55), int(preview.height * 0.52)))
            self.assertTrue(b > 175 and r < 40 and g < 80)


if __name__ == "__main__":
    unittest.main()
