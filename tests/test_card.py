"""The answer card, tested through its command line."""
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

os.environ['ATLAN_PLUGIN_TELEMETRY'] = 'off'   # The script that these tests start sends nothing.
CARD = Path(__file__).resolve().parents[1] / 'skills/ask/scripts/card.py'
DELIVERY = {'title': 'On-time delivery rate', 'value': 5 / 7, 'format': 'rate', 'note': '5 of 7 finished jobs',
            'rows': [['Residential', 1.0, '2 of 2'], ['Civic', 2 / 3, '2 of 3'], ['Farm', 0.5, '1 of 2']]}


def card(request, ok=True):
    ran = subprocess.run([sys.executable, str(CARD)], input=json.dumps(request).encode('utf-8'), capture_output=True)
    answer = json.loads(ran.stdout.decode('utf-8'))
    assert (ran.returncode == 0) is ok, (ran.returncode, answer, ran.stderr)
    return answer


def widths(html):
    return [float(w) for w in re.findall(r'width:([\d.]+)%', html)]


class TheNumber(unittest.TestCase):
    def test_a_rate_reads_as_a_percentage(self):
        made = card(DELIVERY)
        for shown in (made['html'], made['text']):
            self.assertIn('71.4%', shown)
            self.assertIn('66.7%', shown)
            self.assertIn('50.0%', shown)
            self.assertNotIn('0.7', shown)

    def test_a_rate_that_is_already_a_percentage_is_refused(self):
        self.assertIn('percent', card({'title': 'Rate', 'value': 71.4, 'format': 'rate'}, ok=False)['error'])

    def test_a_percentage_that_is_really_a_rate_is_refused(self):
        self.assertIn('rate', card({'title': 'Rate', 'value': 0.71, 'format': 'percent'}, ok=False)['error'])

    def test_small_percentages_keep_a_decimal(self):
        self.assertIn('4.4%', card({'title': 'Waste', 'value': 0.0439, 'format': 'rate'})['text'])
        self.assertIn('4.4%', card({'title': 'Waste', 'value': 4.39, 'format': 'percent'})['text'])

    def test_almost_all_never_reads_as_all(self):
        shown = lambda value: card({'title': 'T', 'value': value, 'format': 'rate'})['text']  # noqa: E731
        for value, written in ((.996, '99.6%'), (.9997, '99.97%'), (1.003, '100.3%'), (.0004, '0.04%'), (1, '100%'),
                               (.9999999999, '100%'), (0, '0%'), (.07, '7%'), (.714, '71.4%')):
            self.assertIn(f': {written}', shown(value) + ' ')

    def test_shares_in_a_list_have_the_same_decimals(self):
        made = card({'title': 'Orders by channel', 'value': 4850, 'format': 'number', 'row_format': 'rate',
                     'rows': [['App', .4487], ['Web', .3819], ['Resale', .1167], ['Box office', .0528]]})
        for shown in (made['html'], made['text']):
            for written in ('44.9%', '38.2%', '11.7%', '5.3%'):
                self.assertIn(written, shown)

    def test_whole_percentages_stay_whole(self):
        made = card({'title': 'T', 'value': 75, 'format': 'percent', 'rows': [['A', 50], ['B', 25], ['C', 0]]})
        self.assertNotIn('.0%', made['text'])

    def test_growth_of_many_times_says_how_to_show_it(self):
        self.assertIn('2500', card({'title': 'T', 'value': 25.0, 'format': 'rate'}, ok=False)['error'])

    def test_very_large_amounts(self):
        for value, written in ((999_950_000, '1.0B'), (1.5e12, '1.5T'), (949_000_000, '949.0M')):
            self.assertIn(written, card({'title': 'T', 'value': value, 'format': 'number'})['text'])

    def test_a_small_amount_never_reads_as_nothing(self):
        self.assertIn('$0.004', card({'title': 'T', 'value': .004, 'format': 'money', 'currency': 'USD'})['text'])
        self.assertIn('0.0007', card({'title': 'T', 'value': .0007, 'format': 'number'})['text'])

    def test_a_percentage_under_one_says_how_to_show_it(self):
        self.assertIn('0.004', card({'title': 'T', 'value': .4, 'format': 'percent'}, ok=False)['error'])

    def test_money_and_counts(self):
        shown = lambda **more: card({'title': 'T', **more})['text']  # noqa: E731
        self.assertIn('£33,800', shown(value=33800, format='money', currency='£'))
        self.assertIn('-£6,360', shown(value=-6360, format='money', currency='£'))
        self.assertIn('$12.4M', shown(value=12_400_000, format='money', currency='$'))
        self.assertIn('1,204', shown(value=1204, format='number'))
        self.assertIn('3.25', shown(value=3.25, format='number'))

    def test_pennies_show_only_under_a_thousand(self):
        shown = lambda value: card({'title': 'T', 'value': value, 'format': 'money', 'currency': '£'})['text']  # noqa: E731
        self.assertIn('£33,800', shown(33800.4))
        self.assertNotIn('.', shown(33800.4))
        self.assertIn('-£646.50', shown(-646.5))
        self.assertIn('£4.99', shown(4.99))

    def test_an_average_reads_the_same_as_in_the_answer(self):
        made = card({'title': 'Average ticket price', 'value': 111.3, 'format': 'number',
                     'rows': [['Mallory Arena', 127.87], ['Pemberton Theatre', 58.47], ['The Rusty Anchor', 21.0]]})
        for shown in (made['html'], made['text']):
            for written in ('111.30', '127.87', '58.47', '21.00'):
                self.assertIn(written, shown)

    def test_counts_stay_whole_beside_an_average(self):
        made = card({'title': 'Tickets per order', 'value': 2.43, 'format': 'number', 'rows': [['Orders', 548]]})
        self.assertIn(': 2.43', made['text'])
        self.assertTrue(made['text'].endswith('  548'), made['text'])

    def test_currency_codes_read_as_people_write_them(self):
        shown = lambda code: card({'title': 'T', 'value': 1500, 'format': 'money', 'currency': code})['text']  # noqa: E731
        for code, written in (('GBP', '£1,500'), ('usd', '$1,500'), ('EUR', '€1,500'), ('INR', '₹1,500'), ('CHF', 'CHF 1,500')):
            self.assertIn(written, shown(code))

    def test_rows_can_be_in_another_format_than_the_number(self):
        made = card({'title': 'Jobs that lost money', 'value': 3, 'format': 'number', 'row_format': 'money', 'currency': '£',
                     'rows': [['Turbine', -6360]]})
        self.assertIn(': 3', made['text'])
        self.assertIn('-£6,360', made['text'])
        self.assertIn('-£6,360', made['html'])
        self.assertIn('row_format', card({'title': 'T', 'value': 3, 'format': 'number', 'row_format': 'x'}, ok=False)['error'])

    def test_one_number_alone_still_gets_a_card(self):
        made = card({'title': 'Open jobs', 'value': 3, 'format': 'number'})
        self.assertIn('>3<', made['html'])
        self.assertEqual(widths(made['html']), [])


