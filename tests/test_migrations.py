from sqlalchemy import create_engine, inspect, text

from codejudge.db import apply_migrations


def test_lease_column_is_added_to_an_existing_database(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/legacy.db")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE submissions ("
                "id VARCHAR(36) PRIMARY KEY, task_id VARCHAR(64), status VARCHAR(16))"
            )
        )
    apply_migrations(engine)
    cols = {col["name"] for col in inspect(engine).get_columns("submissions")}
    assert "lease_expires_at" in cols
    assert "owner_id" in cols
    apply_migrations(engine)
    cols = {col["name"] for col in inspect(engine).get_columns("submissions")}
    assert "lease_expires_at" in cols
    assert "owner_id" in cols
