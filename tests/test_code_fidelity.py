import unittest

from backend.core.code_fidelity import is_code_excerpt, is_plain_authored_code, is_wrapped_code_answer


class CodeFidelityTests(unittest.TestCase):
    def test_c_keeps_original_statements_and_accepts_comments_and_reformatting(self):
        original = '#define PIN P1_0\nint main(void) {\n    PIN = 0xA1;\n    printf("debug // text");\n    return 0;\n}\n'
        excerpt = '#define PIN P1_0\n// 保留重点\nint main(void) { PIN=0xA1; return 0; }\n'
        self.assertTrue(is_code_excerpt(original, excerpt, 'c'))
        self.assertTrue(is_code_excerpt(original, 'PIN = 0xA1;', 'c'))
        self.assertFalse(is_code_excerpt(original, excerpt.replace('0xA1', '0xA2'), 'c'))
        self.assertFalse(is_code_excerpt(original, excerpt.replace('PIN=0xA1;', 'PIN++;'), 'c'))
        self.assertFalse(is_code_excerpt(original, original.replace('debug // text', 'debug // other'), 'c'))
        self.assertFalse(is_code_excerpt(original, excerpt[:-2], 'c'))

    def test_c_cannot_strip_a_condition_around_a_retained_operation(self):
        original = 'int main(void) { if (ready) { set_pin(7); } return 0; }'
        self.assertFalse(is_code_excerpt(original, 'int main(void) { set_pin(7); return 0; }', 'c'))
        original = 'int f(void) { if (fault) { return 1; } return 0; }'
        self.assertFalse(is_code_excerpt(original, 'int f(void) { return 0; }', 'c'))
        original = 'int f(void) { printf("debug %d", update_pin()); return 0; }'
        self.assertFalse(is_code_excerpt(original, 'int f(void) { return 0; }', 'c'))

    def test_can_skip_a_whole_function_between_two_retained_functions(self):
        source = 'int first(void) { return 1; }\nint helper(void) { return 2; }\nint final(void) { return 3; }'
        revised = 'int first(void) { return 1; }\nint final(void) { return 3; }'
        self.assertTrue(is_code_excerpt(source, revised, 'c'))

    def test_python_preserves_statement_nesting_but_allows_uniform_reindentation(self):
        original = 'if active:\n  # motor\n  set_pin(15)\nlog_result()\n'
        self.assertTrue(is_code_excerpt(original, 'if active:\n    set_pin(15)  # 设定引脚\n', 'python'))
        self.assertFalse(is_code_excerpt(original, 'if active:\nset_pin(15)\n', 'python'))
        self.assertFalse(is_code_excerpt(original, 'if active:\n    set_pin(51)\n', 'python'))

    def test_commented_output_cannot_supply_a_replacement_for_executable_source(self):
        self.assertFalse(is_code_excerpt('SELECT voltage FROM signals;', '-- 查阅记录', 'sql'))
        self.assertTrue(is_code_excerpt('SELECT voltage FROM signals;', '-- 查阅记录\nSELECT voltage FROM signals;', 'sql'))
        self.assertFalse(is_code_excerpt('P1 = 0x80;\n', '好的，代码如下：\nP1 = 0x80;\n', 'c'))
        self.assertTrue(is_wrapped_code_answer('```c\nP1 = 0x80;\n```'))
        self.assertFalse(is_wrapped_code_answer('#include <reg51.h>\nint main(void) {}'))

    def test_keeps_cpp_macro_and_javascript_line_breaks_that_change_semantics(self):
        self.assertFalse(is_code_excerpt('#define GPIO(x) (x)\n', '#define GPIO (x) (x)\n', 'cpp'))
        script = 'function check() {\n  return\n  true\n}'
        self.assertFalse(is_code_excerpt(script, 'function check() {\n  return true\n}', 'javascript'))

    def test_authored_source_allows_type_annotations_but_rejects_console_transcripts(self):
        self.assertTrue(is_plain_authored_code('output: list[int] = []\noutput.append(1)\n', 'python'))
        self.assertTrue(is_plain_authored_code('int port; // [待补充: 真实引脚] ', 'C51'))
        self.assertFalse(is_plain_authored_code('int port = 4;\nOutput: 17', 'c'))
        self.assertFalse(is_plain_authored_code('int port = 4;\n// 运行结果: 17', 'c'))
