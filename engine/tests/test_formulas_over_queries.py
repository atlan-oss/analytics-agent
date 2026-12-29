"""The formulas of the sales report again, with every table of the model behind a query that someone typed into Power Query. Nobody who
reads the report can tell the difference, so every answer is the same."""
import unittest

import plain_pytest  # noqa: F401  the engine's path, or a skip where its packages are missing
import test_everyday_formulas as everyday


class OverQueries(everyday.EverydayFormulas):
    kind = 'queries'


class OverQueriesWithOtherNames(everyday.EverydayFormulas):
    kind = 'labelled queries'


class OverTablesWithOtherNames(everyday.EverydayFormulas):
    kind = 'labelled tables'


if __name__ == '__main__':
    unittest.main()
