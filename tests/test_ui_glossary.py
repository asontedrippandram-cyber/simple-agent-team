"""Static glossary enforcement test for ui/*.html and ui/*.js (UX_OPTIMIZATION_PLAN §2, Stage 3-B)."""

from __future__ import annotations

import html.parser
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UI_DIR = ROOT / "ui"

# Deprecated terms from docs/UX_OPTIMIZATION_PLAN.md §2
SUBSTRING_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("新任务", re.compile(r"(?<![建更])新任务")),
    ("启动任务", re.compile(r"启动任务")),
    ("用此方案新建任务", re.compile(r"用此方案新建任务")),
    ("验证计划", re.compile(r"验证计划")),
    ("放行", re.compile(r"放行")),
    ("实时动态", re.compile(r"实时动态")),
    ("运行记录", re.compile(r"运行记录")),
    ("实时实况", re.compile(r"实时实况")),
    ("只读实况", re.compile(r"只读实况")),
    ("归档并清空", re.compile(r"归档并清空")),
    ("重置", re.compile(r"重置")),
    ("调整模型", re.compile(r"调整模型")),
]

# Standalone deprecated terms: match when appearing as the whole label or inside 「…」 quotes
STANDALONE_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("继续（单独出现）", re.compile(r"^(?:继续)$|「继续」")),
    ("日志（单独出现）", re.compile(r"^(?:日志|查看日志|查看完整日志)$|「日志」|请查看日志")),
    ("调整（单独出现）", re.compile(r"^(?:调整)$|「调整」")),
]

USER_FACING_ATTRS = frozenset({"title", "placeholder", "aria-label"})


_REGEX_BEFORE_KEYWORDS = frozenset(
    {"return", "case", "throw", "typeof", "void", "delete", "in", "of", "new", "else", "do", "yield", "await"}
)
_REGEX_BEFORE_PUNCT = frozenset("([{:;,=!?&|^~+-*%<>")


def _extract_js_strings(code: str) -> list[tuple[int, str]]:
    """Extract string literals from JS code, ignoring comments, regex literals, and identifiers."""
    results: list[tuple[int, str]] = []
    i, n = 0, len(code)
    line = 1
    can_start_regex = True
    while i < n:
        ch = code[i]
        if ch == "\n":
            line += 1
            i += 1
            continue
        if ch.isspace():
            i += 1
            continue
        # Line comment
        if ch == "/" and i + 1 < n and code[i + 1] == "/":
            nl = code.find("\n", i + 2)
            if nl == -1:
                break
            line += 1
            i = nl + 1
            continue
        # Block comment
        if ch == "/" and i + 1 < n and code[i + 1] == "*":
            end = code.find("*/", i + 2)
            if end == -1:
                break
            line += code.count("\n", i, end + 2)
            i = end + 2
            continue
        # Regex literal (/pattern/flags) — properly skip character classes [...] containing quotes
        if ch == "/" and can_start_regex:
            i += 1
            in_class = False
            while i < n:
                c = code[i]
                if c == "\\":
                    if i + 1 < n and code[i + 1] == "\n":
                        line += 1
                    i += 2
                    continue
                if c == "[":
                    in_class = True
                elif c == "]":
                    in_class = False
                elif c == "/" and not in_class:
                    i += 1
                    while i < n and code[i].isalpha():
                        i += 1
                    break
                elif c == "\n":
                    line += 1
                    i += 1
                    break
                i += 1
            can_start_regex = False
            continue
        # Quoted string literal ('...' or "..." or `...`)
        if ch in ('"', "'", "`"):
            quote = ch
            start_line = line
            i += 1
            buf: list[str] = []
            while i < n:
                c = code[i]
                if c == "\\":
                    if i + 1 < n:
                        buf.append(code[i + 1])
                        if code[i + 1] == "\n":
                            line += 1
                        i += 2
                        continue
                if c == quote:
                    i += 1
                    break
                if c == "\n":
                    line += 1
                buf.append(c)
                i += 1
            text = "".join(buf).strip()
            if text:
                results.append((start_line, text))
            can_start_regex = False
            continue
        # Identifier / keyword
        if ch.isalpha() or ch in ("_", "$"):
            start = i
            while i < n and (code[i].isalnum() or code[i] in ("_", "$")):
                i += 1
            word = code[start:i]
            can_start_regex = word in _REGEX_BEFORE_KEYWORDS
            continue
        # Number literal
        if ch.isdigit():
            while i < n and (code[i].isalnum() or code[i] in (".", "_")):
                i += 1
            can_start_regex = False
            continue
        # Punctuation
        if ch in _REGEX_BEFORE_PUNCT:
            can_start_regex = True
        elif ch in (")", "]", "}"):
            can_start_regex = False
        i += 1
    return results


