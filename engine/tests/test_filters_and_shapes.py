"""A filter keeps its "not"."""
import importlib.util
from pathlib import Path
import sys
import unittest

ENGINE = Path(__file__).resolve().parents[1] / 'src'
HAS_SQLGLOT = importlib.util.find_spec('sqlglot') is not None


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


filter_text = load(ENGINE / 'metrics_agent/lib/filter_text.py', 'filter_text_under_test')


class FilterPolarity(unittest.TestCase):
    def test_negation_survives_text_and_key(self):
        not_null = {'column': 'industry', 'op': 'is', 'value': 'NULL', 'negated': True}
        is_null = {'column': 'industry', 'op': 'is', 'value': 'NULL'}
        self.assertEqual(filter_text.restriction(not_null), 'industry is not NULL')
        self.assertNotEqual(filter_text.key(not_null), filter_text.key(is_null))

    def test_word_operators_and_stage(self):
        f = {'column': 'region', 'op': 'in', 'value': "('a')", 'negated': True, 'stage': 'cte'}
        self.assertEqual(filter_text.restriction(f), "region not in ('a') [in a CTE]")
        self.assertEqual(filter_text.key(f), 'region not in')
        g = {'column': 'amount', 'op': '>', 'value': 5, 'negated': True}
        self.assertEqual(filter_text.restriction(g), 'not (amount > 5)')


@unittest.skipUnless(HAS_SQLGLOT, 'the metrics runtime (sqlglot) is not installed')
class Predicates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ENGINE))
        from metrics_agent.lib import sqlshape
        cls.S = sqlshape

    def test_opposite_null_tests_are_two_shapes(self):
        feat = {'filters': [{'column': 'x', 'op': 'is', 'value': 'NULL', 'negated': True}]}
        self.assertEqual(self.S.normalised_predicates(feat), ['x is not NULL'])


if __name__ == '__main__':
    unittest.main()
