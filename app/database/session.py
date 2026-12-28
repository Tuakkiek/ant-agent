"""PostgreSQL connection factory; transactions are owned by the caller."""
import psycopg
from psycopg.rows import dict_row


def connect(database_url, autocommit=False):
    return psycopg.connect(
        database_url, autocommit=autocommit, row_factory=dict_row,
        connect_timeout=5, application_name="ant_openrouter",
        options="-c statement_timeout=10000 -c lock_timeout=4000 -c search_path=public",
    )