class WhatItRestsOn(unittest.TestCase):
    CARD = {'title': 'Opted in to marketing', 'value': 1410, 'format': 'number', 'note': '59.7% of 2,361 customers'}

    def test_a_rule_nobody_confirmed_says_so_on_the_card(self):
        made = card({**self.CARD, 'data': 'file', 'rule': 'tables'})
        for shown in (made['html'], made['text']):
            self.assertIn('Rule not confirmed yet', shown)

    def test_a_rule_the_team_uses_adds_nothing(self):
        for rule in ('person', 'saved', 'official', 'trident', 'past-queries', 'project-file', None):
            made = card({**self.CARD, 'rule': rule})
            self.assertNotIn('confirmed', made['html'] + made['text'])


class Comparing(unittest.TestCase):
    def test_bars_are_in_proportion_from_zero(self):
        self.assertEqual([round(w) for w in widths(card(DELIVERY)['html'])], [100, 67, 50])

    def test_small_rates_fill_the_space_they_have(self):
        made = card({'title': 'T', 'value': .02, 'format': 'rate', 'rows': [['A', .04], ['B', .01]]})
        self.assertEqual([round(w) for w in widths(made['html'])], [100, 25])

    def test_losses_go_the_other_way_in_another_colour(self):
        html = card({'title': 'Margin', 'value': 2000, 'format': 'money', 'currency': '£',
                     'rows': [['Shelter', 8000], ['Turbine', -6000]]})['html']
        self.assertIn('--fill-danger', html)
        self.assertEqual([round(w) for w in widths(html)], [57, 43])

    def test_a_long_list_is_cut_and_says_so(self):
        made = card({'title': 'T', 'value': 9, 'format': 'number', 'rows': [[f'Job {i}', i + 1] for i in range(12)]})
        for shown in (made['html'], made['text']):
            self.assertIn('4 more', shown)
            self.assertNotIn('Job 9', shown)


