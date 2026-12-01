"""暗铰链杯孔钻孔模板规划 —— 纯计算模块（不依赖 Flask）。

业务约定
--------
* 门高 H、孔位均为整毫米；门上孔位一律从门顶起量，取值 1..H-1。
* 一副模板有两个孔，刻度记为 (a, b) 且 a < b，刻度从靠模端起量。
* 整副模板可靠门顶或靠门底放置：
    - 靠门顶：两孔在门上的坐标就是 (a, b)（a 为上杯孔，b 为下杯孔）；
    - 靠门底：门顶坐标换算为 (H-b, H-a)。
* 模板适用于某扇门，当且仅当某一靠端下两孔换算后 **同时** 落入该门
  上杯孔、下杯孔各自的候选位置集合。
* 已制模板存原刻度，使用成本为 0；未制作过的 (a, b) 每副成本为 1。
  求覆盖整批门所需新制模板的最少副数，以及逐门的模板与靠端分配。
"""

from dataclasses import dataclass

TOP = "top"
BOTTOM = "bottom"

MAX_DOORS = 12
MAX_POSITIONS = 8
MAX_HEIGHT = 3000


@dataclass(frozen=True)
class Door:
    label: str
    height: int
    uppers: tuple
    lowers: tuple


@dataclass(frozen=True)
class MadeTemplate:
    tid: int
    name: str
    a: int
    b: int


def normalize_pair(a, b):
    """模板两孔按刻度从小到大规整为 (a, b)，a < b。"""
    a, b = int(a), int(b)
    return (a, b) if a < b else (b, a)


def orientations_for(pair, door):
    """返回模板 pair 对门 door 可用的靠端列表（靠门顶优先排序）。"""
    a, b = pair
    upper_set = set(door.uppers)
    lower_set = set(door.lowers)
    result = []
    if a in upper_set and b in lower_set:
        result.append(TOP)
    if door.height - b in upper_set and door.height - a in lower_set:
        result.append(BOTTOM)
    return result


def validate_door(height, uppers, lowers):
    """校验一扇门的录入数据，返回错误信息列表（空列表表示通过）。"""
    errors = []

    if not isinstance(height, int) or isinstance(height, bool):
        errors.append("门高必须是整数毫米")
        return errors
    if not (1 <= height <= MAX_HEIGHT):
        errors.append(f"门高须在 1..{MAX_HEIGHT} 毫米之间")

    for name, positions in (("上杯孔", uppers), ("下杯孔", lowers)):
        if not positions:
            errors.append(f"{name}候选位至少填写 1 个")
            continue
        if len(positions) > MAX_POSITIONS:
            errors.append(f"{name}候选位最多 {MAX_POSITIONS} 个，当前 {len(positions)} 个")
        if len(set(positions)) != len(positions):
            errors.append(f"{name}候选位存在重复孔位")
        for p in positions:
            if not isinstance(p, int) or isinstance(p, bool):
                errors.append(f"{name}孔位必须是整数毫米")
            elif not (1 <= p < height):
                errors.append(f"{name}孔位 {p} 超出有效范围 1..{height - 1}")

    if uppers and lowers and not errors:
        if max(uppers) >= min(lowers):
            errors.append("上杯孔位必须全部小于下杯孔位（上孔在上、下孔在下）")
    return errors


