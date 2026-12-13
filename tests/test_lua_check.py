import unittest

from lua_check import check_lua_source, lua_check_error


class LuaCheckTests(unittest.TestCase):
    def test_valid_lua_and_luau_passes(self):
        valid = [
            "print('hello')",
            "local function f(x)\n  if x then\n    return x\n  end\nend",
            "--[[ comment ]] local t = {1, 2, 3} for i, v in ipairs(t) do print(v) end",
            "local s = [[long\nstring]] repeat local x = 1 until x == 1",
            # Luau-only syntax must not be rejected by the structural check.
            "local x: number = 1\ntype Vector = {x: number, y: number}\nif x then return end",
        ]
        for source in valid:
            with self.subTest(source=source):
                self.assertTrue(check_lua_source(source)["ok"], check_lua_source(source))

    def test_truncated_script_is_rejected_with_actionable_error(self):
        result = check_lua_source("local function f()\n  if true then\n    print('x')\n")
        self.assertFalse(result["ok"])
        self.assertTrue(any("end" in problem for problem in result["problems"]))
        message = lua_check_error("local function f()\n  print('x')\n", label="Test script")
        self.assertIn("Test script", message)
        self.assertIn("end", message)

    def test_unterminated_string_and_comment_are_rejected(self):
        for source in ("print('oops)", "print(\"oops)", "--[[ never closed", "local s = [==[ open"):
            with self.subTest(source=source):
                self.assertFalse(check_lua_source(source)["ok"])

    def test_unbalanced_delimiters_are_rejected(self):
        self.assertFalse(check_lua_source("local t = {1, 2, 3")["ok"])
        self.assertFalse(check_lua_source("local f = (1 + 2")["ok"])

    def test_repeat_until_mismatch_is_rejected(self):
        result = check_lua_source("repeat local x = 1")
        self.assertFalse(result["ok"])
        self.assertTrue(any("repeat" in problem for problem in result["problems"]))

    def test_non_text_and_empty_sources_are_rejected(self):
        self.assertFalse(check_lua_source(None)["ok"])
        self.assertFalse(check_lua_source("   \n\t")["ok"])


if __name__ == "__main__":
    unittest.main()
