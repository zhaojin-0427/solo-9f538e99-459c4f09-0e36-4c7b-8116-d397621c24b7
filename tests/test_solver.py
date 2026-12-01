"""solver 算法测试：含与暴力枚举（子集枚举）的对拍。"""

import itertools
import unittest

from app.solver import BOTTOM, MAX_DOORS, MAX_POSITIONS, Door, MadeTemplate, \
    normalize_pair, orientations_for, solve, validate_door


def brute_force_min_new(doors, made):
    """穷举所有候选模板子集，求能覆盖全部门的最少新制副数。"""
    made_pairs = {(t.a, t.b) for t in made}
    candidates = set(made_pairs)
    for d in doors:
        for u in set(d.uppers):
            for low in set(d.lowers):
                if u < low:
                    candidates.add((u, low))
    candidates = sorted(candidates)
    n = len(doors)
    full = (1 << n) - 1
    best = None
    for r in range(len(candidates) + 1):
        for subset in itertools.combinations(candidates, r):
            covered = 0
            for i, d in enumerate(doors):
                if any(orientations_for(pair, d) for pair in subset):
                    covered |= 1 << i
            if covered == full:
                cost = sum(1 for p in subset if p not in made_pairs)
                best = cost if best is None else min(best, cost)
        if best is not None:
            return best
    return None


def make_door(label, h, uppers, lowers):
    return Door(label=label, height=h, uppers=tuple(uppers),
                lowers=tuple(lowers))


class TestOrientation(unittest.TestCase):
    def test_top_match(self):
        d = make_door("门1", 700, [35], [660])
        self.assertEqual(orientations_for((35, 660), d), ["top"])

    def test_bottom_flip_match(self):
        # 门高 700：刻度 (40, 665) 靠门底 -> 门顶坐标 (35, 660)
        d = make_door("门1", 700, [35], [660])
        self.assertEqual(orientations_for((40, 665), d), ["bottom"])

    def test_both_orientations(self):
        # 对称门：(35, 665) 在 700 高门上靠顶给 (35,665)，
        # 靠门底给 (35,665)，两种靠端都成立
        d = make_door("门1", 700, [35], [665])
        self.assertEqual(orientations_for((35, 665), d),
                         ["top", "bottom"])

    def test_no_match(self):
        d = make_door("门1", 700, [35], [660])
        self.assertEqual(orientations_for((36, 660), d), [])

    def test_bottom_flip_against_candidates(self):
        # 多候选位：换算后必须同时对上各自的候选集合
        d = make_door("门2", 800, [35, 40], [720, 760])
        # (40,765) 靠门底 -> (35,760)，上 35、下 760 都在候选内
        self.assertEqual(orientations_for((40, 765), d), ["bottom"])
        # (39,765) 靠门底 -> (35,761)，下孔 761 不在候选内
        self.assertEqual(orientations_for((39, 765), d), [])


