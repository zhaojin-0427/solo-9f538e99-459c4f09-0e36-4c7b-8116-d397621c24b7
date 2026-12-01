"""SQLite 持久化层：门批、已制模板、最近一次重排（钻孔单/超限记录）。"""

import sqlite3
from contextlib import contextmanager

from .solver import MadeTemplate, normalize_pair

SCHEMA = """
CREATE TABLE IF NOT EXISTS door (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    position  INTEGER NOT NULL,
    label     TEXT NOT NULL,
    height    INTEGER NOT NULL,
    uppers    TEXT NOT NULL,
    lowers    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS template (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    name    TEXT NOT NULL UNIQUE,
    a       INTEGER NOT NULL,
    b       INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS run (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    status        TEXT NOT NULL CHECK (status IN ('active', 'withdrawn')),
    limit_value   INTEGER NOT NULL,
    min_new       INTEGER NOT NULL,
    plan_json     TEXT
);

CREATE TABLE IF NOT EXISTS run_door (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      INTEGER NOT NULL REFERENCES run(id),
    door_id     INTEGER NOT NULL REFERENCES door(id),
    a           INTEGER NOT NULL,
    b           INTEGER NOT NULL,
    orientation TEXT NOT NULL,
    upper_pos   INTEGER NOT NULL,
    lower_pos   INTEGER NOT NULL,
    is_new      INTEGER NOT NULL,
    template_id INTEGER REFERENCES template(id),
    new_seq     INTEGER
);
"""


def init_db(app):
    app.config["DB_PATH"].parent.mkdir(parents=True, exist_ok=True)
    with connect(app) as conn:
        conn.executescript(SCHEMA)


@contextmanager
def connect(app):
    conn = sqlite3.connect(app.config["DB_PATH"])
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def replace_doors(app, doors):
    """整批替换门数据（门数 <= solver.MAX_DOORS，已在视图层校验）。"""
    with connect(app) as conn:
        conn.execute("DELETE FROM run_door")
        conn.execute("DELETE FROM run")
        conn.execute("DELETE FROM door")
        for i, d in enumerate(doors, start=1):
            conn.execute(
                "INSERT INTO door (position, label, height, uppers, lowers)"
                " VALUES (?, ?, ?, ?, ?)",
                (i, d.label, d.height, ",".join(map(str, d.uppers)),
                 ",".join(map(str, d.lowers))),
            )


def load_doors(app):
    with connect(app) as conn:
        rows = conn.execute(
            "SELECT * FROM door ORDER BY position").fetchall()
    return rows


def insert_template(app, name, a, b):
    a, b = normalize_pair(a, b)
    with connect(app) as conn:
        conn.execute(
            "INSERT INTO template (name, a, b) VALUES (?, ?, ?)",
            (name, a, b),
        )


def delete_template(app, template_id):
    with connect(app) as conn:
        # 历史钻孔单的明细可能引用该模板，先清理 run 再删模板
        conn.execute("DELETE FROM run_door")
        conn.execute("DELETE FROM run")
        conn.execute("DELETE FROM template WHERE id = ?", (template_id,))


def load_templates(app):
    with connect(app) as conn:
        rows = conn.execute(
            "SELECT * FROM template ORDER BY a, b, id").fetchall()
    return [
        MadeTemplate(tid=r["id"], name=r["name"], a=r["a"], b=r["b"])
        for r in rows
    ]


def get_template(app, template_id):
    with connect(app) as conn:
        r = conn.execute(
            "SELECT * FROM template WHERE id = ?", (template_id,)).fetchone()
    if r is None:
        return None
    return MadeTemplate(tid=r["id"], name=r["name"], a=r["a"], b=r["b"])


def save_run(app, status, limit_value, min_new, plan_json, assignments,
             door_rows):
    """保存一次重排。新单保存前，旧 active 单一律撤下（withdrawn）。"""
    with connect(app) as conn:
        conn.execute(
            "UPDATE run SET status = 'withdrawn' WHERE status = 'active'")
        cur = conn.execute(
            "INSERT INTO run (status, limit_value, min_new, plan_json)"
            " VALUES (?, ?, ?, ?)",
            (status, limit_value, min_new, plan_json),
        )
        run_id = cur.lastrowid
        if assignments is not None:
            for asg in assignments:
                door_row = door_rows[asg["door_index"]]
                conn.execute(
                    "INSERT INTO run_door (run_id, door_id, a, b,"
                    " orientation, upper_pos, lower_pos, is_new,"
                    " template_id, new_seq)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (run_id, door_row["id"], asg["a"], asg["b"],
                     asg["orientation"], asg["upper_pos"], asg["lower_pos"],
                     1 if asg["is_new"] else 0, asg["template_id"],
                     asg["new_seq"]),
                )


def load_latest_run(app):
    with connect(app) as conn:
        run = conn.execute(
            "SELECT * FROM run ORDER BY id DESC LIMIT 1").fetchone()
        if run is None:
            return None, []
        details = conn.execute(
            "SELECT rd.*, d.label, d.height FROM run_door rd"
            " JOIN door d ON d.id = rd.door_id"
            " WHERE rd.run_id = ? ORDER BY d.position",
            (run["id"],),
        ).fetchall()
    return run, details
