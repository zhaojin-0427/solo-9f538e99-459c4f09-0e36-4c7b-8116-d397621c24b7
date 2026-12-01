"""Flask 端到端测试：换端出单、超限撤单、登记模板后恢复、改孔位重排、
重排中断后的上限恢复与旧库补填。"""

import json
import tempfile
import unittest
from pathlib import Path

from app import create_app
from app import db


class WebFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.app = create_app(db_path=self.db_path)
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def _restart(self):
        """模拟进程重启：同一数据库文件重建应用。"""
        self.app = create_app(db_path=self.db_path)
        self.client = self.app.test_client()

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

    def test_limit_zero_interrupted_delete_recovers_over_limit(self):
        # 上限 0 + 唯一配套模板 -> 出单（无需新制）
        self._add_template("T-01", 35, 660)
        self._submit_doors([("门1", 700, "35", "660")], limit=0)
        run, _, _ = self._latest()
        self.assertEqual((run["status"], run["min_new"]), ("active", 0))

        # 模拟「删除模板时重排中断」：delete_template 已提交（run 被清空），
        # save_run 未执行；已确认的上限 0 仍应留在卷上
        db.delete_template(self.app, 1)
        self.assertIsNone(db.load_latest_run(self.app)[0])
        self.assertEqual(db.get_setting(self.app, "limit_value"), "0")

        # 首页：按保存的上限 0 自动重排 -> 超限撤单，而不是当成 12 出单
        text = self.client.get("/").get_data(as_text=True)
        self.assertIn("待重排", text)
        self.assertIn("超限，钻孔单已撤下", text)
        self.assertNotIn("当前钻孔单有效", text)
        run, _, _ = self._latest()
        self.assertEqual(run["status"], "withdrawn")
        self.assertEqual(run["limit_value"], 0)
        self.assertEqual(run["min_new"], 1)

        # 重启后再登记一副不配套的模板：仍超限，绝不开出需新制的钻孔单
        self._restart()
        resp = self._add_template("T-02", 100, 200)
        text = resp.get_data(as_text=True)
        self.assertIn("仍超限", text)
        self.assertNotIn("当前钻孔单有效", text)
        run, _, _ = self._latest()
        self.assertEqual(run["status"], "withdrawn")
        self.assertEqual(run["limit_value"], 0)

    def test_stale_ledger_run_replanned_on_index(self):
        self._submit_doors([("门1", 700, "35", "660")], limit=1)
        run, _, _ = self._latest()
        self.assertEqual((run["status"], run["min_new"]), ("active", 1))

        # 模拟「登记模板后重排中断」：模板已入库，run 还是按旧台账算的
        db.insert_template(self.app, "T-01", 35, 660)
        text = self.client.get("/").get_data(as_text=True)
        self.assertIn("待重排", text)
        run, details, _ = self._latest()
        self.assertEqual(run["min_new"], 0)  # 用上了新登记的已制模板
        self.assertEqual(run["ledger_seq"], db.ledger_seq(self.app))
        self.assertEqual(details[0]["is_new"], 0)

    def test_missing_limit_prompts_refill_and_ledger_waits(self):
        # 旧库中断后的状态：门批在、台账在，run 与上限记录都没有
        self._submit_doors([("门1", 700, "35", "660")], limit=1)
        self._add_template("T-01", 35, 660)
        with db.connect(self.app) as conn:
            conn.execute("DELETE FROM run_door")
            conn.execute("DELETE FROM run")
            conn.execute("DELETE FROM setting WHERE key = 'limit_value'")

        text = self.client.get("/").get_data(as_text=True)
        self.assertIn("待补填新制上限", text)
        self.assertIn("保存上限并重排", text)
        self.assertNotIn("当前钻孔单有效", text)

        # 补填之前：台账照常登记/删除，但不出单也不报超限
        resp = self._add_template("T-02", 40, 660)
        self.assertIn("暂不重排", resp.get_data(as_text=True))
        self.assertIsNone(db.load_latest_run(self.app)[0])
        self.assertEqual(len(db.load_templates(self.app)), 2)
        resp = self.client.post("/templates/2/delete", follow_redirects=True)
        self.assertIn("暂不重排", resp.get_data(as_text=True))
        self.assertEqual(len(db.load_templates(self.app)), 1)
        self.assertIsNone(db.load_latest_run(self.app)[0])

        # 补填上限 -> 立即按当前台账出单
        resp = self.client.post("/limit", data={"limit": "0"},
                                follow_redirects=True)
        text = resp.get_data(as_text=True)
        self.assertIn("当前钻孔单有效", text)
        run, _, _ = self._latest()
        self.assertEqual((run["status"], run["min_new"]), ("active", 0))
        self.assertEqual(run["limit_value"], 0)

    def test_old_db_limit_taken_from_latest_run(self):
        # 旧库：只有 run 记录上限（设置表还没有 limit_value）
        self._submit_doors(
            [("门1", 700, "35", "660"),
             ("门2", 700, "40", "660")], limit=2)
        with db.connect(self.app) as conn:
            conn.execute("DELETE FROM setting")

        # 重启迁移：取最近一笔 run 的上限（2）作为已确认上限
        self._restart()
        self.assertEqual(db.get_setting(self.app, "limit_value"), "2")

        # 删掉配套模板以外的场景：登记一副只配套门1的模板后中断，
        # 首页按迁出的上限 2 重排 -> min_new=1，仍在限内出单
        db.insert_template(self.app, "T-01", 35, 660)
        text = self.client.get("/").get_data(as_text=True)
        self.assertIn("当前钻孔单有效", text)
        run, _, _ = self._latest()
        self.assertEqual(run["limit_value"], 2)
        self.assertEqual(run["min_new"], 1)

    def test_fresh_db_limit_input_blank_not_default_12(self):
        text = self.client.get("/").get_data(as_text=True)
        # 上限未确认过：输入框留空，绝不默认填 12
        self.assertIn('name="limit"', text)
        self.assertIn('value=""', text)


if __name__ == "__main__":
    unittest.main()
