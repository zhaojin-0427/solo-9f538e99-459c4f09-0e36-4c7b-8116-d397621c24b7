"""对运行中的 gunicorn 服务做端到端冒烟（curl + sqlite3 模块核对）。"""

import http.cookiejar
import sqlite3
import sys
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:8123"

# flash 消息依赖 session cookie，opener 需带 cookie jar
_COOKIE_JAR = http.cookiejar.CookieJar()
_OPENER = urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(_COOKIE_JAR))


def post(path, fields):
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(BASE + path, data=data, method="POST")
    return _OPENER.open(req).read().decode()


def doors(rows, limit):
    payload = {"limit": str(limit)}
    for i, (label, h, up, low) in enumerate(rows, 1):
        payload.update({
            f"label_{i}": label, f"height_{i}": str(h),
            f"uppers_{i}": up, f"lowers_{i}": low,
        })
    return post("/doors", payload)


def latest(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    run = conn.execute("SELECT * FROM run ORDER BY id DESC LIMIT 1").fetchone()
    details = conn.execute(
        "SELECT d.label, rd.orientation, rd.a, rd.b, rd.upper_pos,"
        " rd.lower_pos, rd.is_new FROM run_door rd JOIN door d"
        " ON d.id = rd.door_id WHERE rd.run_id=? ORDER BY d.position",
        (run["id"],)).fetchall()
    tpls = conn.execute("SELECT id, name, a, b FROM template").fetchall()
    conn.close()
    return run, details, tpls


def main(db_path):
    # 1) 三扇门各需不同模板，上限 2 -> 超限撤单
    html = doors([
        ("门1", 700, "35", "660"),
        ("门2", 700, "40", "660"),
        ("门3", 700, "45", "660"),
    ], 2)
    assert "超限，钻孔单已撤下" in html
    run, details, tpls = latest(db_path)
    assert run["status"] == "withdrawn" and run["min_new"] == 3
    assert details == [] and tpls == []
    print("[1] 超限撤单 OK：min_new=3, 无明细, 无模板")

    # 2) 登记一副已制模板（倒序刻度，验证规整）-> 恢复出单
    html = post("/templates", {"name": "T-01", "a": "660", "b": "35"})
    assert "恢复出单" in html
    run, details, tpls = latest(db_path)
    assert run["status"] == "active" and run["min_new"] == 2
    assert len(tpls) == 1 and (tpls[0]["a"], tpls[0]["b"]) == (35, 660)
    m1 = next(d for d in details if d["label"] == "门1")
    assert m1["is_new"] == 0 and m1["orientation"] == "top"
    print("[2] 登记后恢复 OK：min_new=2, 门1 用已制 T-01 靠门顶")

    # 3) 换端场景：镜像孔位，一副新模板两端各服务一门
    html = doors([
        ("门A", 800, "35", "760"),
        ("门B", 800, "40", "765"),
    ], 1)
    run, details, tpls = latest(db_path)
    assert run["status"] == "active" and run["min_new"] == 1
    da = next(d for d in details if d["label"] == "门A")
    db_ = next(d for d in details if d["label"] == "门B")
    assert da["orientation"] == "top" and db_["orientation"] == "bottom"
    assert (db_["upper_pos"], db_["lower_pos"]) == (40, 765)
    assert (db_["a"], db_["b"]) == (35, 760)
    print("[3] 换端 OK：单副 (35,760)，门A靠门顶、门B靠门底(换算40,765)")

    # 4) 改孔位使两扇门需求不同，上限 1 -> 再次撤单，已制模板保留
    html = doors([
        ("门A", 800, "35", "760"),
        ("门B", 800, "50", "700"),
    ], 1)
    run, details, tpls = latest(db_path)
    assert run["status"] == "withdrawn" and run["min_new"] == 2
    assert details == [] and len(tpls) == 1
    print("[4] 改孔位重排超限 OK：min_new=2, 已制模板 T-01 仍保留")

    # 5) 录入非法数据 -> 报错且不产生新 run
    html = doors([("坏门", 0, "35", "660")], 1)
    assert "门高须在" in html
    run2, _, _ = latest(db_path)
    assert run2["min_new"] == 2  # 仍是上一次的 run
    print("[5] 非法录入被拒 OK，历史 run 未被覆盖")

    print("ALL SMOKE CHECKS PASSED")


if __name__ == "__main__":
    main(sys.argv[1])
