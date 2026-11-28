from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from docx import Document
from docx.oxml.ns import qn
from lxml import etree
from PIL import Image

from backend.core.errors import ApiError


_VML = "urn:schemas-microsoft-com:vml"
_OFFICE = "urn:schemas-microsoft-com:office:office"
_RELATIONSHIP = "http://schemas.openxmlformats.org/package/2006/relationships"
_RELATIONSHIP_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/oleObject"
_CONTENT_TYPE = "http://schemas.openxmlformats.org/package/2006/content-types"
_OLE_PATH = "word/embeddings/oleObject1.bin"
_PICTURE_PATH = "word/media/image1.png"
_SHAPE_ID = "_x0000_i1025"
_SHAPE_STYLE = "width:75pt;height:30pt"


def _write_preview_fixture(source, *, with_preview=True, shape_link=None):
    picture = BytesIO()
    Image.new("RGB", (100, 40), "navy").save(picture, format="PNG")
    picture.seek(0)
    document = Document()
    document.add_paragraph("学院实验报告")
    document.add_paragraph("姓名：______")
    run = document.add_paragraph().add_run()
    picture_shape = run.add_picture(picture)
    image_id = picture_shape._inline.graphic.graphicData.pic.blipFill.blip.embed
    drawing = run._r.find(qn("w:drawing"))
    legacy = etree.Element(qn("w:object"))
    etree.SubElement(legacy, f"{{{_VML}}}shapetype", id="_x0000_t75", coordsize="21600,21600")
    shape = etree.SubElement(legacy, f"{{{_VML}}}shape", id=_SHAPE_ID, type="#_x0000_t75", style=_SHAPE_STYLE)
    shape.set(f"{{{_OFFICE}}}ole", "")
    if shape_link is not None:
        shape.set("href", shape_link)
    if with_preview:
        etree.SubElement(shape, f"{{{_VML}}}imagedata").set(qn("r:id"), image_id)
    ole = etree.SubElement(legacy, f"{{{_OFFICE}}}OLEObject", Type="Embed", ProgID="PBrush", ShapeID=_SHAPE_ID)
    ole.set(qn("r:id"), "rId99")
    run._r.replace(drawing, legacy)

    zipped = BytesIO()
    document.save(zipped)
    with ZipFile(zipped) as original, ZipFile(source, "w", ZIP_DEFLATED) as result:
        for name in original.namelist():
            body = original.read(name)
            if name == "word/_rels/document.xml.rels":
                root = etree.fromstring(body)
                etree.SubElement(root, f"{{{_RELATIONSHIP}}}Relationship", Id="rId99",
                                 Type=_RELATIONSHIP_TYPE, Target="embeddings/oleObject1.bin")
                body = etree.tostring(root)
            elif name == "[Content_Types].xml":
                root = etree.fromstring(body)
                etree.SubElement(root, f"{{{_CONTENT_TYPE}}}Override", PartName="/" + _OLE_PATH,
                                 ContentType="application/vnd.openxmlformats-officedocument.oleObject")
                body = etree.tostring(root)
            result.writestr(name, body)
        result.writestr(_OLE_PATH, b"inert payload for preview-removal test")
    return image_id


class DocxStaticPreviewTest(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.source = self.root / "旧版模板.docx"
        self.destination = self.root / "静态模板.docx"

    def test_embedded_picture_becomes_static_without_changing_original_or_geometry(self):
        from backend.core.docx_template import _validate_package, flatten_legacy_ole_previews

        image_id = _write_preview_fixture(self.source)
        original = self.source.read_bytes()

        self.assertEqual(flatten_legacy_ole_previews(self.source, self.destination), 1)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(_validate_package(self.destination), 0)

        with ZipFile(self.source) as input_doc, ZipFile(self.destination) as output_doc:
            self.assertNotIn(_OLE_PATH, output_doc.namelist())
            self.assertEqual(output_doc.read(_PICTURE_PATH), input_doc.read(_PICTURE_PATH))
            relationships = etree.fromstring(output_doc.read("word/_rels/document.xml.rels"))
            self.assertIsNone(relationships.find(f"{{{_RELATIONSHIP}}}Relationship[@Id='rId99']"))
            content_types = etree.fromstring(output_doc.read("[Content_Types].xml"))
            self.assertIsNone(content_types.find(f"{{{_CONTENT_TYPE}}}Override[@PartName='/{_OLE_PATH}']"))
            body = etree.fromstring(output_doc.read("word/document.xml"))
            self.assertIsNone(body.find(f".//{qn('w:object')}"))
            shape = body.find(f".//{qn('w:pict')}/{{{_VML}}}shape")
            self.assertIsNotNone(shape)
            self.assertEqual(shape.get("style"), _SHAPE_STYLE)
            self.assertEqual(shape.find(f"{{{_VML}}}imagedata").get(qn("r:id")), image_id)

    def test_object_with_no_preview_remains_rejected(self):
        from backend.core.docx_template import _validate_package, flatten_legacy_ole_previews

        _write_preview_fixture(self.source, with_preview=False)

        self.assertEqual(flatten_legacy_ole_previews(self.source, self.destination), 0)
        self.assertFalse(self.destination.exists())
        with self.assertRaises(ApiError) as rejected:
            _validate_package(self.source)
        self.assertEqual(rejected.exception.code, "INVALID_TEMPLATE")

    def test_linked_shape_is_not_copied_into_the_static_template(self):
        from backend.core.docx_template import flatten_legacy_ole_previews

        _write_preview_fixture(self.source, shape_link="https://example.invalid/legacy-object")

        self.assertEqual(flatten_legacy_ole_previews(self.source, self.destination), 0)
        self.assertFalse(self.destination.exists())

    def test_template_import_keeps_fillable_name_and_original_preview(self):
        from backend.core.initialization import initialize_data
        from backend.core.schemas import AppSettings
        from backend.core.template_parser import import_template

        image_id = _write_preview_fixture(self.source)
        data = self.root / "data"
        initialize_data(data)

        from backend.core.doc_com_engine import DocNativeUnavailable

        def converted_by_office(_, destination, *, allow_com):
            self.assertFalse(allow_com)
            destination.write_bytes(self.source.read_bytes())

        with patch("backend.core.template_parser.scan_doc_slots", side_effect=DocNativeUnavailable()), \
                patch("backend.core.template_parser.find_soffice", return_value="soffice"), \
                patch("backend.core.template_parser.convert_legacy_doc", side_effect=converted_by_office), \
                patch("backend.core.template_parser.preview_docx", return_value=[]):
            imported = import_template(data, "旧版模板.doc", "实验报告", bytes.fromhex("d0cf11e0a1b11ae1"), AppSettings())

        self.assertEqual(imported.original_ext, "doc")
        self.assertEqual(imported.mode, "template_slots")
        self.assertIn("姓名", [slot.label for slot in imported.slots_schema])
        self.assertTrue(any("静态外观" in warning for warning in imported.warnings))
        saved = data / "templates" / "imports" / imported.temp_id / "source.docx"
        with ZipFile(saved) as archive:
            body = etree.fromstring(archive.read("word/document.xml"))
            picture = body.find(f".//{qn('w:pict')}/{{{_VML}}}shape/{{{_VML}}}imagedata")
            self.assertIsNotNone(picture)
            self.assertEqual(picture.get(qn("r:id")), image_id)
