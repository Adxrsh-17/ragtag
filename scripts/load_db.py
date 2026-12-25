"""One-command PostgreSQL schema, policy, and 50k history loader.

Usage:
    python -m scripts.load_db
"""

from __future__ import annotations

import csv
from pathlib import Path

from backend.db.queries import activate_policy_version, get_connection
from backend.db.policy_seed import compute_policy_sha256, parse_policy_markdown

SCHEMA_PATH = Path("backend/db/schema.sql")
MIGRATION_001_PATH = Path("backend/db/migrations/001_norm_and_constraints.sql")
INDEXES_PATH = Path("backend/db/indexes.sql")
POLICY_PATH = Path("data/policy.md")
HISTORY_CSV_PATH = Path("data/generated/claims_history.csv")


def main() -> None:
    if not HISTORY_CSV_PATH.exists():
        raise FileNotFoundError("Run `python -m scripts.generate_data` before loading DB.")

    policy_text = POLICY_PATH.read_text(encoding="utf-8")
    policy_sha = compute_policy_sha256(policy_text)
    rules = parse_policy_markdown(policy_text)

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
            if MIGRATION_001_PATH.exists():
                cur.execute(MIGRATION_001_PATH.read_text(encoding="utf-8"))
            cur.execute(INDEXES_PATH.read_text(encoding="utf-8"))
        conn.commit()

        version_id = activate_policy_version(conn, policy_sha, rules)
        print(f"Activated policy version_id={version_id} ({len(rules)} rules)")

        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM claims_history;")
            existing_count = int(cur.fetchone()[0])
            if existing_count == 0:
                with HISTORY_CSV_PATH.open("r", encoding="utf-8") as f:
                    reader = csv.reader(f)
                    next(reader)  # skip header
                    with cur.copy(
                        "COPY claims_history (employee_id, bill_date, vendor, bill_number, amount, category) FROM STDIN"
                    ) as copy:
                        for row in reader:
                            copy.write_row(row)
                conn.commit()
                print("Loaded 50,000 rows into claims_history.")
            else:
                print(f"claims_history already has {existing_count} rows; skipping bulk load.")


if __name__ == "__main__":
    main()
