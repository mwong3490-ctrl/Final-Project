"""Money helpers, a smoke test that the narrated demo runs end to end, and command-line checks."""
import contextlib
import io
import os
import tempfile
import unittest

from cashtrack import fmt, to_cents
from cashtrack.cli import main
from cashtrack.demo import run_demo


class Money(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(to_cents("12.50"), 1250)
        self.assertEqual(to_cents("$1,204"), 120400)
        for bad in ("12.505", "abc", "NaN"):
            with self.assertRaises(ValueError):
                to_cents(bad)

    def test_format(self):
        self.assertEqual(fmt(123456), "$1,234.56")
        self.assertEqual(fmt(-2000), "-$20.00")
        self.assertEqual(fmt(5), "$0.05")


class Demo(unittest.TestCase):
    def test_demo_runs_and_ends_with_a_final_report(self):
        lines = []
        run_demo(out=lines.append).close()
        text = "\n".join(lines)
        self.assertIn("[FINAL]", text)
        self.assertIn("REFUSED - A correction must be approved by someone other", text)
        self.assertIn("The cash drawer is $20.00 short", text)


class CommandLine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "shop.db")

    def run_cli(self, *argv):
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, err.getvalue()

    def test_a_mistyped_database_path_is_reported_and_not_created(self):
        code, err = self.run_cli("board", "--db", self.db, "--user", "host", "--pin", "2222")
        self.assertEqual(code, 1)
        self.assertIn("no database", err)
        self.assertFalse(os.path.exists(self.db))

    def test_demo_will_not_overwrite_an_existing_database(self):
        self.assertEqual(self.run_cli("demo", "--db", self.db)[0], 0)
        code, err = self.run_cli("demo", "--db", self.db)
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)
        self.assertEqual(self.run_cli("queue", "--db", self.db, "--user", "host", "--pin", "2222")[0], 0)


if __name__ == "__main__":
    unittest.main()