class _HTMLTextExtractor(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[tuple[int, str]] = []
        self._in_style = False
        self._in_script = False
        self._script_buf: list[str] = []
        self._script_line = 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "style":
            self._in_style = True
        elif t == "script":
            self._in_script = True
            self._script_buf = []
            self._script_line = self.getpos()[0]
        else:
            ln = self.getpos()[0]
            for k, v in attrs:
                if k and k.lower() in USER_FACING_ATTRS and v and v.strip():
                    self.items.append((ln, v.strip()))

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "style":
            self._in_style = False
        elif t == "script":
            self._in_script = False
            script_code = "".join(self._script_buf)
            for rel_ln, s in _extract_js_strings(script_code):
                self.items.append((self._script_line + rel_ln - 1, s))
            self._script_buf = []

    def handle_data(self, data: str) -> None:
        if self._in_style:
            return
        if self._in_script:
            self._script_buf.append(data)
            return
        text = data.strip()
        if text:
            self.items.append((self.getpos()[0], text))


def scan_ui_glossary(files: list[Path]) -> list[tuple[Path, int, str, str]]:
    """Return list of (path, line, rule_name, offending_text) for deprecated terms."""
    hits: list[tuple[Path, int, str, str]] = []
    for path in files:
        raw = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".html":
            parser = _HTMLTextExtractor()
            parser.feed(raw)
            snippets = parser.items
        else:
            snippets = _extract_js_strings(raw)
        for lineno, text in snippets:
            for name, pat in SUBSTRING_RULES:
                if pat.search(text):
                    hits.append((path, lineno, name, text))
            for name, pat in STANDALONE_RULES:
                if pat.search(text):
                    hits.append((path, lineno, name, text))
    return hits


class UIGlossaryTest(unittest.TestCase):
    def test_ui_files_have_no_deprecated_terms(self):
        files = sorted([*UI_DIR.glob("*.html"), *UI_DIR.glob("*.js")])
        self.assertTrue(files, "Expected UI files under ui/")
        hits = scan_ui_glossary(files)
        if hits:
            detail = "\n".join(f"  {p.name}:{ln} [{rule}] -> {txt!r}" for p, ln, rule, txt in hits)
            self.fail(f"Deprecated glossary terms found in ui/:\n{detail}")

    def test_glossary_scanner_catches_injected_terms(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            # Comments and IDs must be ignored
            clean_js = base / "clean.js"
            clean_js.write_text(
                '// 放行 实时动态 归档并清空 重置\nconst btn_reset = "新建任务";\nconst ok = "继续任务";\nconst log = "原始日志";\n',
                encoding="utf-8",
            )
            self.assertEqual(scan_ui_glossary([clean_js]), [])

            clean_html = base / "clean.html"
            clean_html.write_text(
                '<!-- 放行 验证计划 --><button id="btn-reset">归档任务</button><button>调整角色</button>',
                encoding="utf-8",
            )
            self.assertEqual(scan_ui_glossary([clean_html]), [])

            # Every deprecated term injected into HTML or JS must be caught
            samples = [
                "新任务",
                "启动任务",
                "用此方案新建任务",
                "验证计划",
                "关联验证计划",
                "放行",
                "实时动态",
                "运行记录",
                "实时实况窗口（只读）",
                "只读实况",
                "归档并清空",
                "重置",
                "调整模型",
                "继续",
                "日志",
                "调整",
            ]
            for term in samples:
                f_js = base / "bad.js"
                f_js.write_text(f'const label = "{term}";\n', encoding="utf-8")
                self.assertTrue(scan_ui_glossary([f_js]), f"JS scanner failed to catch {term!r}")

                f_html = base / "bad.html"
                f_html.write_text(f"<button>{term}</button>\n", encoding="utf-8")
                self.assertTrue(scan_ui_glossary([f_html]), f"HTML scanner failed to catch {term!r}")


if __name__ == "__main__":
    unittest.main()