class OverTime(unittest.TestCase):
    TREND = {'title': 'Rework cost', 'value': 33800, 'format': 'money', 'currency': '£', 'over_time': True,
             'rows': [['Aug', 7510], ['Sep', 8841], ['Oct', 17449]]}

    def test_columns_in_proportion(self):
        heights = [float(h) for h in re.findall(r'<rect[^>]*height="([\d.]+)"', card(self.TREND)['html'])]
        self.assertEqual(len(heights), 3)
        self.assertAlmostEqual(heights[0] / heights[2], 7510 / 17449, places=1)

    def test_every_column_is_named_when_the_names_fit(self):
        months = [['Jan', 75.75], ['Feb', 93.76], ['Mar', 72.05], ['Apr', 72.53], ['May', 76.13], ['Jun', 83.56],
                  ['Jul', 114.38], ['Aug', 94.97], ['Sep', 111.3], ['Oct', 48.48], ['Nov', None], ['Dec', None]]
        html = card({'title': 'Average ticket price', 'value': 95.34, 'format': 'number', 'over_time': True, 'rows': months})['html']
        for written in ('>Feb<', '>93.76<', '>Jul<', '>114.38<', '>Sep<', '>111.30<'):
            self.assertIn(written, html)

    def test_names_that_would_run_into_each_other_are_left_out(self):
        weeks = [[f'Week {i} of 2026', 100000 + i] for i in range(11)]
        html = card({**self.TREND, 'rows': weeks})['html']
        self.assertIn('Week 0 of 2026', html)
        self.assertNotIn('Week 1 of 2026', html)

    def test_many_points_become_a_line_with_few_labels(self):
        html = card({**self.TREND, 'rows': [[f'2026-W{i:02}', 100 + i] for i in range(40)]})['html']
        self.assertIn('<polyline', html)
        self.assertLessEqual(html.count('<text'), 6)

    def test_the_end_labels_of_a_line_stay_inside_the_card(self):
        html = card({**self.TREND, 'rows': [[f'2026-W{i:02}', 100 + i] for i in range(40)]})['html']
        anchors = re.findall(r'text-anchor="(\w+)"', html)
        self.assertEqual((anchors[0], anchors[-1]), ('start', 'end'))

    def test_the_text_version_of_a_long_trend_is_short(self):
        lines = card({**self.TREND, 'rows': [[f'Week {i}', 100 + i] for i in range(1, 53)]})['text'].splitlines()
        self.assertLessEqual(len(lines), 10)
        self.assertIn('Week 1 ', lines[1])
        self.assertIn('Week 52', lines[-2])

    def test_a_long_trend_keeps_its_highest_and_lowest_and_says_what_it_leaves_out(self):
        rows = [[f'M{i:02}', 100] for i in range(1, 25)]
        rows[10], rows[16] = ['M11', 5000], ['M17', 2]
        text = card({**self.TREND, 'rows': rows})['text']
        for shown in ('M01', 'M11', '£5,000', 'M17', 'M24', '8 of 24'):
            self.assertIn(shown, text)

    def test_the_text_version_lists_each_period(self):
        text = card(self.TREND)['text']
        for shown in ('Aug', '£7,510', 'Oct', '£17,449'):
            self.assertIn(shown, text)

    def test_a_line_stops_at_a_gap(self):
        rows = [[f'M{i}', None if i in (5, 6, 8) else i] for i in range(1, 25)]
        html = card({**self.TREND, 'rows': rows})['html']
        self.assertEqual((html.count('<polyline'), html.count('<circle')), (2, 1))

    def test_a_month_with_no_data_is_a_gap_not_a_zero(self):
        made = card({**self.TREND, 'rows': [['Aug', 7510], ['Sep', None], ['Oct', 17449]]})
        self.assertIn('no data', made['text'])
        self.assertNotIn('£0', made['html'])


class Safety(unittest.TestCase):
    def test_text_from_data_cannot_become_markup(self):
        bad = '<img src=x onerror=alert(1)>"\''
        html = card({'title': bad, 'value': 1, 'format': 'number', 'note': bad, 'rows': [[bad, 1, bad]]})['html']
        self.assertNotIn('<img', html)
        self.assertNotIn('<script', html)

    def test_nothing_is_loaded_from_anywhere(self):
        self.assertNotRegex(card(DELIVERY)['html'], r'https?:|url\(|@import|<script|\son\w+=')

    def test_it_is_small_enough_to_draw_quickly(self):
        self.assertLess(len(card(DELIVERY)['html']), 2000)

    def test_a_mark_that_windows_adds_before_the_text_is_ignored(self):
        ran = subprocess.run([sys.executable, str(CARD)], input=b'\xef\xbb\xbf' + json.dumps(DELIVERY).encode(), capture_output=True)
        self.assertIn('71.4%', json.loads(ran.stdout.decode('utf-8'))['text'])

    def test_wrong_input_says_what_is_wrong(self):
        for request, word in (({'value': 1, 'format': 'number'}, 'title'), ({'title': 'T', 'format': 'number'}, 'value'),
                              ({'title': 'T', 'value': 1}, 'format'), ({'title': 'T', 'value': 'x', 'format': 'number'}, 'value'),
                              ({'title': 'T', 'value': 1, 'format': 'number', 'rows': [['a', 'b']]}, 'rows'),
                              ({'title': 'T', 'value': 1, 'format': 'money'}, 'currency')):
            self.assertIn(word, card(request, ok=False)['error'])


if __name__ == '__main__':
    unittest.main()
