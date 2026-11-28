import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.core.doc_com_engine import (
    DocNativeUnavailable, _cell_slots, _inline_slots, _utf16_offset, open_native_doc, scan_doc_slots,
)
from backend.core.errors import ApiError


class _FakeComError(Exception):
    """An Office automation error used to exercise the engine boundary."""


class NativeDocScanTest(unittest.TestCase):
    def test_merged_table_uses_physical_coordinates_and_strips_end_markers(self):
        def cell(row, col, start, text, width=160, *, level=1):
            return SimpleNamespace(
                RowIndex=row, ColumnIndex=col, Width=width, LeftPadding=4, RightPadding=6, NestingLevel=level,
                Range=SimpleNamespace(Text=text, Start=start, Fields=SimpleNamespace(Count=0), InlineShapes=SimpleNamespace(Count=0)),
            )

        items = [cell(1, 1, 10, "示波器\r\x07"), cell(1, 3, 30, "（此处附截图）\r\x07"),
                 cell(1, 1, 50, "nested\r\x07", level=2)]
        table = SimpleNamespace(NestingLevel=1, Range=SimpleNamespace(Cells=items))
        slots = [spec for _, spec in _cell_slots(SimpleNamespace(Tables=[table]), {})]
        self.assertEqual(len(slots), 1)
        self.assertEqual(slots[0].label, "示波器")
        self.assertEqual(slots[0].locator, {"table_idx": 1, "row": 1, "col": 3})
        self.assertTrue(slots[0].accepts_images)
        self.assertAlmostEqual(slots[0].net_width_mm, 138 * 25.4 / 72, places=3)

    def test_multiple_inline_blanks_keep_distinct_utf16_offsets(self):
        text = "😀 姓名：______ 学号：_____"
        items = list(_inline_slots(text))
        self.assertEqual([(label, prefix) for label, prefix, *_ in items], [("姓名", "姓名："), ("学号", "学号：")])
        _, _, start, stop = items[1]
        self.assertEqual(text[start:stop], "_____")
        self.assertEqual(_utf16_offset(text, start), start + 1)

    def test_cover_labels_accept_word_line_breaks_and_keep_raw_anchors(self):
        labels = ["专\r业：", "学 生\v班　级", "学 生\r学　号", "学\n生 姓 名"]
        ranges = [
            SimpleNamespace(
                RowIndex=row, ColumnIndex=column, Width=160, LeftPadding=4, RightPadding=6,
                Range=SimpleNamespace(Text=text + "\r\x07", Start=(row * 2 + column) * 10,
                                      Fields=SimpleNamespace(Count=0), InlineShapes=SimpleNamespace(Count=0)),
            )
            for row, label in enumerate(labels, 1) for column, text in ((1, label), (2, ""))
        ]
        table = SimpleNamespace(Range=SimpleNamespace(Cells=ranges))
        slots = [spec for _, spec in _cell_slots(SimpleNamespace(Tables=[table]), {})]
        self.assertEqual([(slot.label, slot.cover_meta_key, slot.locator["col"]) for slot in slots],
                         list(zip(labels, ["major", "class_name", "student_id", "student_name"], [2] * 4, strict=True)))
        blanks = list(_inline_slots("😀 专\v　业 ：______ 学 生 班　级：_____"))
        self.assertEqual([(label.strip(), prefix) for label, prefix, *_ in blanks],
                         [("专\v　业", "专\v　业 ："), ("学 生 班　级", "学 生 班　级：")])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.legacy = self.root / "sample.doc"
        self.legacy.write_bytes(bytes.fromhex("d0cf11e0a1b11ae1"))
        self.events = []
        self.pythoncom = SimpleNamespace(
            CoInitialize=lambda: self.events.append("init"),
            CoUninitialize=lambda: self.events.append("uninit"),
        )
        self.enterContext(patch("backend.core.doc_com_engine._cancel_com_after", return_value=nullcontext()))

    def editor(self, name="word", *, open_error=None, visible=False):
        doc = SimpleNamespace(ReadOnly=True, Close=lambda **kw: self.events.append((name, "close", kw)))

        def open_doc(_path, **options):
            self.events.append((name, "open", options["ReadOnly"]))
            if open_error:
                raise open_error
            return doc

        app = SimpleNamespace(
            Documents=SimpleNamespace(Count=0, Open=open_doc), Visible=visible,
            Quit=lambda: self.events.append((name, "quit")),
        )
        return app, doc

    def activate(self, editors, dispatch):
        self.enterContext(patch("backend.core.doc_com_engine._registered_com_engines", return_value=editors))
        self.enterContext(patch("backend.core.doc_com_engine._com_runtime", return_value=(self.pythoncom, dispatch, _FakeComError)))

    def test_operation_error_still_closes_before_quitting_and_uninitializing(self):
        app, doc = self.editor()
        dispatch = Mock(return_value=app)
        self.activate((("Word.Application", "Microsoft Word"),), dispatch)
        with self.assertRaisesRegex(ValueError, "body failed"), open_native_doc(self.legacy, read_only=True) as session:
            self.assertEqual(session, (app, doc))
            self.assertFalse(app.Visible)
            self.assertEqual(app.DisplayAlerts, 0)
            self.assertFalse(app.ScreenUpdating)
            self.assertEqual(app.AutomationSecurity, 3)
            raise ValueError("body failed")
        dispatch.assert_called_once_with("Word.Application")
        self.assertEqual(self.events, ["init", ("word", "open", True), ("word", "close", {"SaveChanges": False}), ("word", "quit"), "uninit"])

    def test_existing_visible_application_is_not_quit_and_wps_is_tried(self):
        running, _ = self.editor(visible=True)
        wps, expected = self.editor("wps")
        dispatch = Mock(side_effect=[running, wps])
        self.activate((("Word.Application", "Microsoft Word"), ("KWPS.Application", "WPS")), dispatch)
        with open_native_doc(self.legacy, read_only=True) as (_, opened):
            self.assertIs(opened, expected)
        self.assertEqual([call.args[0] for call in dispatch.call_args_list], ["Word.Application", "KWPS.Application"])
        self.assertEqual(self.events, ["init", ("wps", "open", True), ("wps", "close", {"SaveChanges": False}), ("wps", "quit"), "uninit"])

    def test_application_failure_is_unavailable_but_bad_document_is_invalid(self):
        dispatch = Mock(side_effect=_FakeComError("program unavailable"))
        self.activate((("Word.Application", "Microsoft Word"),), dispatch)
        with self.assertRaises(DocNativeUnavailable):
            scan_doc_slots(self.legacy)
        app, _ = self.editor(open_error=_FakeComError("corrupt file"))
        dispatch.side_effect = None
        dispatch.return_value = app
        with self.assertRaises(ApiError) as error:
            scan_doc_slots(self.legacy)
        self.assertEqual(error.exception.code, "INVALID_DOC")
        self.assertEqual(self.events[-2:], [("word", "quit"), "uninit"])
