"""init_db adds columns that a model gained after its table was created."""

from __future__ import annotations

import sqlalchemy as sa

from app import db


def test_missing_columns_are_added(tmp_path):
    url = f"sqlite:///{tmp_path.as_posix()}/old.db"
    old = sa.create_engine(url)
    with old.begin() as conn:
        # custom_stamps as an older release created it: no dynamic-stamp columns yet.
        conn.execute(sa.text("CREATE TABLE custom_stamps (id VARCHAR(36) PRIMARY KEY, owner VARCHAR(255), name VARCHAR(255))"))
        conn.execute(sa.text("INSERT INTO custom_stamps (id, owner, name) VALUES ('s1', 'o', 'Old')"))
    old.dispose()
    try:
        engine = db.init_db(url)
        cols = {c["name"] for c in sa.inspect(engine).get_columns("custom_stamps")}
        assert {"dynamic_template", "text_rect", "font", "colour"} <= cols
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT name FROM custom_stamps")).scalar() == "Old"
        db.init_db(url)  # running again is a no-op
    finally:
        db.init_db()
