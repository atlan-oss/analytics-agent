"""What a query reads, worked out from its SQL."""
import multiprocessing
import unittest

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
from metrics_agent.lib import sqlshape


def _joins(sql, answer):
    answer.put(sqlshape.extract_feat(sqlshape.parse(sql, 'duckdb'), [])['joins'])


class Lineage(unittest.TestCase):
    def test_a_long_chain_of_steps_that_each_read_the_one_before_twice(self):
        """Each step doubles the paths to the first table, and there is still one table to name."""
        steps = ['s0 AS (SELECT o.id FROM shop.orders o JOIN shop.customers c ON c.id = o.customer)']
        steps += [f's{n} AS (SELECT a.id FROM s{n - 1} a JOIN s{n - 1} b ON b.id = a.id)' for n in range(1, 25)]
        sql = 'WITH ' + ', '.join(steps) + ' SELECT x.id FROM s24 x JOIN shop.dates d ON d.id = x.id'
        answer = multiprocessing.Queue()
        work = multiprocessing.Process(target=_joins, args=(sql, answer))
        work.start()
        try:
            joins = answer.get(timeout=5)
        except Exception:
            self.fail('still following paths after 5 seconds')
        finally:
            work.kill()
            work.join()
        self.assertEqual({('shop.orders', 'shop.dates'), ('shop.customers', 'shop.dates')},
                         {(join['left'], join['right']) for join in joins if join['right'] == 'shop.dates'})


if __name__ == '__main__':
    unittest.main()
