"""Flask 视图：门批录入、已制模板登记/删除、重排与钻孔单展示。"""

import json
import re

from flask import Blueprint, current_app, flash, redirect, render_template, \
    request, url_for

from . import db
from .solver import MAX_DOORS, MAX_HEIGHT, Door, normalize_pair, solve, \
    validate_door

bp = Blueprint("main", __name__)

_INT_RE = re.compile(r"[+-]?\d+$")
_SPLIT_RE = re.compile(r"[,，\s]+")


def parse_int_list(raw):
    """把 '35, 80 120' 之类录入拆成整数列表，出现非整数即报错。"""
    tokens = [t for t in _SPLIT_RE.split(raw.strip()) if t]
    values = []
    for t in tokens:
        if not _INT_RE.match(t):
            raise ValueError(f"孔位必须是整数：{t!r}")
        values.append(int(t))
    return values


def _current_limit(app):
    run, _ = db.load_latest_run(app)
    return run["limit_value"] if run else MAX_DOORS


def _recompute(app, limit):
    """按库中现存门批与已制模板重新求解并落库，返回是否有门批。"""
    door_rows = db.load_doors(app)
    if not door_rows:
        return False
    doors = [
        Door(
            label=r["label"],
            height=r["height"],
            uppers=tuple(int(x) for x in r["uppers"].split(",")),
            lowers=tuple(int(x) for x in r["lowers"].split(",")),
        )
        for r in door_rows
    ]
    result = solve(doors, db.load_templates(app), limit)
    if result["within_limit"]:
        status, plan_json = "active", json.dumps(
            {"new_templates": result["new_templates"],
             "selected": result["selected"]},
            ensure_ascii=False)
        assignments = result["assignments"]
    else:
        # 超限：撤下旧单，仍记录最少需新制副数；已制模板原样保留
        status, plan_json, assignments = "withdrawn", None, None
    db.save_run(app, status, limit, result["min_new"], plan_json,
                assignments, door_rows)
    return True


@bp.route("/", methods=["GET"])
def index():
    door_rows = db.load_doors(current_app)
    templates = db.load_templates(current_app)
    run, details = db.load_latest_run(current_app)
    plan = json.loads(run["plan_json"]) if run and run["plan_json"] else None
    limit_value = run["limit_value"] if run else MAX_DOORS
    return render_template(
        "index.html",
        door_rows=door_rows,
        templates=templates,
        run=run,
        details=details,
        plan=plan,
        limit_value=limit_value,
        max_doors=MAX_DOORS,
        max_height=MAX_HEIGHT,
    )


@bp.route("/doors", methods=["POST"])
def submit_doors():
    limit_raw = request.form.get("limit", "").strip()
    if not _INT_RE.match(limit_raw):
        flash("新制模板上限必须是不小于 0 的整数。", "error")
        return redirect(url_for("main.index"))
    limit = int(limit_raw)
    if limit < 0:
        flash("新制模板上限不能为负数。", "error")
        return redirect(url_for("main.index"))

    doors = []
    form_errors = []
    for i in range(1, MAX_DOORS + 1):
        label = request.form.get(f"label_{i}", "").strip() or f"门{i}"
        height_raw = request.form.get(f"height_{i}", "").strip()
        uppers_raw = request.form.get(f"uppers_{i}", "").strip()
        lowers_raw = request.form.get(f"lowers_{i}", "").strip()
        if not (height_raw or uppers_raw or lowers_raw):
            continue  # 空白行跳过

        try:
            if not _INT_RE.match(height_raw):
                raise ValueError("门高必须是整数毫米")
            height = int(height_raw)
            uppers = parse_int_list(uppers_raw)
            lowers = parse_int_list(lowers_raw)
        except ValueError as exc:
            form_errors.append(f"{label}：{exc}")
            continue

        door_errors = validate_door(height, uppers, lowers)
        if door_errors:
            form_errors.extend(f"{label}：{e}" for e in door_errors)
        else:
            doors.append(Door(label=label, height=height,
                              uppers=tuple(sorted(uppers)),
                              lowers=tuple(sorted(lowers))))

    if not doors:
        form_errors.append("请至少填写 1 扇门。")
    if form_errors:
        for msg in form_errors:
            flash(msg, "error")
        return redirect(url_for("main.index"))

    db.replace_doors(current_app, doors)
    had_run = _recompute(current_app, limit)
    if had_run:
        run, _ = db.load_latest_run(current_app)
        if run["status"] == "active":
            flash(f"已重排并出单：最少新制 {run['min_new']} 副，"
                  f"未超过上限 {limit} 副。", "ok")
        else:
            flash(f"最少需新制 {run['min_new']} 副，超过上限 {limit} 副，"
                  "旧钻孔单已撤下；已制模板保留。", "warn")
    return redirect(url_for("main.index"))


@bp.route("/templates", methods=["POST"])
def add_template():
    name = request.form.get("name", "").strip()
    a_raw = request.form.get("a", "").strip()
    b_raw = request.form.get("b", "").strip()
    if not name:
        flash("模板名称不能为空。", "error")
        return redirect(url_for("main.index"))
    if not (_INT_RE.match(a_raw) and _INT_RE.match(b_raw)):
        flash("两孔刻度必须是整数毫米。", "error")
        return redirect(url_for("main.index"))
    a, b = int(a_raw), int(b_raw)
    if not (1 <= a < MAX_HEIGHT and 1 <= b < MAX_HEIGHT) or a == b:
        flash(f"两孔刻度须为 1..{MAX_HEIGHT - 1} 内互不相同的整数。", "error")
        return redirect(url_for("main.index"))
    a, b = normalize_pair(a, b)
    try:
        db.insert_template(current_app, name, a, b)
    except Exception as exc:  # 重名等 SQLite 约束
        flash(f"登记失败：{exc}", "error")
        return redirect(url_for("main.index"))

    flash(f"已登记已制模板「{name}」刻度 ({a}, {b})，按原刻度保存并重排。",
          "ok")
    if _recompute(current_app, _current_limit(current_app)):
        run, _ = db.load_latest_run(current_app)
        if run["status"] == "active":
            flash(f"恢复出单：最少新制 {run['min_new']} 副，"
                  f"在上限 {run['limit_value']} 副以内。", "ok")
        else:
            flash(f"仍超限：最少需新制 {run['min_new']} 副，"
                  f"上限 {run['limit_value']} 副。", "warn")
    return redirect(url_for("main.index"))


@bp.route("/templates/<int:template_id>/delete", methods=["POST"])
def remove_template(template_id):
    tpl = db.get_template(current_app, template_id)
    if tpl is None:
        flash("该模板不存在。", "error")
        return redirect(url_for("main.index"))
    limit = _current_limit(current_app)
    db.delete_template(current_app, template_id)
    flash(f"已删除已制模板「{tpl.name}」({tpl.a}, {tpl.b}) 并重排。", "ok")
    if _recompute(current_app, limit):
        run, _ = db.load_latest_run(current_app)
        if run["status"] == "active":
            flash(f"重排后出单：最少新制 {run['min_new']} 副。", "ok")
        else:
            flash(f"重排后超限：最少需新制 {run['min_new']} 副，"
                  f"上限 {run['limit_value']} 副，钻孔单已撤下。", "warn")
    return redirect(url_for("main.index"))
