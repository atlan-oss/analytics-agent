"""Whether a number from the data is the one that a dashboard or a person shows. Both plugins compare with these rules."""
from pathlib import Path
import sys
import time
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

    def test_only_the_english_reading_is_certain_without_a_mark(self):
        self.check((1234, '1,234', True), (1.234, '1,234', None), (1235, '1,234', False),
                   (1.234, '1.234', True), (1234, '1.234', None), (1235, '1.234', False))
        self.assertIs(shown.agrees(1.234, '1,234', mark=','), True)
        self.assertIs(shown.agrees(1234, '1.234', mark=shown.decimal_mark(['1.234', '2,50'])), True)
        self.assertIs(shown.agrees(1.234, '1.234', mark=','), False)
        self.check((.005, '0.5%', True), (.5, '0.5%', None), (50, '50%', True))

    def test_infinity_is_written_as_power_bi_writes_it(self):
        infinity = float('inf')
        self.check((infinity, 'Infinity', True), (infinity, '∞', True), (infinity, '-Infinity', False), (-infinity, '-Infinity', True), (-infinity, 'Infinity', False),
                   ('inf', 'Infinity', True), (float('nan'), 'Infinity', False), (float('nan'), 'NaN', True), (infinity, '5', False), (5, 'Infinity', None))
        self.assertEqual([shown.plainly(value) for value in (infinity, -infinity, float('nan'), 'inf', 'Paid', None)], ['Infinity', '-Infinity', 'NaN', 'Infinity', 'Paid', 'nothing'])

    def test_many_spaces_cost_no_time(self):
        """A shown number is text from a report, and 400 spaces in it took ten seconds."""
        started = time.monotonic()
        for space in (' ', '\u00a0', ' \u00a0', ' \t'):
            self.check((1234, '1' + space * 200 + '!', None), (1234, '(' + space * 200 + '!', None), (-1200, '(' + space * 200 + '1.2' + space * 200 + 'k' + space * 200 + ')', True))
        self.check((1234, '1 234', True), (1234, '1 \u00a0234', True), (1234, '1\t234', None))
        self.assertLess(time.monotonic() - started, 1)

    def test_plainly_keeps_every_digit_of_a_whole_number(self):
        self.assertEqual(shown.plainly(9007199254740993), '9,007,199,254,740,993')
        self.assertEqual(shown.plainly(9007199254740993, '0%'), '900,719,925,474,099,300%')

    def test_a_comma_in_pounds_or_dollars_is_for_thousands(self):
        """With a point it stays open: $1.234 is a thousand and more in Chile."""
        self.check((118681, '£118,681', True), (118.681, '£118,681', False), (1234, '$1.234', None), (1234, '€1,234', True), (1.234, '€1,234', None))

    def test_digits_that_a_warehouse_left_out_are_no_difference(self):
        """SQL Server writes a float with six digits, also when it is a whole number."""
        self.check(('1.20346e+06', 1203457, True), ('1.20346e+06', '1,203,457', True), ('1.20346e+06', 1203557, False), slack=1e-5)


if __name__ == '__main__':
    unittest.main()
