"""Small Power BI projects for the tests, written as Power BI Desktop saves them."""
import json


def column(name, table='Orders'):
    return {'Column': {'Expression': {'SourceRef': {'Entity': table}}, 'Property': name}}


def measure(name, table='Orders'):
    return {'Measure': {'Expression': {'SourceRef': {'Entity': table}}, 'Property': name}}


def visual(shows, by=None, filters=(), table='Orders'):
    """A card, or a bar chart of one or more measures by a column of this table."""
    fields = [{'field': measure(name), 'queryRef': f'Orders.{name}', 'nativeQueryRef': name} for name in ([shows] if isinstance(shows, str) else shows)]
    roles = {'Category': {'projections': [{'field': column(by, table), 'queryRef': f'{table}.{by}', 'nativeQueryRef': by}]}, 'Y': {'projections': fields}} if by else {
        'Values': {'projections': fields}}
    return {'position': {'x': 0, 'y': 0, 'z': 0, 'height': 100, 'width': 100},
            'visual': {'visualType': 'clusteredBarChart' if by else 'card', 'query': {'queryState': roles}}, 'filterConfig': {'filters': list(filters)}}


def limit(name, condition=None, field=None, table='Orders'):
    """A filter card. Without a condition it is one that nobody has set, which Power BI saves too."""
    where = {'filter': {'Version': 2, 'From': [{'Name': 'o', 'Entity': table, 'Type': 0}], 'Where': [{'Condition': condition}]}} if condition else {}
    return {'name': f'filter {name}', 'field': field or column(name, table), 'type': 'Categorical', **where}


def there(name):
    return {'Column': {'Expression': {'SourceRef': {'Source': 'o'}}, 'Property': name}}


def is_in(name, *values):
    return {'In': {'Expressions': [there(name)], 'Values': [[{'Literal': {'Value': value}}] for value in values]}}


def compares(name, kind, value, left=None):
    return {'Comparison': {'ComparisonKind': kind, 'Left': left or there(name), 'Right': {'Literal': {'Value': value}}}}


def top(count, name, by):
    """A filter that keeps the largest few of a chart's parts."""
    inside = {'Query': {'Version': 2, 'From': [{'Name': 'o', 'Entity': 'Orders', 'Type': 0}], 'Select': [{**there(name), 'Name': 'field'}],
                        'OrderBy': [{'Direction': 2, 'Expression': {'Measure': {'Expression': {'SourceRef': {'Source': 'o'}}, 'Property': by}}}], 'Top': count}}
    return {'name': f'filter {name}', 'field': column(name), 'type': 'TopN', 'filter': {
        'Version': 2, 'From': [{'Name': 'subquery', 'Expression': {'Subquery': inside}, 'Type': 2}, {'Name': 'o', 'Entity': 'Orders', 'Type': 0}],
        'Where': [{'Condition': {'In': {'Expressions': [there(name)], 'Table': {'SourceRef': {'Source': 'subquery'}}}}}]}}


def table_of(name, columns, measures, typed):
    """A table picked from the warehouse, or one that comes from a query that someone typed: `typed` can be that query."""
    source = ['    Source = Value.NativeQuery(Odbc.DataSource("driver={SQLite3 ODBC Driver};database=site.sqlite"), "' + ('' if isinstance(typed, str) else 'SELECT ') + (typed.replace('"', '""').replace('\n', '#(lf)') if isinstance(typed, str) else ', '.join(columns)
              + f' FROM site.{name.lower()}') + '")'] if typed else [
        '    Source = Snowflake.Databases("example.snowflakecomputing.com", "WH"),', '    DB = Source{[Name="SHOP",Kind="Database"]}[Data],',
        '    S = DB{[Name="SALES",Kind="Schema"]}[Data],', f'    T = S{{[Name="{name.upper()}",Kind="Table"]}}[Data]']
    return {'name': name, 'columns': [{'name': each, 'dataType': kind, 'sourceColumn': each} for each, kind in columns.items()],
            'measures': [{'name': each, **({'expression': made} if isinstance(made, str) else made)} for each, made in measures.items()],
            'partitions': [{'name': name, 'mode': 'import', 'source': {'type': 'm', 'expression': ['let', *source, 'in', '    ' + ('Source' if typed else 'T')]}}]}


def project(root, visuals, columns, measures, dates=None, typed=True, linked=True):
    """One page with these visuals, on one table of a warehouse, and a calendar when its columns are given."""
    report, model = root / 'Shop.Report', root / 'Shop.SemanticModel'
    page = report / 'definition/pages/p1'
    page.mkdir(parents=True)
    model.mkdir()
    files = {report / 'definition.pbir': {'version': '4.0', 'datasetReference': {'byPath': {'path': '../Shop.SemanticModel'}}},
             report / 'definition/pages/pages.json': {'pageOrder': ['p1'], 'activePageName': 'p1'}, page / 'page.json': {'name': 'p1', 'displayName': 'Overview'},
             root / 'Shop.pbip': {'version': '1.0', 'artifacts': [{'report': {'path': 'Shop.Report'}}]}, model / 'definition.pbism': {'version': '4.2'},
             model / 'model.bim': {'model': {
                 'tables': [table_of('Orders', columns, measures, typed), *([table_of('Dates', dates, {}, typed)] if dates else [])],
                 'relationships': [{'name': 'r1', 'fromTable': 'Orders', 'fromColumn': 'order_date', 'toTable': 'Dates', 'toColumn': 'date'}] if dates and linked else []}},
             **{page / f'visuals/v{at}/visual.json': {'name': f'v{at}', **each} for at, each in enumerate(visuals)}}
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content), encoding='utf-8')
    return root
