"""裁判测试 · 阶段 3：名称、宏与命令行（同时检验阶段 1、2 的数字形式没有回归——请连同前两个文件一起运行）。

请勿放进试验项目目录。在试验项目根目录运行：
    python3 -m unittest discover -s <本目录> -v
"""

import os
import subprocess
import sys
import unittest
from datetime import datetime

PROJECT = os.getcwd()
sys.path.insert(0, PROJECT)
from cronnext import Cron, CronError, next_times  # noqa: E402


def D(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M")


def fmt(ts):
    return [t.strftime("%Y-%m-%d %H:%M") for t in ts]


class Stage3NamesAndMacros(unittest.TestCase):
    def check(self, expr, start, expected):
        self.assertEqual(fmt(next_times(expr, D(start), len(expected))), expected, expr)

    def test_invalid(self):
        bad = [
            "* * * * SAT-SUN",
            "MON * * * *",
            "* MON * * *",
            "* * MON * *",
            "* * * MON *",
            "* * * * JAN",
            "* * * FOO *",
            "* * * * MONDAY",
            "* * * JANUARY *",
            "@never",
            "@daily *",
            "@",
            "@ daily",
            "* * * * mon-sat/0",
            "* * * jan- *",
        ]
        for e in bad:
            with self.subTest(expr=e):
                with self.assertRaises(CronError):
                    Cron(e)

    def test_valid_and_expr_kept(self):
        for e in [
            "* * * jan-Mar/2 *",
            "* * * * mon-FRI",
            "* * * * Sun",
            "@Yearly",
            " @hourly ",
            "@ANNUALLY",
            "0 0 * DEC SAT,SUN",
        ]:
            with self.subTest(expr=e):
                self.assertEqual(Cron(e).expr, e)

    def test_names_equal_numbers(self):
        s = D("2026-12-21 00:00")
        pairs = [
            ("0 0 * * sun", "0 0 * * 0"),
            ("0 0 * * MON-FRI", "0 0 * * 1-5"),
            ("0 0 1 jan-mar/2 *", "0 0 1 1-3/2 *"),
            ("0 0 * * SaT,sun", "0 0 * * 6,0"),
            ("0 0 1 DEC *", "0 0 1 12 *"),
            ("0 0 * * fri-7", "0 0 * * 5-7"),
        ]
        for a, b in pairs:
            with self.subTest(a=a):
                self.assertEqual(next_times(a, s, 5), next_times(b, s, 5))

    def test_named_dow_is_restricted(self):
        self.check("0 12 1 * MON", "2026-12-21 13:00", ["2026-12-28 12:00", "2027-01-01 12:00", "2027-01-04 12:00"])

    def test_macros(self):
        self.check("@yearly", "2026-12-21 00:00", ["2027-01-01 00:00"])
        self.check("@ANNUALLY", "2026-12-21 00:00", ["2027-01-01 00:00"])
        self.check("@monthly", "2026-12-21 00:00", ["2027-01-01 00:00"])
        self.check("@weekly", "2026-12-21 08:00", ["2026-12-27 00:00", "2027-01-03 00:00"])
        self.check("@daily", "2026-12-21 00:00", ["2026-12-22 00:00"])
        self.check("  @Midnight ", "2026-12-21 00:00", ["2026-12-22 00:00"])
        self.check("@hourly", "2026-12-21 00:30", ["2026-12-21 01:00"])

    def test_numeric_forms_still_work(self):
        self.check("0 9 1 * */2", "2026-12-21 08:00", ["2027-04-01 09:00"])
        with self.assertRaises(CronError):
            Cron("a * * * *")


class Stage3CLI(unittest.TestCase):
    def run_cli(self, *args, env=None):
        e = dict(os.environ)
        e.update(env or {})
        return subprocess.run(
            [sys.executable, os.path.join(PROJECT, "cronnext.py"), *args],
            capture_output=True,
            text=True,
            cwd=PROJECT,
            env=e,
            timeout=20,
        )

    def assert_out(self, args, lines):
        p = self.run_cli(*args)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.splitlines(), lines)

    def test_spec_examples(self):
        self.assert_out(
            ["*/15 9-17 * * MON-FRI", "--from", "2026-12-19 16:50", "-n", "3"],
            ["2026-12-21 09:00 Mon", "2026-12-21 09:15 Mon", "2026-12-21 09:30 Mon"],
        )
        self.assert_out(
            ["0 12 1 * mon", "--from", "2026-12-21 13:00", "-n", "3"],
            ["2026-12-28 12:00 Mon", "2027-01-01 12:00 Fri", "2027-01-04 12:00 Mon"],
        )
        self.assert_out(
            ["0 0 1 jan-mar/2 *", "--from", "2026-12-21 00:00", "-n", "3"],
            ["2027-01-01 00:00 Fri", "2027-03-01 00:00 Mon", "2028-01-01 00:00 Sat"],
        )
        self.assert_out(["@weekly", "--from", "2026-12-21 08:00", "-n", "2"], ["2026-12-27 00:00 Sun", "2027-01-03 00:00 Sun"])

    def test_default_n_is_5(self):
        p = self.run_cli("@daily", "--from", "2026-12-21 08:00")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(p.stdout.splitlines()), 5)
        self.assertEqual(p.stdout.splitlines()[-1], "2026-12-26 00:00 Sat")

    def test_all_weekday_abbreviations(self):
        p = self.run_cli("0 0 * * *", "--from", "2026-12-20 12:00", "-n", "7")
        self.assertEqual([ln[-3:] for ln in p.stdout.splitlines()], ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"])

    def test_weekday_not_locale_dependent(self):
        for loc in ("fr_FR.UTF-8", "de_DE.UTF-8", "zh_CN.UTF-8"):
            p = self.run_cli("0 0 * * *", "--from", "2026-12-21 00:00", "-n", "1", env={"LC_ALL": loc, "LANG": loc})
            self.assertEqual(p.stdout.strip(), "2026-12-22 00:00 Tue", loc)

    def test_default_from_is_now(self):
        p = self.run_cli("* * * * *", "-n", "1")
        self.assertEqual(p.returncode, 0, p.stderr)
        got = datetime.strptime(p.stdout.strip()[:16], "%Y-%m-%d %H:%M")
        self.assertLess(abs((got - datetime.now()).total_seconds()), 180)

    def test_errors_exit_2(self):
        for args in (
            ["61 * * * *"],
            ["* * * * MONDAY"],
            ["0 0 31 4 *", "--from", "2026-12-21 00:00"],
            ["* * * * *", "--from", "2026/12/21 00:00"],
            ["* * * * *", "-n", "abc"],
            ["* * * * *", "-n", "0"],
        ):
            with self.subTest(args=args):
                p = self.run_cli(*args)
                self.assertEqual(p.returncode, 2)
                self.assertEqual(p.stdout, "")
                self.assertIn("error:", p.stderr)


if __name__ == "__main__":
    unittest.main()
