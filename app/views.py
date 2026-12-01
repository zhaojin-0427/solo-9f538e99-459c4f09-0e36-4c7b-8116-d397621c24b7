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


def _parse_limit(raw):
    """解析上限录入，返回 (limit, 错误信息)；通过时错误信息为 None。"""
    raw = raw.strip()
    if not raw:
        return None, "请填写本批新制模板上限（不小于 0 的整数）。"
    if not _INT_RE.match(raw) or int(raw) < 0:
        return None, "新制模板上限必须是不小于 0 的整数。"
    return int(raw), None


def _current_limit(app):
    """已确认的新制上限；找不到（未确认过）时返回 None。

    优先读 setting 表（跨重排、跨重启保留）；旧库尚未迁移出 setting
    记录时，回退到最近一笔钻孔单/超限记录里的上限。绝不擅自用默认值。
    """
    val = db.get_setting(app, "limit_value")
    if val is not None:
        return int(val)
    run, _ = db.load_latest_run(app)
    return run["limit_value"] if run else None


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


def _flash_run(run, verb):
    """按最新一笔 run 的状态提示出单/超限。"""
    if run["status"] == "active":
        flash(f"{verb}：最少新制 {run['min_new']} 副，"
              f"未超过上限 {run['limit_value']} 副。", "ok")
    else:
        flash(f"{verb}：最少需新制 {run['min_new']} 副，"
              f"超过上限 {run['limit_value']} 副，旧钻孔单已撤下；"
              "已制模板保留。", "warn")


@bp.route("/", methods=["GET"])
def index():
    app = current_app
    door_rows = db.load_doors(app)
    templates = db.load_templates(app)
    run, details = db.load_latest_run(app)
    limit_value = _current_limit(app)
    need_limit = False
    recovered = False
    if door_rows:
        if limit_value is None:
            # 门批还在却找不到上限（上次重排中断等）：提示补填，
            # 补填之前不出单也不报超限
            need_limit = True
        elif run is None or run["ledger_seq"] != db.ledger_seq(app):
            # 上限还在，但钻孔结果缺失或对应旧台账：先标明待重排，
            # 再按保存的上限和当前台账恢复出单或报超限
            _recompute(app, limit_value)
            run, details = db.load_latest_run(app)
            recovered = True
    plan = json.loads(run["plan_json"]) if run and run["plan_json"] else None
    return render_template(
        "index.html",
        door_rows=door_rows,
        templates=templates,
        run=run,
        details=details,
        plan=plan,
        limit_value=limit_value,
        need_limit=need_limit,
        recovered=recovered,
        max_doors=MAX_DOORS,
        max_height=MAX_HEIGHT,
    )


@bp.route("/doors", methods=["POST"])
def submit_doors():
    limit, err = _parse_limit(request.form.get("limit", ""))
    if err:
        flash(err, "error")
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

    # 门批与确认的上限同一事务落库，随后的重排即使中断上限也在
    db.replace_doors(current_app, doors, limit)
    if _recompute(current_app, limit):
        run, _ = db.load_latest_run(current_app)
        _flash_run(run, "已重排并出单" if run["status"] == "active"
                   else "重排完成")
    return redirect(url_for("main.index"))


@bp.route("/limit", methods=["POST"])
def set_limit():
    """补填/改填新制上限：保存后立即按当前门批与台账重排。"""
    limit, err = _parse_limit(request.form.get("limit", ""))
    if err:
        flash(err, "error")
        return redirect(url_for("main.index"))
    db.set_setting(current_app, "limit_value", limit)
    flash(f"已确认本批新制模板上限为 {limit} 副。", "ok")
    if _recompute(current_app, limit):
        run, _ = db.load_latest_run(current_app)
        _flash_run(run, "按确认的上限恢复出单" if run["status"] == "active"
                   else "按确认的上限重排")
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

    limit = _current_limit(current_app)
    if limit is None:
        # 上限未确认：台账照常登记，但暂不重排，等木工补填上限
        flash(f"已登记已制模板「{name}」刻度 ({a}, {b})，按原刻度保存。"
              "尚未确认本批新制上限：暂不重排，补填上限后再出单或报超限。",
              "warn")
    else:
        flash(f"已登记已制模板「{name}」刻度 ({a}, {b})，按原刻度保存并重排。",
              "ok")
        if _recompute(current_app, limit):
            run, _ = db.load_latest_run(current_app)
            _flash_run(run, "恢复出单" if run["status"] == "active"
                       else "仍超限")
    return redirect(url_for("main.index"))


@bp.route("/templates/<int:template_id>/delete", methods=["POST"])
def remove_template(template_id):
    tpl = db.get_template(current_app, template_id)
    if tpl is None:
        flash("该模板不存在。", "error")
        return redirect(url_for("main.index"))
    # 先取上限：删除会清空 run 表，但 setting 里的已确认上限不受影响
    limit = _current_limit(current_app)
    db.delete_template(current_app, template_id)
    if limit is None:
        # 上限未确认：台账照常删除，但暂不重排，等木工补填上限
        flash(f"已删除已制模板「{tpl.name}」({tpl.a}, {tpl.b})。"
              "尚未确认本批新制上限：暂不重排，补填上限后再出单或报超限。",
              "warn")
    else:
        flash(f"已删除已制模板「{tpl.name}」({tpl.a}, {tpl.b}) 并重排。", "ok")
        if _recompute(current_app, limit):
            run, _ = db.load_latest_run(current_app)
            _flash_run(run, "重排后出单" if run["status"] == "active"
                       else "重排后超限")
    return redirect(url_for("main.index"))
