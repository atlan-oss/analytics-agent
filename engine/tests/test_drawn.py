"""The drawing that Analytics Agent and BI Migration share: finished texts in, one page out."""
import re
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src/metrics_agent/bootstrap'))
import drawn  # noqa: E402

JOBS = [{'name': "Mr Bramley's Office Refit", 'value': 46467, 'text': '£46,467'}, {'name': 'Pergola', 'value': 0, 'text': '£0'},
        {'name': 'Buttercup Vale Wind Turbine Base', 'value': -6360, 'text': '-£6,360'}]
MONTHS = [{'name': 'Oct', 'value': 5, 'text': '5'}, {'name': 'Nov', 'value': -2, 'text': '-2'}, {'name': 'Dec', 'value': 3, 'text': '3', 'note': 'not over yet'}]


def page(kind='bar', parts=JOBS, **chart):
    return drawn.page({'title': 'Yard', 'charts': [{'title': 'Margin by job', 'kind': kind, 'parts': parts, **chart}]})


class Drawn(unittest.TestCase):
    def test_every_text_is_on_the_page_whatever_the_kind(self):
        for kind in ('bar', 'column', 'line', 'table', 'treemap', None):
            for parts in (JOBS, MONTHS):
                with self.subTest(kind=kind):
                    html = page(kind, parts, status='not compared yet', note='Contract less costs')
                    for words in ('Margin by job', 'not compared yet', 'Contract less costs', *(drawn.escape(p[k]) for p in parts for k in ('name', 'text', 'note') if k in p)):
                        self.assertIn(words, html)

    def test_a_number_without_an_end_is_written_and_not_drawn(self):
        """A division by zero is Infinity in Power BI, and so in most databases."""
        for value in (float('inf'), float('-inf'), float('nan')):
            for kind in ('bar', 'column', 'line', 'table'):
                with self.subTest(kind=kind, value=value):
                    html = page(kind, [*MONTHS, {'name': 'Jan', 'value': value, 'text': 'Infinity'}])
                    self.assertIn('Infinity', html)
                    self.assertEqual(re.findall(r'[\d.]*(?:nan|inf)\b', html), [])
                    self.assertEqual(html.replace('Jan', '').replace('Infinity', '').count('style='), page(kind, [*MONTHS, {'name': 'Jan', 'value': None, 'text': 'Infinity'}]).count('style='))

    def test_a_text_is_never_markup(self):
        bad = '<img src=x onerror=alert(1)>"\''
        html = drawn.page({'title': bad, 'subtitle': bad, 'footer': bad, 'rules': [{'title': bad, 'text': bad}],
                           'tiles': [{'title': bad, 'text': bad, 'note': bad, 'status': bad, 'link': 'javascript:alert(1)'}],
                           'charts': [{'title': bad, 'kind': k, 'note': bad, 'status': bad, 'columns': [bad, bad],
                                       'parts': [{'name': bad, 'value': 1, 'text': bad, 'note': bad}]} for k in ('bar', 'column', 'line', 'table')]})
        self.assertNotIn('<img', html)
        self.assertNotIn('javascript:', html)
        self.assertNotIn('<script', html)
        self.assertNotRegex(html, r'https?://|url\(|@import')

    def test_an_amount_follows_its_bar_and_a_loss_goes_the_other_way(self):
        rows = re.findall(r'<i style="width:calc\(\(100% - 7em\) \* ([\d.]+)\)"></i><b class="bar( neg)?" style="width:calc\(\(100% - 7em\) \* ([\d.]+)\)"></b>'
                          r'<span class="num">([^<]+)<', page())
        self.assertEqual([(neg, text) for _, neg, _, text in rows], [('', '£46,467'), ('', '£0'), (' neg', '-£6,360')])
        zero = float(rows[0][0])
        self.assertGreater(zero, 0)
        self.assertEqual((float(rows[2][0]), round(float(rows[2][0]) + float(rows[2][2]), 3)), (0, round(zero, 3)), 'a loss ends where a profit begins')

    def test_columns_that_would_not_fit_on_a_phone_become_bars(self):
        self.assertIn('class="columns"', page('column', MONTHS))
        crew = [{'name': n, 'value': 9, 'text': '£10,500'} for n in ('Wanda', 'Rob', 'Lanky', 'Dig', 'Whirl', 'Tipper', 'Flatt', 'Bob')]
        both = page('column', crew)
        self.assertLess(both.index('class="wide"><div class="columns"'), both.index('class="narrow"><div class="row"'), 'columns with room, bars on a phone')
        self.assertNotIn('class="columns"', page('column', JOBS * 3))
        self.assertIn('class="bar', page('column', JOBS * 3))

    def test_none_one_and_two_hundred_parts(self):
        for kind in ('bar', 'column', 'line', 'table'):
            for n in (0, 1, 200):
                with self.subTest(kind=kind, n=n):
                    html = page(kind, [{'name': 'day %d' % i, 'value': i - 50, 'text': str(i - 50)} for i in range(n)])
                    self.assertEqual('Nothing to show' in html, n == 0)
                    if n:
                        self.assertIn('day %d<' % (n - 1), html)
        self.assertIn('170 more', page('bar', [{'name': str(i), 'value': 1, 'text': '1'} for i in range(200)]))

    def test_a_gap_is_no_zero(self):
        gap = [{'name': 'Oct', 'value': 5, 'text': '5'}, {'name': 'Nov', 'value': None, 'text': 'No value'}, {'name': 'Dec', 'value': 7, 'text': '7'}]
        self.assertEqual(page('line', gap).count('<polyline'), 2, 'the line is broken there')
        for kind in ('bar', 'column', 'line', 'table'):
            self.assertIn('No value', page(kind, gap))

    def test_several_pages_what_is_missing_and_the_exact_number(self):
        html = drawn.page({'title': 'Yard', 'missing': [{'title': 'Map', 'why': 'a map has no numbers of its own'}], 'pages': [
            {'title': 'Money', 'tiles': [{'title': 'Waste', 'text': '£7,647', 'exact': '7,646.50'}, {'title': 'Margin', 'text': '£118,681', 'exact': '118,681'}]},
            {'title': 'People', 'charts': [{'title': 'Hours', 'kind': 'bar', 'parts': [], 'note': 'the table is gone'}]}]})
        for words in ('href="#p2"', '<h2>People</h2>', 'Exactly 7,646.50', 'Not on this page: 1', 'a map has no numbers', 'the table is gone'):
            self.assertIn(words, html)
        self.assertNotIn('Nothing to show', html)
        self.assertNotIn('Exactly 118,681', html)

    def test_the_exact_number_and_the_state_have_a_line_of_their_own(self):
        html = page()
        self.assertIn('.status{display:table;', html)
        self.assertIn('.tile>small{display:block}', html)

    def test_a_page_with_nothing_on_it_is_an_error(self):
        for spec in ({'title': 'Yard'}, {'title': 'Yard', 'pages': [{'title': 'One'}]}):
            with self.assertRaisesRegex(ValueError, 'at least one tile or chart'):
                drawn.page(spec)

    def test_a_line_with_few_points_names_each_one(self):
        html = page('line', MONTHS)
        for name, text, note in (('Oct', '5', ''), ('Nov', '-2', ''), ('Dec', '3', '<small>not over yet</small>')):
            self.assertIn('<div><span class="lab">%s</span><span class="num">%s</span>%s</div>' % (name, text, note), html)
        self.assertNotIn('Highest', html, 'every value is there')

    def test_a_line_with_many_points_says_its_ends_and_its_highest_and_lowest_point(self):
        many = [{'name': 'week %d' % n, 'value': n % 7, 'text': str(n % 7)} for n in range(1, 41)]
        html = page('line', many)
        self.assertIn('Highest: week 6, 6. Lowest: week 7, 0.', html)
        self.assertIn('week 1<br>1', html)
        self.assertIn('week 40<br>5', html)

    def test_points_that_only_fit_on_a_wide_page_are_named_there(self):
        year = [{'name': name, 'value': 9, 'text': '10,500'} for name in ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct')]
        html = page('line', year)
        self.assertLess(html.index('class="wide"><svg'), html.index('class="narrow"><svg'))
        self.assertEqual(html.count('<span class="num">10,500</span>'), 10)

    def test_the_last_chart_of_an_odd_number_takes_the_whole_width(self):
        self.assertIn('.charts>section:last-child:nth-child(odd){grid-column:1/-1}', page())


if __name__ == '__main__':
    unittest.main()
