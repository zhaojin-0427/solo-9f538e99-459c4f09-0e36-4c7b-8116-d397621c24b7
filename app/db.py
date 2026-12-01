"""SQLite 持久化层：门批、已制模板、最近一次重排（钻孔单/超限记录）。

除业务表外还有一张 setting 键值表，保存两类跨重排也必须留住的状态：

* ``limit_value``  最近一次由木工确认的新制模板上限。钻孔单/超限记录
  （run 表）在换门批、删模板时会被清空，上限不能再只存在 run 里——
  否则重排一旦中断，已确认的上限就从卷上丢失，重启后被当成默认值。
* ``ledger_seq``   已制模板台账版本号，每次登记/删除模板 +1。每笔 run
  记录自己按哪个版本算出；首页发现 run 的版本落后于当前台账（例如
  「登记模板后重排中断」），就知道这份钻孔结果对应的是旧台账，需重排。
"""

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
    plan_json     TEXT,
    ledger_seq    INTEGER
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

CREATE TABLE IF NOT EXISTS setting (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def init_db(app):
    app.config["DB_PATH"].parent.mkdir(parents=True, exist_ok=True)
    with connect(app) as conn:
        conn.executescript(SCHEMA)
        # 旧库迁移一：run 表补台账版本列（多 worker 并发启动时允许重复尝试）
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(run)")]
        if "ledger_seq" not in cols:
            try:
                conn.execute("ALTER TABLE run ADD COLUMN ledger_seq INTEGER")
            except sqlite3.OperationalError:
                pass  # 另一 worker 已加列
        # 旧库迁移二：设置表还没有上限、但库中留有钻孔单或超限记录时，
        # 取最近一笔的上限作为已确认上限
        row = conn.execute(
            "SELECT value FROM setting WHERE key = 'limit_value'").fetchone()
        if row is None:
            run = conn.execute(
                "SELECT limit_value FROM run ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if run is not None:
                _set_setting(conn, "limit_value", run["limit_value"])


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


def _set_setting(conn, key, value):
    conn.execute(
        "INSERT OR REPLACE INTO setting (key, value) VALUES (?, ?)",
        (key, str(value)))


def get_setting(app, key):
    with connect(app) as conn:
        row = conn.execute(
            "SELECT value FROM setting WHERE key = ?", (key,)).fetchone()
    return row["value"] if row is not None else None


def set_setting(app, key, value):
    with connect(app) as conn:
        _set_setting(conn, key, value)


def ledger_seq(app):
    """当前已制模板台账版本号（从未变动过为 0）。"""
    val = get_setting(app, "ledger_seq")
    return int(val) if val is not None else 0


def _bump_ledger(conn):
    row = conn.execute(
        "SELECT value FROM setting WHERE key = 'ledger_seq'").fetchone()
    seq = int(row["value"]) + 1 if row is not None else 1
    _set_setting(conn, "ledger_seq", seq)


def replace_doors(app, doors, limit):
    """整批替换门数据，并在同一事务里确认本批上限。

    上限随门批一起落库：即使随后的重排被中断，已确认的上限仍能
    从原卷读回（门数 <= solver.MAX_DOORS，已在视图层校验）。
    """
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
        _set_setting(conn, "limit_value", limit)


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
        _bump_ledger(conn)


def delete_template(app, template_id):
    with connect(app) as conn:
        # 历史钻孔单的明细可能引用该模板，先清理 run 再删模板
        conn.execute("DELETE FROM run_door")
        conn.execute("DELETE FROM run")
        conn.execute("DELETE FROM template WHERE id = ?", (template_id,))
        _bump_ledger(conn)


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
    """保存一次重排。新单保存前，旧 active 单一律撤下（withdrawn）。

    同一事务里把本次上限与台账版本落进 setting/run：重排即使在下一步
    被中断，已确认的上限仍能从原卷读回，钻孔结果对应哪个台账也可核对。
    """
    with connect(app) as conn:
        row = conn.execute(
            "SELECT value FROM setting WHERE key = 'ledger_seq'").fetchone()
        seq = int(row["value"]) if row is not None else 0
        conn.execute(
            "UPDATE run SET status = 'withdrawn' WHERE status = 'active'")
        cur = conn.execute(
            "INSERT INTO run (status, limit_value, min_new, plan_json,"
            " ledger_seq) VALUES (?, ?, ?, ?, ?)",
            (status, limit_value, min_new, plan_json, seq),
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
        _set_setting(conn, "limit_value", limit_value)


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
