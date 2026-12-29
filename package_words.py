"""Settings and setup wording for Analytics Agent's bundled scripts."""
from pathlib import Path

SCRIPTS = ROOT = Path(__file__).resolve().parent
PREPARE = ROOT / "skills/setup/scripts/prepare.py"
NAME = "Analytics Agent"
SLUG = "analytics-agent"
ENV_PREFIX = "ATLAN_ANALYTICS"
SETUP = "the setup skill of Analytics Agent"
SETUP_ACTION = 'Use the setup skill of Analytics Agent.'
START_ACTION = 'Use the setup skill of Analytics Agent to check Python and the local packages.'
MISSING_ACTION = 'Use the setup skill of Analytics Agent, then resume this task.'
CORE = "demos and local evaluations"
FEATURES = {
    "duckdb": "building metrics on your data",
    "databricks": "direct Databricks access",
    "pbix": "Power BI files (.pbix)",
    "postgres": "direct PostgreSQL access",
    "powerbi": "Power BI workspaces",
    "snowflake": "direct Snowflake access",
}
IMPORTS = {
    "core": ("jsonschema", "yaml", "sqlglot"),
    "duckdb": ("duckdb",),
    "databricks": ("databricks.sdk", "databricks.sql"),
    "pbix": ("pbixray",),
    "postgres": ("psycopg",),
    "powerbi": ("azure.identity",),
    "snowflake": ("snowflake.connector",),
}
REPAIR = {
    "core": ("atlan-analytics-engine", "jsonschema", "pyyaml", "sqlglot"),
    "duckdb": ("duckdb",),
    "databricks": ("databricks-sdk", "databricks-sql-connector"),
    "pbix": ("pbixray",),
    "postgres": ("psycopg",),
    "powerbi": ("azure-identity",),
    "snowflake": ("snowflake-connector-python",),
}
BASIC = {"demo", "local-evals", "core"}
STDLIB_FEATURES = {"tableau"}
NEEDS = {"powerbi": {"pbix"}}
DEFAULT_FEATURE = "duckdb"
ALLOW_ALL = True
TRACK_HOST = True
REFRESH_NOTICE = "Preparing Analytics Agent's tools for the updated plugin, from {sources}."
STALE_APPROVED = "The plugin was updated. Each tool you approved gets its new version the next time you use it."


def report_ready(result, ready):
    return result, lambda: None
