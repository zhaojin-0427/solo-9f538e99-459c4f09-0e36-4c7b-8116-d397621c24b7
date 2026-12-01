"""Flask 端到端测试：换端出单、超限撤单、登记模板后恢复、改孔位重排。"""

import json
import tempfile
import unittest
from pathlib import Path

from app import create_app
from app import db


class WebFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        db_path = Path(self.tmp.name) / "test.db"
        self.app = create_app(db_path=db_path)
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def _submit_doors(self, rows, limit):
        data = {"limit": str(limit)}
        for i, (label, h, up, low) in enumerate(rows, start=1):
            data[f"label_{i}"] = label
            data[f"height_{i}"] = str(h)
            data[f"uppers_{i}"] = up
            data[f"lowers_{i}"] = low
        return self.client.post("/doors", data=data,
                                follow_redirects=True)

    def _add_template(self, name, a, b):
        return self.client.post(
            "/templates",
            data={"name": name, "a": str(a), "b": str(b)},
            follow_redirects=True,
        )

    def _latest(self):
        run, details = db.load_latest_run(self.app)
        plan = json.loads(run["plan_json"]) if run["plan_json"] else None
        return run, details, plan

    def test_index_get_empty(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("暗铰链", resp.get_data(as_text=True))

    def test_invalid_form_shows_flash_and_no_run(self):
        resp = self._submit_doors(
            [("门1", 0, "35", "660")], limit=12)
        self.assertIn("门高", resp.get_data(as_text=True))
        self.assertIsNone(db.load_latest_run(self.app)[0])

    def test_bottom_orientation_full_flow(self):
        # H=800。门1 候选 (35,760)，门2 候选 (40,765)（镜像孔位）。
        # (35,760) 对门1 靠门顶、对门2 靠门底（换算后 (40,765)），
        # 一副模板即可覆盖。
        resp = self._submit_doors(
            [("门1", 800, "35", "760"),
             ("门2", 800, "40", "765")], limit=12)
        text = resp.get_data(as_text=True)
        self.assertIn("当前钻孔单有效", text)
        run, details, plan = self._latest()
        self.assertEqual(run["status"], "active")
        self.assertEqual(run["min_new"], 1)
        self.assertEqual(plan["new_templates"],
                         [{"seq": 1, "a": 35, "b": 760}])
        orient = {d["label"]: d["orientation"] for d in details}
        self.assertEqual(orient["门1"], "top")
        self.assertEqual(orient["门2"], "bottom")
        m2 = next(d for d in details if d["label"] == "门2")
        self.assertEqual((m2["upper_pos"], m2["lower_pos"]), (40, 765))
        # 钻孔清单与逐门说明都出现在页面上
        self.assertIn("新1", text)
        self.assertIn("靠门底", text)

    def test_over_limit_withdraws_then_register_recovers(self):
        # 三扇门各自需要不同模板 -> 最少新制 3 副
        rows = [
            ("门1", 700, "35", "660"),
            ("门2", 700, "40", "660"),
            ("门3", 700, "45", "660"),
        ]
        resp = self._submit_doors(rows, limit=2)
        text = resp.get_data(as_text=True)
        self.assertIn("超限", text)
        run, details, plan = self._latest()
        self.assertEqual(run["status"], "withdrawn")
        self.assertEqual(run["min_new"], 3)
        self.assertIsNone(plan)
        self.assertEqual(details, [])  # 撤单不落钻孔明细
        self.assertIn("旧钻孔单已撤下", text)

        # 登记一副已制模板（按原刻度），覆盖门1 -> 只需新制 2 副，恢复出单
        resp = self._add_template("T-01", 35, 660)
        text = resp.get_data(as_text=True)
        self.assertIn("恢复出单", text)
        run, details, plan = self._latest()
        self.assertEqual(run["status"], "active")
        self.assertEqual(run["min_new"], 2)
        self.assertEqual(len(plan["new_templates"]), 2)
        asg1 = next(d for d in details if d["label"] == "门1")
        self.assertEqual(asg1["is_new"], 0)
        self.assertEqual(asg1["template_id"], 1)
        self.assertIn("已制#1", text)
        # 已制模板仍在台账
        self.assertEqual(len(db.load_templates(self.app)), 1)

        # 再登记覆盖门2、门3 的已制模板 -> 无需新制
        self._add_template("T-02", 40, 660)
        self._add_template("T-03", 45, 660)
        run, details, plan = self._latest()
        self.assertEqual(run["status"], "active")
        self.assertEqual(run["min_new"], 0)
        self.assertEqual(plan["new_templates"], [])
        self.assertEqual(len(db.load_templates(self.app)), 3)

    def test_modify_positions_triggers_replan(self):
        self._submit_doors(
            [("门1", 700, "35", "660"),
             ("门2", 700, "40", "660")], limit=1)
        run, _, _ = self._latest()
        self.assertEqual(run["status"], "withdrawn")
        self.assertEqual(run["min_new"], 2)

        # 把门2孔位改成与门1一致 -> 一副新模板即可，恢复出单
        resp = self._submit_doors(
            [("门1", 700, "35", "660"),
             ("门2", 700, "35", "660")], limit=1)
        self.assertIn("当前钻孔单有效", resp.get_data(as_text=True))
        run, details, plan = self._latest()
        self.assertEqual(run["status"], "active")
        self.assertEqual(run["min_new"], 1)
        self.assertEqual(len(details), 2)

    def test_delete_template_can_breach_again(self):
        rows = [
            ("门1", 700, "35", "660"),
            ("门2", 700, "40", "660"),
        ]
        self._submit_doors(rows, limit=1)  # 需 2 副，超限
        self._add_template("T-01", 35, 660)  # 恢复（新制 1）
        run, _, _ = self._latest()
        self.assertEqual(run["status"], "active")

        resp = self.client.post("/templates/1/delete",
                                follow_redirects=True)
        text = resp.get_data(as_text=True)
        run, details, _ = self._latest()
        self.assertEqual(run["status"], "withdrawn")
        self.assertEqual(run["min_new"], 2)
        self.assertEqual(details, [])
        self.assertIn("钻孔单已撤下", text)
        self.assertEqual(db.load_templates(self.app), [])

    def test_duplicate_template_name_rejected(self):
        self._add_template("T-01", 35, 660)
        resp = self._add_template("T-01", 40, 660)
        self.assertIn("登记失败", resp.get_data(as_text=True))
        self.assertEqual(len(db.load_templates(self.app)), 1)

    def test_template_pair_normalized_on_save(self):
        self._add_template("T-09", 660, 35)  # 倒序录入
        tpls = db.load_templates(self.app)
        self.assertEqual((tpls[0].a, tpls[0].b), (35, 660))

    def test_made_templates_survive_over_limit(self):
        self._add_template("T-keep", 35, 660)
        self._submit_doors(
            [("门1", 700, "35", "660"),
             ("门2", 700, "40", "660"),
             ("门3", 700, "45", "660")], limit=0)
        # 上限 0 必然超限撤单，但台账保留
        run, _, _ = self._latest()
        self.assertEqual(run["status"], "withdrawn")
        self.assertEqual(len(db.load_templates(self.app)), 1)


if __name__ == "__main__":
    unittest.main()
