import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from docx import Document


class DocConverterTest(unittest.TestCase):
    def setUp(self):
        from backend.core import doc_converter

        self.converter = doc_converter
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.modern = self.folder / "fixture.docx"
        report = Document()
        report.add_paragraph("实验目的")
        report.save(self.modern)
        self.legacy = self.folder / "source.doc"
        self.legacy.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 512)

    def test_com_tries_word_then_wps_and_closes_both_instances(self):
        word, wps, com, dispatch = Mock(), Mock(), Mock(), Mock()
        for instance in (word, wps):
            instance.Documents.Count = 0
        word.Documents.Open.return_value.SaveAs2.side_effect = OSError("Word save failed")
        wps.Documents.Open.return_value.SaveAs2.side_effect = AttributeError("SaveAs2 unsupported")
        wps.Documents.Open.return_value.SaveAs.side_effect = (
            lambda output, **_: shutil.copyfile(self.modern, output)
        )
        dispatch.side_effect = [word, wps]
        destination = self.folder / "converted.docx"
        with patch.object(self.converter, "_registered_com_engines", return_value=self.converter.COM_ENGINES), \
             patch.object(self.converter, "_com_runtime", return_value=(com, dispatch, OSError)), \
             patch.object(self.converter, "find_soffice", return_value=None):
            self.converter.convert_legacy_doc(self.legacy, destination)

        self.assertEqual(Document(destination).paragraphs[0].text, "实验目的")
        self.assertEqual(dispatch.call_args_list, [call("Word.Application"), call("KWPS.Application")])
        self.assertEqual(com.method_calls, [call.CoInitialize(), call.CoUninitialize()])
        for instance in (word, wps):
            self.assertFalse(instance.Visible)
            self.assertEqual(instance.DisplayAlerts, 0)
            self.assertEqual(instance.AutomationSecurity, 3)
            self.assertFalse(instance.Documents.Open.call_args.kwargs["ConfirmConversions"])
            self.assertTrue(instance.Documents.Open.call_args.kwargs["ReadOnly"])
            instance.Documents.Open.return_value.Close.assert_called_once_with(False)
            instance.Quit.assert_called_once()
        self.assertEqual(wps.Documents.Open.return_value.SaveAs.call_args.kwargs["FileFormat"], 12)

    def test_com_pdf_falls_back_without_opening_or_closing_user_documents(self):
        app, com, dispatch = Mock(), Mock(), Mock()
        app.Documents.Count = 1
        dispatch.return_value = app
        destination = self.folder / "converted.docx"
        with patch.object(self.converter, "_registered_com_engines", return_value=self.converter.COM_ENGINES), \
             patch.object(self.converter, "_com_runtime", return_value=(com, dispatch, OSError)):
            ok = self.converter.try_pdf_to_docx_with_word(self.folder / "source.pdf", destination)
        self.assertFalse(ok)
        self.assertFalse(destination.exists())
        dispatch.assert_called_once_with("Word.Application")
        app.Documents.Open.assert_not_called()
        app.Quit.assert_not_called()
        com.CoUninitialize.assert_called_once()

    def test_pdf_import_accepts_an_editable_docx_from_word_only(self):
        app, com, dispatch = Mock(), Mock(), Mock()
        app.Documents.Count = 0
        dispatch.return_value = app
        document = app.Documents.Open.return_value
        document.SaveAs2.side_effect = lambda output, **_: shutil.copyfile(self.modern, output)
        source = self.folder / "source.pdf"
        destination = self.folder / "converted.docx"
        with patch.object(self.converter, "_registered_com_engines", return_value=self.converter.COM_ENGINES), \
             patch.object(self.converter, "_com_runtime", return_value=(com, dispatch, OSError)):
            self.assertTrue(self.converter.try_pdf_to_docx_with_word(source, destination))
        self.assertEqual(Document(destination).paragraphs[0].text, "实验目的")
        dispatch.assert_called_once_with("Word.Application")
        app.Documents.Open.assert_called_once_with(
            str(source.resolve()), ConfirmConversions=False, ReadOnly=True, AddToRecentFiles=False,
        )
        self.assertEqual(document.SaveAs2.call_args.kwargs["FileFormat"], 12)
        document.Close.assert_called_once_with(False)
        app.Quit.assert_called_once()

    def test_libreoffice_doc_roundtrip_retains_text(self):
        if not self.converter.find_soffice():
            self.skipTest("LibreOffice is needed for the real fallback roundtrip")
        legacy = self.folder / "成稿.doc"
        restored = self.folder / "恢复.docx"
        with patch.object(self.converter, "_registered_com_engines", return_value=()), \
             patch.object(self.converter.subprocess, "run", wraps=subprocess.run) as commands:
            self.converter.convert_to_legacy_doc(self.modern, legacy)
            self.converter.convert_legacy_doc(legacy, restored)
        self.assertEqual(Document(restored).paragraphs[0].text, "实验目的")
        profiles = [run.args[0][1] for run in commands.call_args_list]
        self.assertEqual(len(profiles), 2)
        self.assertNotEqual(*profiles)
        self.assertTrue(all(profile.startswith("-env:UserInstallation=file:///") for profile in profiles))

    def test_environment_status_reports_expected_primary_engine(self):
        with patch.object(self.converter, "_registered_com_engines", return_value=(self.converter.COM_ENGINES[1],)), \
             patch.object(self.converter, "_com_runtime", return_value=(Mock(), Mock(), OSError)), \
             patch.object(self.converter, "find_soffice", return_value="soffice"):
            result = self.converter.doc_converter_status()
        self.assertTrue(result.ok)
        self.assertIn("WPS", result.detail)