class TestSolve(unittest.TestCase):
    def test_same_pair_covers_many_doors(self):
        doors = [make_door(f"门{i}", 700, [35], [660]) for i in range(3)]
        r = solve(doors, [], MAX_DOORS)
        self.assertTrue(r["feasible"])
        self.assertEqual(r["min_new"], 1)
        self.assertTrue(r["within_limit"])
        self.assertEqual(r["new_templates"],
                         [{"seq": 1, "a": 35, "b": 660}])
        self.assertTrue(all(a["orientation"] == "top"
                            for a in r["assignments"]))

    def test_distinct_pairs_one_per_door(self):
        doors = [
            make_door("门1", 700, [35], [660]),
            make_door("门2", 700, [40], [660]),
            make_door("门3", 700, [45], [660]),
        ]
        r = solve(doors, [], MAX_DOORS)
        self.assertEqual(r["min_new"], 3)
        self.assertEqual([t["a"] for t in r["new_templates"]],
                         [35, 40, 45])

    def test_made_template_costs_zero_and_is_chosen(self):
        doors = [
            make_door("门1", 700, [35], [660]),
            make_door("门2", 700, [40], [660]),
        ]
        made = [MadeTemplate(tid=1, name="T1", a=35, b=660)]
        r = solve(doors, made, MAX_DOORS)
        self.assertEqual(r["min_new"], 1)
        asg1 = r["assignments"][0]
        self.assertFalse(asg1["is_new"])
        self.assertEqual(asg1["template_id"], 1)
        self.assertEqual(asg1["template_name"], "T1")

    def test_limit_breach_flag(self):
        doors = [
            make_door("门1", 700, [35], [660]),
            make_door("门2", 700, [40], [660]),
            make_door("门3", 700, [45], [660]),
        ]
        r = solve(doors, [], limit=2)
        self.assertEqual(r["min_new"], 3)
        self.assertFalse(r["within_limit"])

    def test_bottom_orientation_saves_a_template(self):
        # H=800。门A 候选 (35,760)，门B 候选 (40,765)（恰为前者镜像）。
        # 一副 (35,760)：门A 靠门顶；门B 靠门底换算 (800-760,800-35)
        # = (40,765)，同样命中 -> 只需新制 1 副。
        doors = [
            make_door("门A", 800, [35], [760]),
            make_door("门B", 800, [40], [765]),
        ]
        r = solve(doors, [], MAX_DOORS)
        self.assertEqual(r["min_new"], 1)
        self.assertEqual(r["new_templates"],
                         [{"seq": 1, "a": 35, "b": 760}])
        asg_a, asg_b = r["assignments"]
        self.assertEqual(asg_a["orientation"], "top")
        self.assertEqual((asg_a["upper_pos"], asg_a["lower_pos"]),
                         (35, 760))
        self.assertEqual(asg_b["orientation"], "bottom")
        self.assertEqual((asg_b["upper_pos"], asg_b["lower_pos"]),
                         (40, 765))

    def test_assignments_always_hit_candidates(self):
        doors = [
            make_door("A", 600, [30, 35], [520, 560]),
            make_door("B", 750, [35, 40], [680, 710]),
            make_door("C", 900, [40], [820]),
        ]
        r = solve(doors, [], MAX_DOORS)
        self.assertTrue(r["feasible"])
        for i, d in enumerate(doors):
            asg = r["assignments"][i]
            self.assertIn(asg["upper_pos"], d.uppers)
            self.assertIn(asg["lower_pos"], d.lowers)
            if asg["orientation"] == "top":
                self.assertEqual((asg["upper_pos"], asg["lower_pos"]),
                                 (asg["a"], asg["b"]))
            else:
                self.assertEqual(
                    (asg["upper_pos"], asg["lower_pos"]),
                    (d.height - asg["b"], d.height - asg["a"]))

    def test_brute_force_cross_check_random_like(self):
        doors = [
            make_door("A", 700, [35, 40], [600, 660]),
            make_door("B", 700, [35], [665]),
            make_door("C", 800, [40, 45], [720, 760]),
            make_door("D", 800, [35], [760]),
        ]
        made = [MadeTemplate(tid=7, name="T7", a=35, b=665)]
        r = solve(doors, made, MAX_DOORS)
        self.assertEqual(r["min_new"], brute_force_min_new(doors, made))

    def test_brute_force_cross_check_more_cases(self):
        cases = [
            ([make_door("a", 600, [30], [500]),
              make_door("b", 600, [30], [510])], []),
            ([make_door("a", 700, [35, 50], [600, 660]),
              make_door("b", 700, [35, 50], [600, 665]),
              make_door("c", 700, [40], [660])],
             [MadeTemplate(1, "m", 40, 660)]),
            ([make_door(str(i), 500 + i * 10, [35], [400 + i])
              for i in range(5)],
             [MadeTemplate(2, "m2", 35, 402)]),
        ]
        for doors, made in cases:
            r = solve(doors, made, MAX_DOORS)
            self.assertEqual(r["min_new"], brute_force_min_new(doors, made))

    def test_twelve_doors_perf(self):
        doors = [make_door(f"d{i}", 600 + i, [35 + i], [500 + i])
                 for i in range(MAX_DOORS)]
        r = solve(doors, [], MAX_DOORS)
        self.assertTrue(r["feasible"])
        self.assertEqual(r["min_new"], brute_force_min_new(doors, []))


class TestValidation(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(validate_door(700, [35, 40], [660]), [])

    def test_bad_height_and_count(self):
        errs = validate_door(0, [35], [660])
        self.assertTrue(any("门高" in e for e in errs))
        errs = validate_door(700, list(range(1, MAX_POSITIONS + 2)), [660])
        self.assertTrue(any("最多" in e for e in errs))

    def test_empty_positions(self):
        errs = validate_door(700, [], [660])
        self.assertTrue(any("至少" in e for e in errs))

    def test_duplicate_and_range(self):
        errs = validate_door(700, [35, 35], [700])
        self.assertTrue(any("重复" in e for e in errs))
        self.assertTrue(any("范围" in e for e in errs))

    def test_upper_must_be_below_lower(self):
        errs = validate_door(700, [35, 100], [90, 660])
        self.assertTrue(any("上杯孔位必须全部小于" in e for e in errs))

    def test_normalize_pair(self):
        self.assertEqual(normalize_pair(660, 35), (35, 660))


if __name__ == "__main__":
    unittest.main()
