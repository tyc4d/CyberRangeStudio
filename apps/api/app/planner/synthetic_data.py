"""Built-in synthetic datasets for composed lab databases.

A plan names a dataset by id; it never carries SQL. Every value here is invented and visibly
fake: "Test User" names, SSNs in the never-issued 000 area, reserved ``.invalid`` addresses
and fictional 555-01xx phone numbers. The SQL is portable across PostgreSQL, MySQL and MariaDB.
"""
from __future__ import annotations

PII_DATASET = "synthetic-pii-v1"
IDENTITY_DATASET = "synthetic-accounts-v1"
_ROWS = 25
# Every synthetic table has one nullable note column. The seed leaves it NULL; the flag planter
# writes the exercise flag into it on one extra row with this fixed key. No flag is in the seed.
FLAG_COLUMN = "exercise_note"
FLAG_ROW_KEY = 9001


def _insert(table: str, rows: list[tuple[object, ...]]) -> str:
    values = ",\n".join("(" + ", ".join("NULL" if v is None else str(v) if isinstance(v, int) else f"'{v}'" for v in row) + ")" for row in rows)
    return f"INSERT INTO {table} VALUES\n{values};\n"


def _pii_sql() -> str:
    return (
        "-- SYNTHETIC DATA: no row describes a real person.\n"
        "CREATE TABLE customer_records (id INTEGER PRIMARY KEY, full_name VARCHAR(80), ssn VARCHAR(11), "
        "birth_date DATE, email VARCHAR(120), phone VARCHAR(20), postal_address VARCHAR(160), "
        f"{FLAG_COLUMN} VARCHAR(64));\n"
        + _insert("customer_records", [
            (n, f"Test User {n:03d}", f"000-00-{n:04d}", f"1900-01-{n:02d}", f"test.user{n:03d}@example.invalid",
             f"555-01{n:02d}", f"{n} Example Street, Testville", None) for n in range(1, _ROWS + 1)]))


def _identity_sql() -> str:
    return (
        "-- SYNTHETIC DATA: accounts are invented and hold no credentials.\n"
        "CREATE TABLE app_accounts (id INTEGER PRIMARY KEY, username VARCHAR(40), display_name VARCHAR(80), "
        "account_role VARCHAR(20), email VARCHAR(120), "
        f"{FLAG_COLUMN} VARCHAR(64));\n"
        + _insert("app_accounts", [
            (n, f"testuser{n:03d}", f"Test User {n:03d}", "administrator" if n == 1 else "member",
             f"test.user{n:03d}@example.invalid", None) for n in range(1, _ROWS + 1)]))


SEED_SQL = {PII_DATASET: _pii_sql(), IDENTITY_DATASET: _identity_sql()}
SEED_TABLES = {PII_DATASET: "customer_records", IDENTITY_DATASET: "app_accounts"}
