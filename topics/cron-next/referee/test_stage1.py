"""裁判测试 · 阶段 1：表达式解析与时刻匹配（只用数字形式）。

请勿放进试验项目目录。在试验项目根目录运行：
    python3 -m unittest discover -s <本目录> -p 'test_stage1*.py' -v
"""

import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.getcwd())
from cronnext import Cron, CronError  # noqa: E402


def D(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M")


class Stage1Parsing(unittest.TestCase):
    def test_invalid_expressions(self):
        bad = [
            "",
            "   ",
            "* * * *",
            "* * * * * *",
            "60 * * * *",
            "* 24 * * *",
            "* * 0 * *",
            "* * 32 * *",
            "* * * 0 *",
            "* * * 13 *",
            "* * * * 8",
            "*/0 * * * *",
            "*/ * * * *",
            "/5 * * * *",
            "1,,2 * * * *",
            "1, * * * *",
            ",1 * * * *",
            "1-2-3 * * * *",
            "5-1 * * * *",
            "* * * * 6-0",
            "-1 * * * *",
            "+1 * * * *",
            "a * * * *",
            "1.5 * * * *",
            "1-* * * * *",
            "*-5 * * * *",
            "1/0 * * * *",
            "1/-1 * * * *",
            "1/2/3 * * * *",
        ]
        for e in bad:
            with self.subTest(expr=e):
                with self.assertRaises(CronError):
                    Cron(e)

    def test_cronerror_is_valueerror(self):
        self.assertTrue(issubclass(CronError, ValueError))

    def test_valid_expressions_construct_and_keep_expr(self):
        ok = [
            "* * * * *",
            "  0   0  *  *  *  ",
            "\t5 4 * * *",
            "05 04 * * *",
            "0-59/7 * * * *",
            "* * * * 5-7",
            "* * * * 0,7",
            "0 0 31 4 *",
            "0 0 30 2 *",
            "1,2,3-5,*/30 * * * *",
            "59 23 31 12 7",
            "0 0 1-31/10 1-12/3 0-7/2",
        ]
        for e in ok:
            with self.subTest(expr=e):
                self.assertEqual(Cron(e).expr, e)


class Stage1Matching(unittest.TestCase):
    def yes(self, expr, *times):
        c = Cron(expr)
        for t in times:
            self.assertTrue(c.matches(D(t) if isinstance(t, str) else t), f"{expr} 应匹配 {t}")

    def no(self, expr, *times):
        c = Cron(expr)
        for t in times:
            self.assertFalse(c.matches(D(t) if isinstance(t, str) else t), f"{expr} 不应匹配 {t}")

    def test_spec_examples(self):
        self.yes("0 12 1 * 1", datetime(2026, 12, 28, 12, 0, 45), "2027-01-01 12:00")
        self.no("0 12 1 * 1", "2026-12-29 12:00", "2026-12-28 12:01")
        self.no("0 9 1 * */2", "2027-01-01 09:00")
        self.yes("0 9 1 * */2", "2027-04-01 09:00")
        self.yes("30 8 * * 7", "2026-12-27 08:30")
        self.yes("5/20 * * * *", "2026-12-21 10:05", "2026-12-21 10:25", "2026-12-21 10:45")
        self.no("5/20 * * * *", "2026-12-21 10:50", "2026-12-21 10:00")

    def test_or_rule_when_both_restricted(self):
        self.yes("0 0 13 * 5", "2026-12-25 00:00", "2027-01-13 00:00")
        self.no("0 0 13 * 5", "2027-01-14 00:00")

    def test_star_prefixed_means_unrestricted(self):
        self.yes("0 0 */10 * 1", "2027-01-11 00:00")
        self.no("0 0 */10 * 1", "2027-01-04 00:00", "2027-01-21 00:00")
        self.yes("0 0 1 * *", "2027-01-01 00:00")
        self.no("0 0 1 * *", "2027-01-02 00:00")

    def test_dow_seven_is_sunday(self):
        self.yes("30 8 * * 0", "2026-12-27 08:30")
        self.no("30 8 * * 7", "2026-12-28 08:30")
        self.yes("0 0 * * 5-7", "2026-12-25 00:00", "2026-12-26 00:00", "2026-12-27 00:00")
        self.no("0 0 * * 5-7", "2026-12-28 00:00")

    def test_steps_ranges_lists(self):
        self.yes("10-20/5 * * * *", "2026-12-21 10:10", "2026-12-21 10:15", "2026-12-21 10:20")
        self.no("10-20/5 * * * *", "2026-12-21 10:11", "2026-12-21 10:25")
        self.yes("0 22/1 * * *", "2026-12-21 22:00", "2026-12-21 23:00")
        self.no("0 22/1 * * *", "2026-12-21 21:00")
        self.yes("0 0 * * 1/3", "2026-12-28 00:00", "2026-12-24 00:00", "2026-12-27 00:00")
        self.no("0 0 * * 1/3", "2026-12-22 00:00")
        self.yes("7,3,3,59 * * * *", "2026-12-21 10:03", "2026-12-21 10:59")
        self.yes("* * * 2,4 *", "2027-02-10 05:05")
        self.no("* * * 2,4 *", "2027-03-10 05:05")

    def test_business_hours(self):
        self.yes("*/15 9-17 * * 1-5", "2026-12-21 17:45", "2026-12-21 09:00")
        self.no("*/15 9-17 * * 1-5", "2026-12-21 18:00", "2026-12-19 10:00", "2026-12-21 09:10")


if __name__ == "__main__":
    unittest.main()
