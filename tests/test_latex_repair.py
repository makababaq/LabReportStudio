import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

from backend.core.errors import ApiError
from backend.core.schemas import AppSettings, ExportResponse, FixLatexRequest, LatexErrorDetail


BROKEN = (
    "\\documentclass{article}\n\\usepackage{graphicx}\n\\begin{document}\n"
    "需要保留的实验记录。\n测量值：f_c\n\\includegraphics{figures/img_1.jpg}\n\\end{document}\n"
)


def compile_error(source, message="Missing $ inserted"):
    return LatexErrorDetail(error_line=5, error_summary=message, log_tail=f"! {message}\nl.5", broken_tex=source)


def model_completion(replacement, line=5):
    return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(
        refusal=None,
        content=json.dumps({"start_line": line, "end_line": line, "replacement": replacement,
                            "diff_summary": "修正测量值的排版。"}, ensure_ascii=False),
    ))])


class LatexRepairTest(unittest.TestCase):
    def setUp(self):
        from backend.core.latex_repair import fix_latex_export, save_latex_failure

        self.fix, self.save = fix_latex_export, save_latex_failure
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = AppSettings(api_key="fixture-test-key-not-for-prompt", refine_model="repair-model")
        self.formats = ["docx", "tex", "pdf"]
        self.error = self.seed_failure(BROKEN)
        self.export = Mock(return_value=None)
        self.publish = Mock(return_value=ExportResponse(status="success", files=[
            {"format": "pdf", "filename": "report.pdf", "path": str(self.data / "report.pdf"),
             "size_bytes": 50, "download_url": "http://test/static/outputs/export_1/report.pdf"},
        ]))
        self.openai = self.enterContext(patch("backend.core.latex_repair.OpenAI"))
        self.completion = self.openai.return_value.__enter__.return_value.chat.completions.create

    def seed_failure(self, source):
        error = compile_error(source)
        with tempfile.TemporaryDirectory() as working:
            staging = Path(working)
            (staging / "report.tex").write_bytes(source.encode("utf-8"))
            (staging / "figures").mkdir()
            image = staging / "figures" / "img_1.jpg"
            Image.new("RGB", (8, 8), "red").save(image)
            self.figure_bytes = image.read_bytes()
            (staging / "figures" / "private.txt").write_text("private workbook", encoding="utf-8")
            self.save(self.data, "draft_test", staging, self.formats, error)
        return error

    def repair(self, expected_error=None, attempt=1, **override):
        failure = expected_error or self.error
        request = {"draft_id": "draft_test", "broken_tex": failure.broken_tex, "error_log": failure.log_tail,
                   "attempt": attempt} | override
        return self.fix(self.data, self.settings, FixLatexRequest(**request), self.export, self.publish)

    def test_repair_uses_saved_source_images_and_settings_after_original_staging_is_removed(self):
        replacement = "测量值：$f_c$"
        self.completion.return_value = model_completion(replacement)

        def compile_report(staging, formats):
            self.assertEqual((staging / "report.tex").read_text(encoding="utf-8"), BROKEN.replace("测量值：f_c", replacement))
            self.assertEqual([path.name for path in (staging / "figures").iterdir()], ["img_1.jpg"])
            self.assertEqual((staging / "figures" / "img_1.jpg").read_bytes(), self.figure_bytes)
            self.assertEqual(formats, ["docx", "tex", "pdf"])

        self.export.side_effect = compile_report
        result = self.repair()
        self.assertEqual(result.fixed_tex, BROKEN.replace("测量值：f_c", replacement))
        self.assertEqual(result.export_result, self.publish.return_value)
        self.assertEqual(result.diff_summary, "修正测量值的排版。")
        self.publish.assert_called_once()
        self.assertEqual(self.repair(), result)
        self.export.assert_called_once()
        self.completion.assert_called_once()
        kwargs = self.completion.call_args.kwargs
        self.assertEqual(kwargs["model"], "repair-model")
        self.assertEqual(kwargs["response_format"], {"type": "json_object"})
        self.assertEqual(self.openai.call_args.kwargs["max_retries"], 0)
        prompt = kwargs["messages"][-1]["content"]
        self.assertIn("测量值：f_c", prompt)
        self.assertIn("Missing $ inserted", prompt)
        self.assertNotIn("test-key-not-for-prompt", prompt)
        self.assertNotIn("private workbook", prompt)

    def test_rejects_out_of_order_or_altered_error_without_calling_model_or_compiler(self):
        for override in ({"attempt": 2}, {"broken_tex": "caller-supplied source"}, {"error_log": "caller-supplied log"}):
            with self.subTest(override=override), self.assertRaises(ApiError) as raised:
                self.repair(**override)
            self.assertEqual(raised.exception.status_code, 409)
        self.completion.assert_not_called()
        self.export.assert_not_called()

    def test_compile_failure_is_the_authoritative_input_for_the_following_round(self):
        patched = BROKEN.replace("测量值：f_c", "测量值：$f_c$")
        following_error = compile_error(patched, "Missing } inserted")
        self.completion.side_effect = [model_completion("测量值：$f_c$"), model_completion("测量值：$f_{c}$")]
        self.export.side_effect = [following_error, None]

        first = self.repair()
        self.assertEqual(first.export_result, ExportResponse(status="error", latex_error=following_error))
        self.publish.assert_not_called()
        with self.assertRaises(ApiError):
            self.repair(attempt=2)
        second = self.repair(following_error, attempt=2)
        self.assertEqual(second.export_result.status, "success")
        self.assertIn("测量值：$f_{c}$", second.fixed_tex)
        self.assertIn("Missing } inserted", self.completion.call_args.kwargs["messages"][-1]["content"])
        self.assertEqual(self.completion.call_count, 2)

    def test_repair_refuses_to_change_code_and_preserves_its_line_endings(self):
        code = "\\begin{Verbatim}[breaklines=true, breakanywhere=true, frame=single, fontsize=\\small]\n"
        code += "    int pin = 1; // 中文注释\r\n    use_pin(pin);\r\n\\end{Verbatim}\n"
        source = BROKEN.replace("\\includegraphics", code + "\\includegraphics")
        failure = self.seed_failure(source)
        self.completion.side_effect = [model_completion("    int irq = 1; // 中文注释", line=7), model_completion("测量值：$f_c$")]

        rejected = self.repair(failure)
        self.assertEqual(rejected.fixed_tex, source)
        self.assertEqual(rejected.export_result.status, "error")
        self.export.assert_not_called()

        def compile_report(staging, formats):
            self.assertIn(code.encode("utf-8"), (staging / "report.tex").read_bytes())

        self.export.side_effect = compile_report
        repaired = self.repair(failure, attempt=2)
        self.assertEqual(repaired.export_result.status, "success")
        self.assertIn(code, repaired.fixed_tex)

    def test_rejected_patches_advance_attempt_without_compiling_and_duplicates_are_cached(self):
        self.completion.side_effect = [
            model_completion(r"\input{unrelated-file}"),
            model_completion("changes preamble outside the error window", line=1),
            model_completion(r"% \includegraphics{figures/img_1.jpg}", line=6),
        ]
        for attempt in range(1, 4):
            result = self.repair(attempt=attempt)
            self.assertEqual(result.fixed_tex, BROKEN)
            self.assertEqual(result.export_result, ExportResponse(status="error", latex_error=self.error))
            self.assertTrue(result.diff_summary)
            self.assertEqual(self.repair(attempt=attempt), result)
        self.assertEqual(self.completion.call_count, 3)
        self.export.assert_not_called()
        self.publish.assert_not_called()

    def test_interrupted_round_keeps_its_reservation_and_can_be_recovered(self):
        self.completion.side_effect = [KeyboardInterrupt, model_completion("测量值：$f_c$")]
        with self.assertRaises(KeyboardInterrupt):
            self.repair()
        recovered = self.repair()
        self.assertEqual(recovered.export_result, ExportResponse(status="error", latex_error=self.error))
        self.completion.assert_called_once()
        self.export.assert_not_called()
        self.assertEqual(self.repair(attempt=2).export_result.status, "success")

    def test_an_overlapping_request_cannot_reserve_another_round(self):
        def return_patch(**_):
            with self.assertRaises(ApiError) as raised:
                self.repair()
            self.assertEqual(raised.exception.code, "LATEX_REPAIR_BUSY")
            return model_completion("测量值：$f_c$")

        self.completion.side_effect = return_patch
        self.assertEqual(self.repair().export_result.status, "success")
        self.completion.assert_called_once()

    def test_model_can_escape_percent_but_cannot_change_numeric_measurements(self):
        source = BROKEN.replace("测量值：f_c", "测量值：-3.1%")
        error = self.seed_failure(source)
        self.completion.side_effect = [
            model_completion(r"测量值：3.1\%"),
            model_completion(r"测量值：-3.1\%"),
        ]
        rejected = self.repair(error)
        self.assertEqual(rejected.fixed_tex, source)
        self.assertEqual(rejected.export_result.status, "error")
        self.export.assert_not_called()

        repaired = self.repair(error, attempt=2)
        self.assertIn(r"测量值：-3.1\%", repaired.fixed_tex)
        self.assertEqual(repaired.export_result.status, "success")
