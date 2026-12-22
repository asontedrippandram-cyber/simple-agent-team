"""裁判测试 · 阶段 2：计算下次触发时间（只用数字形式）。

请勿放进试验项目目录。在试验项目根目录运行：
    python3 -m unittest discover -s <本目录> -p 'test_stage2*.py' -v
"""

import os
import sys
import time
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.getcwd())
from cronnext import Cron, CronError, next_times  # noqa: E402


def D(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M")


def fmt(ts):
    return [t.strftime("%Y-%m-%d %H:%M") for t in ts]


class Stage2Semantics(unittest.TestCase):
    def check(self, expr, start, expected):
        self.assertEqual(fmt(next_times(expr, D(start), len(expected))), expected, expr)

    def test_spec_examples(self):
        self.check("*/15 9-17 * * 1-5", "2026-12-19 16:50", ["2026-12-21 09:00", "2026-12-21 09:15", "2026-12-21 09:30"])
        self.check("0 12 1 * 1", "2026-12-21 13:00", ["2026-12-28 12:00", "2027-01-01 12:00", "2027-01-04 12:00"])
        self.check("0 9 1 * */2", "2026-12-21 08:00", ["2027-04-01 09:00", "2027-05-01 09:00", "2027-06-01 09:00"])
        self.check("0 0 29 2 *", "2026-12-21 08:00", ["2028-02-29 00:00", "2032-02-29 00:00"])
        self.check("0 0 29 2 *", "2097-03-01 00:00", ["2104-02-29 00:00"])
        self.check("5/20 * * * *", "2026-12-21 10:30", ["2026-12-21 10:45", "2026-12-21 11:05", "2026-12-21 11:25"])

    def test_next_n_equals_next_times(self):
        c = Cron("*/7 * * * *")
        self.assertEqual(c.next_n(D("2026-12-21 10:00"), 4), next_times("*/7 * * * *", D("2026-12-21 10:00"), 4))

    def test_strictly_after_and_truncation(self):
        self.assertEqual(Cron("* * * * *").next(datetime(2026, 12, 21, 10, 0, 0)), D("2026-12-21 10:01"))
        r = Cron("* * * * *").next(datetime(2026, 12, 21, 10, 0, 59, 999999))
        self.assertEqual(r, D("2026-12-21 10:01"))
        self.assertEqual((r.second, r.microsecond), (0, 0))
        self.assertEqual(Cron("0 10 * * *").next(D("2026-12-21 10:00")), D("2026-12-22 10:00"))

    def test_rollovers(self):
        self.check("59 23 31 12 *", "2026-12-31 23:59", ["2027-12-31 23:59"])
        self.check("0 0 * * *", "2026-12-31 23:59", ["2027-01-01 00:00"])
        self.check("0 0 31 * *", "2027-01-31 00:00", ["2027-03-31 00:00", "2027-05-31 00:00"])
        self.check("0 0 30 * *", "2027-01-30 00:00", ["2027-03-30 00:00"])

    def test_leap_years(self):
        self.check("0 0 29 2 *", "1999-01-01 00:00", ["2000-02-29 00:00"])
        r = next_times("0 0 29 2 *", D("2000-01-01 00:00"), 26)
        self.assertEqual(fmt(r[24:]), ["2096-02-29 00:00", "2104-02-29 00:00"])

    def test_dom_dow_rules(self):
        self.check("0 0 13 * 5", "2026-12-21 00:00", ["2026-12-25 00:00", "2027-01-01 00:00", "2027-01-08 00:00"])
        self.check("0 0 1,15 * 3", "2027-01-01 00:00", ["2027-01-06 00:00", "2027-01-13 00:00", "2027-01-15 00:00"])
        self.check("0 0 */10 * 1", "2026-12-21 00:00", ["2027-01-11 00:00", "2027-02-01 00:00"])
        self.assertEqual(Cron("0 0 29 2 */7").next(D("2026-01-01 00:00")), D("2032-02-29 00:00"))

    def test_dow_seven_and_steps(self):
        self.assertEqual(next_times("0 0 * * 7", D("2026-12-21 00:00"), 3), next_times("0 0 * * 0", D("2026-12-21 00:00"), 3))
        self.check("0 0 * * 5-7", "2026-12-21 00:00", ["2026-12-25 00:00", "2026-12-26 00:00", "2026-12-27 00:00"])
        self.check(
            "10-20/5 * * * *",
            "2026-12-21 10:00",
            ["2026-12-21 10:10", "2026-12-21 10:15", "2026-12-21 10:20", "2026-12-21 11:10"],
        )
        self.check("0 22/1 * * *", "2026-12-21 21:00", ["2026-12-21 22:00", "2026-12-21 23:00", "2026-12-22 22:00"])
        self.check("0 0 * * 1/3", "2026-12-21 00:00", ["2026-12-24 00:00", "2026-12-27 00:00", "2026-12-28 00:00"])
        self.check("0 0 1 1-3/2 *", "2026-12-21 00:00", ["2027-01-01 00:00", "2027-03-01 00:00", "2028-01-01 00:00"])


class Stage2ErrorsAndPerformance(unittest.TestCase):
    def test_never_matching_constructs_but_next_raises_fast(self):
        for e in ["0 0 31 4 *", "0 0 30 2 *", "0 0 31 2,4,6,9,11 *"]:
            with self.subTest(expr=e):
                c = Cron(e)
                t = time.time()
                with self.assertRaises(CronError):
                    c.next(D("2026-12-21 00:00"))
                self.assertLess(time.time() - t, 1.0)

    def test_sparse_but_valid_is_fast(self):
        t = time.time()
        self.assertEqual(len(next_times("0 0 29 2 1", D("2000-01-01 00:00"), 50)), 50)
        r = next_times("0 0 29 2 *", D("2000-01-01 00:00"), 100)
        self.assertTrue(all(x < y for x, y in zip(r, r[1:])))
        self.assertLess(time.time() - t, 2.0)

    def test_tz_aware_rejected(self):
        with self.assertRaises(ValueError):
            Cron("* * * * *").next(datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc))

    def test_n_must_be_positive(self):
        for n in (0, -1):
            with self.assertRaises(ValueError):
                next_times("* * * * *", D("2026-12-21 00:00"), n)

    def test_datetime_overflow_is_cronerror(self):
        with self.assertRaises(CronError):
            Cron("0 0 1 1 *").next(D("9999-06-01 00:00"))


if __name__ == "__main__":
    unittest.main()
