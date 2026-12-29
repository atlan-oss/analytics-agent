"""Whether a number from the data is the one that a dashboard or a person shows. Both plugins compare with these rules."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/metrics_agent/bootstrap'))
import shown  # noqa: E402


class Shown(unittest.TestCase):
    def check(self, *cases, slack=1e-9):
        for ours, seen, same in cases:
            with self.subTest(ours=ours, seen=seen):
                self.assertIs(shown.agrees(ours, seen, slack=slack), same)

    def test_a_shown_number_is_as_exact_as_it_is_written(self):
        self.check((1203456, '1.2M', True), (1287432, '1.2M', False), (.6341, '63.4%', True), (-80.2, '(80)', True), (1234.5, '1.234,50 €', True))

    def test_whole_numbers_are_the_same_only_when_they_are_equal(self):
        self.check((1_000_000_001, 1_000_000_000, False), ('1203456', 1203457, False), (1203456.0, 1203456, True), (.1 + .2, .3, True))

    def test_a_comma_can_be_either_mark(self):
        self.check((1234, '1,234', True), (1.234, '1,234', True), (1235, '1,234', False))

    def test_digits_that_a_warehouse_left_out_are_no_difference(self):
        """SQL Server writes a float with six digits, also when it is a whole number."""
        self.check(('1.20346e+06', 1203457, True), ('1.20346e+06', '1,203,457', True), ('1.20346e+06', 1203557, False), slack=1e-5)


if __name__ == '__main__':
    unittest.main()