def solve(doors, made_templates, limit):
    """求最小新制模板数与逐门分配。

    参数
    ----
    doors: list[Door]
    made_templates: list[MadeTemplate]，已制模板（原刻度）
    limit: int，本批允许新制模板的上限

    返回 dict，关键字段：
      feasible      全部门是否存在可覆盖的模板
      min_new       最少需新制副数（不可行时为 None）
      within_limit  min_new <= limit
      new_templates 新模板钻孔清单 [{seq, a, b}]
      assignments   逐门分配（含靠端、换算后实际孔位）
      selected      本方案选用的全部模板（含已制）
    """
    n = len(doors)
    full_mask = (1 << n) - 1

    # 1) 收集候选模板：全部已制模板 + 每扇门 U×L 组合（去重）
    pairs = {}
    for tpl in made_templates:
        pairs[(tpl.a, tpl.b)] = tpl
    for door in doors:
        for u in set(door.uppers):
            for low in set(door.lowers):
                if u < low:
                    pairs.setdefault((u, low), None)

    # 2) 每个候选模板计算可覆盖门的位掩码
    candidate_sets = []
    for pair, tpl in pairs.items():
        mask = 0
        for i, door in enumerate(doors):
            if orientations_for(pair, door):
                mask |= 1 << i
        if mask:
            candidate_sets.append(
                {
                    "pair": pair,
                    "mask": mask,
                    "cost": 0 if tpl is not None else 1,
                    "template": tpl,
                }
            )

    result = {
        "feasible": False,
        "limit": limit,
        "min_new": None,
        "within_limit": False,
        "new_templates": [],
        "assignments": [None] * n,
        "selected": [],
    }

    union_mask = 0
    for cs in candidate_sets:
        union_mask |= cs["mask"]
    if union_mask != full_mask:
        # 正常录入校验下不会发生：每扇门自身的 U×L 总能覆盖自己
        return result

    # 3) 位掩码 DP 求最小成本集合覆盖
    #    dp[mask] = 覆盖 mask 这些门所需的最少新制副数
    #    （已制模板成本 0，新模板成本 1）
    inf = len(candidate_sets) + 1
    state_count = 1 << n
    dp = [inf] * state_count
    parent = [None] * state_count
    dp[0] = 0

    for si, cs in enumerate(candidate_sets):
        mask, cost = cs["mask"], cs["cost"]
        for state in range(state_count):
            if dp[state] == inf:
                continue
            new_state = state | mask
            new_cost = dp[state] + cost
            if new_cost < dp[new_state]:
                dp[new_state] = new_cost
                parent[new_state] = (si, state)

    # 4) 回溯选用的模板
    chosen_indices = []
    state = full_mask
    while state:
        si, prev_state = parent[state]
        chosen_indices.append(si)
        state = prev_state
    selected = [candidate_sets[i] for i in chosen_indices]

    new_pairs = sorted({cs["pair"] for cs in selected if cs["cost"] == 1})
    new_seq = {pair: i + 1 for i, pair in enumerate(new_pairs)}

    # 5) 逐门分配：已制模板优先认领，靠门顶与靠门底都可行时优先靠门顶
    ordered = sorted(selected, key=lambda cs: (cs["cost"], cs["pair"]))
    assignments = [None] * n
    for cs in ordered:
        pair = cs["pair"]
        tpl = cs["template"]
        for i, door in enumerate(doors):
            if assignments[i] is not None or not (cs["mask"] >> i) & 1:
                continue
            opts = orientations_for(pair, door)
            orientation = TOP if TOP in opts else BOTTOM
            if orientation == TOP:
                upper_pos, lower_pos = pair
            else:
                upper_pos = door.height - pair[1]
                lower_pos = door.height - pair[0]
            assignments[i] = {
                "door_index": i,
                "a": pair[0],
                "b": pair[1],
                "orientation": orientation,
                "upper_pos": upper_pos,
                "lower_pos": lower_pos,
                "is_new": tpl is None,
                "template_id": tpl.tid if tpl else None,
                "template_name": tpl.name if tpl else None,
                "new_seq": new_seq.get(pair),
            }

    result.update(
        {
            "feasible": True,
            "min_new": dp[full_mask],
            "within_limit": dp[full_mask] <= limit,
            "new_templates": [
                {"seq": seq, "a": pair[0], "b": pair[1]}
                for pair, seq in new_seq.items()
            ],
            "assignments": assignments,
            "selected": [
                {
                    "a": cs["pair"][0],
                    "b": cs["pair"][1],
                    "is_new": cs["cost"] == 1,
                    "template_id": cs["template"].tid if cs["template"] else None,
                    "template_name": cs["template"].name if cs["template"] else None,
                }
                for cs in ordered
            ],
        }
    )
    return result
