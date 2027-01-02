"""SQLite-backed memory retrieval and whole-layer context clipping tests."""
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from gcx import compaction, knowledge, progress, router
from gcx.router import accept, request, task_prompt
from gcx.state import Store, empty, enqueue


class MemoryRetrievalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.workspace = root / "project"
        self.workspace.mkdir()
        self.store = Store(self.workspace, root / "data")

    def test_idle_updates_do_not_write_and_equal_bm25_scores_prefer_recent_jobs(self):
        with self.store.update() as state:
            for index in range(69):
                compaction.record(state, "", f"支付接口 {index:03} 迁移兼容入口", "通过", job=str(index))
        store = Store(self.workspace, self.store.home)
        with closing(store.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            before = db.total_changes
            with store.update(connection=db):
                pass
            self.assertEqual(db.total_changes, before)
            with store.update(connection=db) as state:
                enqueue(state, "支付接口", "console")
                self.assertEqual([r["job"] for r in state["history_context"]], ["68", "67", "66"])
                self.assertEqual(db.total_changes, before)
            db.rollback()
        self.assertEqual(store.read()["phase"], "idle")

    def test_legacy_json_rebuilds_on_first_recall_and_clear_removes_projection(self):
        with self.store.update() as state:
            compaction.record(state, "", "支付网关校验", "通过", job="a")
        if not self.store._memory_fts:
            self.skipTest("SQLite FTS5 unavailable")
        with closing(self.store.connect()) as db:
            db.execute("DELETE FROM memory_fts")
        with self.store.update() as state:
            enqueue(state, "支付", "console")
            scores = compaction._fts_scores(state["_memory_db"], self.store.key, "支付", 5)
            self.assertIn("recent:0:a", scores)
        with self.store.update() as state:
            knowledge.configure(state, "clear")
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM memory_fts").fetchone(), (0,))

    def test_unrecognized_table_is_never_dropped_or_rewritten(self):
        home = Path(self.tmp.name) / "legacy"
        home.mkdir()
        with closing(sqlite3.connect(home / "projects.sqlite3", isolation_level=None)) as db:
            db.execute("CREATE TABLE memory_fts(workspace, trigram)")
            db.execute("INSERT INTO memory_fts VALUES (?, 'preserve')", (self.store.key,))
        store = Store(self.workspace, home)
        with store.update() as state:
            compaction.record(state, "", "支付网关校验", "通过", job="a")
            enqueue(state, "支付", "console")
            self.assertIn("支付网关", str(knowledge.shared(state)))
        with closing(store.connect()) as db:
            self.assertEqual(db.execute("SELECT * FROM memory_fts").fetchall(), [(store.key, "preserve")])

    def test_fit_only_shrinks_the_frozen_selection_and_keeps_provenance(self):
        state = dict(remember=True, goal="账单", memory_context={"project":"x"*400, "issues":"账单复核"},
                     notes={"project":"任务启动后更新的笔记"})
        original = state.copy()
        trial = state.copy()
        knowledge.fit(trial, 100)
        self.assertEqual(trial["memory_context"], {"issues":"账单复核"})
        self.assertEqual(state, original)
        auto = {"history":"含旧任务摘要，需对照当前项目复核。", "project":"旧数据"}
        for budget in range(100):
            trial = dict(remember=True, auto_context=auto)
            knowledge.fit(trial, budget)
            if trial["auto_context"]:
                self.assertEqual(trial["auto_context"], auto)
                self.assertLessEqual(compaction.size(knowledge.shared(trial)), budget)

    def test_older_report_recovery_requires_exact_prompt_including_payload(self):
        state = dict(empty(), phase="report", tag="nonce", remember=True, context_version=3,
                     step=1, payload_source="codex", payload="完整回执", goal="继续检查")
        old = request(state, "nonce")
        self.assertIn("checkpoint 用 160 字内一句话提炼新的技术事实", old)
        self.assertNotIn("supersedes", old)
        self.assertTrue(router._matches_saved_report(dict(state, asked=old)))
        self.assertFalse(router._matches_saved_report(dict(state, asked=old, payload="其他回执")))
        state["phase"] = "done"
        enqueue(state, "新的任务", "console")
        self.assertIn("supersedes", request(state, "nonce"))

    def test_checked_store_path_wins_over_stale_display_name(self):
        outside = self.workspace.parent / "other"
        outside.mkdir()
        (outside / "AGENTS.md").write_text("outside rules", encoding="utf-8")
        (self.workspace / "AGENTS.md").write_text("local rules", encoding="utf-8")
        with self.store.update() as state:
            state["display_path"] = str(outside)
            enqueue(state, "核对", "console")
            self.assertIn("local rules", state["rule_context"]["text"])
            self.assertNotIn("outside rules", request(state, "x"))

    def test_large_file_mtime_and_never_drop_only_the_drift_warning(self):
        file = self.workspace / "auth.py"
        with patch.object(compaction, "MAX_HASH_BYTES", 3):
            file.write_bytes(b"before")
            signatures = compaction.track_files(self.workspace, "入口 auth.py")
            old = file.stat().st_mtime_ns
            file.write_bytes(b"update")
            os.utime(file, ns=(old, old+2_000_000_000))
            entry = dict(job="origin", checkpoint="入口 auth.py", files=signatures)
            state = dict(checkpoints=[entry])
            result = compaction.recall(state, "auth", [], workspace_path=self.workspace)
            self.assertIn("已变更", result[0]["text"])
            with patch.object(compaction, "RECALL_UNITS", compaction.size(["入口 auth.py"])):
                self.assertFalse(compaction.recall(state, "auth", [], workspace_path=self.workspace))

    def test_failed_index_refresh_rolls_back_partial_changes_only(self):
        if not self.store._memory_fts:
            self.skipTest("SQLite FTS5 unavailable")
        with self.store.update() as state:
            compaction.record(state, "", "支付网关校验", "通过", job="a")
        with closing(self.store.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.set_authorizer(lambda action, table, *_: sqlite3.SQLITE_DENY
                              if action == sqlite3.SQLITE_INSERT and table == "memory_fts" else sqlite3.SQLITE_OK)
            with self.store.update(connection=db) as state:
                compaction.record(state, "", "订单导出校验", "通过", job="b")
            db.commit()
            self.assertEqual(db.execute("SELECT job FROM memory_fts").fetchall(), [("a",)])
        with self.store.update() as state:
            enqueue(state, "导出", "console")
            self.assertIn("订单导出", state["history_context"][0]["text"])
            self.assertTrue(compaction._fts_scores(state["_memory_db"], self.store.key, "导出", 3))

    def test_only_durable_replacements_can_retire_a_checkpoint(self):
        for kind, checkpoint in (("unknown", "支付已改用电子账单"), ("change", ""), ("change", "I1 待处理入口")):
            state = empty()
            compaction.record(state, "", "支付使用兼容入口", "通过", job="old")
            enqueue(state, "支付", "console")
            target = state["history_context"][0]["id"]
            state.update(step=1, mode="workspace-write")
            knowledge.stage(state, "开发进度：调整一处样式")
            knowledge.complete(state, dict(kind=kind, checkpoint=checkpoint, verdict="passed",
                                           supersedes=[target]))
            self.assertNotIn("superseded_by", state["recent_work"][0])

    def test_ambiguous_external_updates_require_review_and_old_rows_cannot_hide_latest(self):
        prior = dict(auto_notes={"progress":dict(job="j",source="report",text="之前",at="2027-01-01T00:00:00Z")})
        data = dict(updated_at="2027-01-02T00:00:00Z", last_sender="codex", latest_summary="已更新支付接口")
        for action in ("plan","dispatch(read,review)","dispatch(other,X)"):
            item = progress.preview(dict(data, recent_history=[dict(sender="codex", action=action)]), {})
            self.assertIsNone(progress.automatic(item))
        last = dict(sender="codex", action="push")
        history = [dict(last, summary="已完成无时间的旧进度"),
                   dict(last, time="2027-01-01T09:00:00Z", summary="已完成不应自动附加的目标"), last]
        item = progress.preview(dict(data, recent_history=history,goal=history[1]["summary"]), prior)
        self.assertEqual(progress.automatic(item)["fields"], {"开发进度":"已更新支付接口"})
        history = [dict(last, summary=f"已完成第{i}步" + "字"*390) for i in range(4)] + [last]
        item = progress.preview(dict(data, recent_history=history, latest_summary="已更新支付接口"+"x"*300), {})
        self.assertIn("已更新支付接口", progress.automatic(item)["fields"]["开发进度"])

    def test_fts_projection_recalls_two_char_cjk_terms_across_large_candidate_pool(self):
        with self.store.update() as state:
            for index in range(45):
                if index == 0:
                    checkpoint = "数据库备份必须在完整性校验通过后才能轮换旧快照"
                elif index == 1:
                    checkpoint = "支付网关回调必须保留 billing/notify.py 的兼容入口"
                else:
                    checkpoint = f"列表组件 {index} 的数据库分页查询默认返回二十条普通卡片记录"
                compaction.record(state, f"进度 {index}", checkpoint, "通过", job=f"job-{index}")

        saved_state = self.store.read()
        self.assertGreater(len(saved_state.get("checkpoints", [])), 35)
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute(
                "SELECT count(*) FROM memory_fts WHERE workspace=?", (self.store.key,)
            ).fetchone()[0], len(saved_state.get("recent_work", [])) +
                len(saved_state.get("checkpoints", [])))

        # Pure Chinese 2-character keyword inside a natural sentence (no ASCII filename hint).
        with self.store.update() as state:
            enqueue(state, "继续排查数据库备份为什么失败", "console")
            self.assertTrue(state.get("history_context"))
            self.assertIn("完整性校验", state["history_context"][0]["text"])
            state["phase"] = "done"

        # Mixed Chinese + file path query.
        with self.store.update() as state:
            enqueue(state, "继续排查支付网关 billing/notify.py", "console")
            self.assertTrue(state.get("history_context"))
            self.assertIn("支付网关", state["history_context"][0]["text"])

    def test_legacy_trigram_fts_table_upgrades_and_missing_fts_falls_back(self):
        db_dir = Path(self.tmp.name) / "legacy-fts"
        db_dir.mkdir()
        with closing(sqlite3.connect(db_dir / "projects.sqlite3")) as db:
            db.execute("""CREATE VIRTUAL TABLE memory_fts USING fts5(
                workspace UNINDEXED, row_key UNINDEXED, job UNINDEXED,
                progress, checkpoint, verdict UNINDEXED,
                milestone UNINDEXED, checkpointable UNINDEXED,
                tokenize='trigram')""")
        upgraded = Store(self.workspace, db_dir)
        with closing(upgraded.connect()) as db:
            sql = db.execute("SELECT sql FROM sqlite_master WHERE name='memory_fts'").fetchone()[0]
            self.assertNotIn("trigram", sql.lower())
        with upgraded.update() as state:
            for index in range(8):
                checkpoint = "权限校验必须在网关层拦截未授权请求" if index == 0 else f"普通模块 {index} 常规记录"
                compaction.record(state, f"进度 {index}", checkpoint, "通过", job=f"j-{index}")
        with upgraded.update() as state:
            enqueue(state, "修复权限问题", "console")
            self.assertIn("权限校验", state["history_context"][0]["text"])
            state["phase"] = "done"

        # Simulate missing FTS table and invalid connection: lexical fallback still works without raising.
        raw = upgraded.read()
        with closing(sqlite3.connect(":memory:")) as empty_db:
            recalled = compaction.recall(raw, "修复权限问题", [], connection=empty_db, workspace=upgraded.key)
            self.assertTrue(recalled)
            self.assertIn("权限校验", recalled[0]["text"])
        recalled_bad = compaction.recall(raw, "修复权限问题", [], connection=object(), workspace=upgraded.key)
        self.assertEqual(recalled_bad, recalled)

    def test_cross_workspace_delete_updates_target_fts_without_polluting_current_store(self):
        other_dir = Path(self.tmp.name) / "other-project"
        other_dir.mkdir()
        other_store = Store(other_dir, self.store.home)

        with self.store.update() as s1:
            compaction.record(s1, "主项目进度", "主项目迁移使用 storage.py 校验哈希", "通过", job="main-1")
        with other_store.update() as s2:
            enqueue(s2, "副项目任务", "console")
            target_job = s2["job"]
            s2["phase"] = "done"
            compaction.record(s2, "副项目进度", "副项目登录入口位于 auth/login.py", "通过", job=target_job)
        latest_event = other_store.events(job=target_job)[-1][0]

        # Delete other_store's thread through self.store (as the Console sidebar does).
        self.store.delete_thread(other_store.path, target_job, latest_event)

        with closing(self.store.connect()) as db:
            main_rows = db.execute(
                "SELECT row_key FROM memory_fts WHERE workspace=?", (self.store.key,)
            ).fetchall()
            other_rows = db.execute(
                "SELECT row_key FROM memory_fts WHERE workspace=?", (other_store.key,)
            ).fetchall()
        self.assertEqual([r[0] for r in main_rows], ["recent:0:main-1"])
        self.assertEqual(other_rows, [])

    def test_context_fit_preserves_verified_auto_context_over_rules_notes_and_history(self):
        state = dict(empty(), remember=True, use_memory=True, goal="继续维护支付网关")
        state["notes"] = {"architecture": "稳定约束" * 150}
        state["rule_context"] = {
            "files": ["AGENTS.md"],
            "text": "\n".join(f"项目规则第 {i} 条约束说明" for i in range(30)),
        }
        state["auto_context"] = {
            "progress": "支付网关已核实",
            "verdict": "通过",
            "issues": {"I1": "回调兼容入口仍待验证"},
        }
        state["memory_context"] = {"architecture": "稳定约束" * 40}
        state["history_context"] = [
            {"job": "old", "text": "旧的支付网关排障经验"},
            {"job": "older", "text": "更早的支付网关经验"},
        ]

        # Budget large enough for auto_context (~100 units), smaller than rule_context (~360 units).
        knowledge.fit(state, 180)

        self.assertLessEqual(compaction.size(knowledge.shared(state)), 180)
        self.assertNotIn("history_context", state)
        self.assertNotIn("memory_context", state)
        self.assertNotIn("rule_context", state)
        self.assertEqual(state["auto_context"]["progress"], "支付网关已核实")
        self.assertEqual(state["auto_context"]["issues"], {"I1": "回调兼容入口仍待验证"})

    def test_cli_store_bridges_agents_rules_before_gui_sets_display_path(self):
        (self.workspace / ".git").mkdir()
        (self.workspace / "AGENTS.md").write_text("Keep database migrations backward compatible.\n", encoding="utf-8")
        with self.store.update() as state:
            self.assertNotIn("display_path", state)
            enqueue(state, "升级数据库记忆检索", "cli")
            self.assertIn("rule_context", state)
            self.assertIn("backward compatible", state["rule_context"]["text"])

    def test_store_does_not_persist_transient_search_connection(self):
        with self.store.update() as state:
            enqueue(state, "创建支付网关", "console")
            self.assertIn("_memory_db", state)
        saved = self.store.read()
        self.assertNotIn("_memory_db", saved)
        self.assertNotIn("_memory_workspace", saved)
        self.assertNotIn("_memory_path", saved)

    def test_supersedes_retires_only_recalled_checkpoint_without_collateral_loss_or_resurrection(self):
        def complete_turn(state, body, **remember):
            state.update(mode="workspace-write", phase="waiting", payload_source="codex",
                         step=1, tag="turn", payload=body)
            knowledge.stage(state, body)
            accept(state, json.dumps(dict(gcx="turn", action="done", text="验收通过", remember=remember)))

        with self.store.update() as state:
            enqueue(state, "建立备份规则", "console")
            complete_turn(state, "开发进度：完成备份校验", kind="change", verdict="passed",
                          checkpoint="自动备份在 storage.py 中必须通过完整性校验后才能轮换")
            enqueue(state, "建立旧版启动方式", "console")
            complete_turn(state, "开发进度：完成启动脚本", kind="change", verdict="passed",
                          checkpoint="更新流程在 storage.py 旁采用外部批处理脚本启动")
            enqueue(state, "建立迁移回滚", "console")
            complete_turn(state, "开发进度：完成迁移回滚", kind="change", verdict="passed",
                          checkpoint="数据目录迁移在 storage.py 中失败时必须原子回滚原目录")
            for idx in range(5):
                enqueue(state, f"常规模块 {idx}", "console")
                complete_turn(state, f"开发进度：模块 {idx}", kind="change", verdict="passed",
                              checkpoint=f"独立模块 {idx} 采用离线渲染接口 module_{idx}.py")

        # Recall storage/update history: C2 (external script) should be in history_context with its C-ID.
        with self.store.update() as state:
            enqueue(state, "重构 storage.py 的更新流程启动方式", "console")
            recalled = state.get("history_context", [])
            launcher = next(item for item in recalled if "外部批处理脚本" in item["text"])
            launcher_id = launcher["id"]
            self.assertRegex(launcher_id, r"^C\d+$")
            self.assertIn("supersedes", request(state, "turn"))

            # Attempt to supersede both the recalled launcher_id AND an un-recalled ID ("C99" / "C8").
            unrecalled_ids = [row["id"] for row in state["checkpoints"]
                              if row["id"] not in {r.get("id") for r in recalled}]
            self.assertTrue(unrecalled_ids)
            replacing_job = state["job"]
            complete_turn(
                state,
                "开发进度：更新启动已迁入安装管理模块",
                kind="change",
                verdict="passed",
                checkpoint="更新流程改由 installation.py 统一校验并启动，弃用外部脚本",
                supersedes=[launcher_id, unrecalled_ids[0], "C999"],
            )
        latest_replacing_event = self.store.events(job=replacing_job)[-1][0]

        saved = self.store.read()
        by_id = {row["id"]: row for row in saved["checkpoints"]}
        self.assertEqual(by_id[launcher_id].get("superseded_by"), replacing_job)
        self.assertNotIn("superseded_by", by_id[unrecalled_ids[0]])
        # Sibling storage.py constraints remain completely intact!
        self.assertTrue(any("完整性校验" in r["checkpoint"] and not r.get("superseded_by")
                            for r in saved["checkpoints"]))
        self.assertTrue(any("原子回滚" in r["checkpoint"] and not r.get("superseded_by")
                            for r in saved["checkpoints"]))

        # Next query on storage.py update flow must NOT recall the superseded external script fact.
        with self.store.update() as state:
            enqueue(state, "检查 storage.py 更新流程与备份校验", "console")
            recalled_text = str(knowledge.shared(state))
            self.assertNotIn("外部批处理脚本", recalled_text)
            self.assertIn("installation.py", recalled_text)
            state["phase"] = "done"
            knowledge.release(state)

        # Superseded memory must not block external /cx progress if the team later reverts externally.
        external = {
            "updated_at": "2027-01-02T10:00:00+08:00",
            "last_sender": "codex",
            "recent_history": [{"action": "push", "sender": "codex"}],
            "latest_summary": "更新流程在 storage.py 旁采用外部批处理脚本启动",
        }
        preview = progress.preview(external, self.store.read())
        self.assertIn("外部批处理脚本", preview["fields"]["开发进度"])

        # Deleting the superseding task removes its own checkpoint without resurrecting launcher_id.
        self.store.delete_thread(self.store.path, replacing_job, latest_replacing_event)
        after_delete = self.store.read()
        self.assertNotIn("installation.py", str(after_delete))
        retired = next(r for r in after_delete["checkpoints"] if r["id"] == launcher_id)
        self.assertEqual(retired.get("superseded_by"), replacing_job)
        with self.store.update() as state:
            enqueue(state, "检查外部批处理脚本更新流程", "console")
            self.assertNotIn("外部批处理脚本", str(knowledge.shared(state)))

    def test_supersedes_rejects_failed_reviews_empty_evidence_and_wrapped_ids(self):
        state = empty()
        for idx in range(6):
            enqueue(state, f"初始化 {idx}", "console")
            checkpoint = ("多屏控制必须保留焦点回退保护 focus.py" if idx == 0
                          else f"辅助模块 {idx} 使用 helper_{idx}.py 入口")
            state.update(mode="workspace-write", phase="waiting", payload_source="codex",
                         step=1, tag="ok", payload=f"开发进度：完成 {idx}")
            knowledge.stage(state, state["payload"])
            accept(state, json.dumps(dict(gcx="ok", action="done", text="通过",
                                          remember=dict(kind="change", verdict="passed", checkpoint=checkpoint))))

        target_id = next(r["id"] for r in state["checkpoints"] if "focus.py" in r["checkpoint"])

        # 1. UIA line-wrap inside supersedes ID (e.g. "C1\n2") must be rejected by _only_prose_changed.
        enqueue(state, "检查 focus.py", "console")
        state.update(mode="workspace-write", phase="waiting", payload_source="codex",
                     step=1, tag="wrap", payload="开发进度：尝试替换 focus.py")
        knowledge.stage(state, state["payload"])
        wrapped = ('{"gcx":"wrap","action":"done","text":"结论",'
                   '"remember":{"kind":"change","verdict":"passed",'
                   '"checkpoint":"改用新方案 focus_v2.py","supersedes":["C1\n2"]}}')
        with self.assertRaises(ValueError):
            accept(state, wrapped)

        # 2. Failed or unverified review must NOT supersede target_id even when recalled.
        for bad_verdict in ("failed", "unverified", "partial"):
            trial = json.loads(json.dumps(state))
            trial.update(mode="workspace-write", phase="waiting", payload_source="codex",
                         step=1, tag="bad", payload="开发进度：尝试替换 focus.py 未成功")
            knowledge.stage(trial, trial["payload"])
            accept(trial, json.dumps(dict(
                gcx="bad", action="done", text="未通过",
                remember=dict(kind="change", verdict=bad_verdict,
                              checkpoint="尝试替换 focus.py 失败因为多屏坐标漂移",
                              supersedes=[target_id]))))
            kept = next(r for r in trial["checkpoints"] if r["id"] == target_id)
            self.assertNotIn("superseded_by", kept, bad_verdict)

    def test_failed_attempts_yield_to_passed_facts_on_features_but_surface_for_troubleshooting(self):
        state = empty()
        records = [
            ("failed", "多屏窗口控制尝试使用 SetForegroundWindow 焦点切换失败，会误触副屏"),
            ("passed", "多屏窗口控制采用 UI Automation 句柄绑定 window_uia.py"),
            ("passed", "多屏窗口缩放比例通过 dpi_scale.py 独立换算"),
            ("passed", "多屏窗口关闭事件在 tray_host.py 中统一拦截"),
            ("passed", "普通日志模块在 logger.py 写入滚动文件"),
            ("passed", "配置读取模块在 config.py 校验字段"),
        ]
        for idx, (verdict, checkpoint) in enumerate(records):
            enqueue(state, f"步骤 {idx}", "console")
            state.update(mode="workspace-write", phase="waiting", payload_source="codex",
                         step=1, tag="step", payload=f"开发进度：步骤 {idx}")
            knowledge.stage(state, state["payload"])
            accept(state, json.dumps(dict(gcx="step", action="done", text="完成",
                                          remember=dict(kind="change", verdict=verdict, checkpoint=checkpoint))))

        # Ordinary feature work on 多屏窗口: the 3 passed facts take priority over the failed attempt.
        feature_turn = json.loads(json.dumps(state))
        enqueue(feature_turn, "为多屏窗口增加快捷键支持", "console")
        feature_history = "\n".join(r["text"] for r in feature_turn.get("history_context", []))
        self.assertIn("window_uia.py", feature_history)
        self.assertNotIn("SetForegroundWindow", feature_history)

        # Troubleshooting work on SetForegroundWindow / 失败原因: the pitfall surfaces explicitly marked.
        debug_turn = json.loads(json.dumps(state))
        enqueue(debug_turn, "排查多屏窗口焦点切换 SetForegroundWindow 为什么失败", "console")
        debug_history = "\n".join(r["text"] for r in debug_turn.get("history_context", []))
        self.assertIn("SetForegroundWindow", debug_history)
        self.assertIn("当时验收：未通过，非当前实现", debug_history)

    def test_cx_recent_history_merges_unconsumed_increments_and_guards_truncation(self):
        truncated_line = "已完成支付账单导出。" + "\n" + "中间未完结的长段描述" * 45
        self.assertGreaterEqual(len(truncated_line), 400)
        sliced_400 = truncated_line[:400]

        payload = {
            "workspace": str(self.workspace),
            "last_sender": "codex",
            "updated_at": "2027-01-02T08:00:00+00:00",
            "recent_history": [
                {
                    "time": "2027-01-02T05:00:00+00:00",
                    "sender": "codex",
                    "action": "push",
                    "summary": "GCX 接手前的极早期记录不应被导入",
                },
                {
                    "time": "2027-01-02T06:00:00+00:00",
                    "sender": "codex",
                    "action": "dispatch(workspace-write,GCX-abcdef-1)",
                    "summary": "GCX 自身任务回执",
                },
                {
                    "time": "2027-01-02T06:30:00+00:00",
                    "sender": "codex",
                    "action": "push",
                    "summary": sliced_400,
                },
                {
                    "time": "2027-01-02T07:00:00+00:00",
                    "sender": "antigravity",
                    "action": "plan",
                    "summary": "下一阶段计划重构缓存",
                },
                {
                    "time": "2027-01-02T07:20:00+00:00",
                    "sender": "codex",
                    "action": "dispatch(read,M1)",
                    "summary": "只读核对配置项",
                },
                {
                    "time": "2027-01-02T07:40:00+00:00",
                    "sender": "codex",
                    "action": "dispatch(workspace-write,M2)",
                    "summary": "已修复权限缓存过期问题",
                },
                {
                    "time": "2027-01-02T08:00:00+00:00",
                    "sender": "codex",
                    "action": "push",
                    "summary": "已完成设置页按钮样式优化",
                },
            ],
            "latest_summary": "已完成设置页按钮样式优化",
        }
        state = {}
        item = progress.preview(payload, state)
        self.assertEqual(
            item["fields"]["开发进度"],
            "已完成支付账单导出。\n已修复权限缓存过期问题\n已完成设置页按钮样式优化",
        )
        self.assertNotIn("极早期记录", item["fields"]["开发进度"])
        self.assertNotIn("中间未完结", item["fields"]["开发进度"])
        self.assertNotIn("重构缓存", item["fields"]["开发进度"])
        self.assertNotIn("只读核对", item["fields"]["开发进度"])

        auto_item = progress.automatic(item)
        self.assertIsNotNone(auto_item)
        self.assertEqual(auto_item["fields"]["开发进度"], item["fields"]["开发进度"])

        # Cancelling keeps all three increments available; completing consumes all three.
        progress.attach(state, auto_item)
        state["phase"] = "cancelled"
        knowledge.release(state)
        self.assertEqual(progress.preview(payload, state)["fields"], item["fields"])

        progress.attach(state, auto_item)
        state["phase"] = "done"
        knowledge.release(state)
        with self.assertRaisesRegex(ValueError, "already"):
            progress.preview(payload, state)

        # Sensitive line inside an earlier unconsumed increment must fail closed.
        unsafe_payload = dict(payload, recent_history=[
            {"sender": "codex", "action": "push", "summary": "api_key=leaked_secret"},
            {"sender": "codex", "action": "push", "summary": "已完成普通修改"},
        ], latest_summary="已完成普通修改")
        with self.assertRaisesRegex(ValueError, "private"):
            progress.preview(unsafe_payload, {})

    def test_on_demand_file_drift_verification_and_dual_track_conflict_prompts(self):
        (self.workspace / ".git").mkdir()
        (self.workspace / "AGENTS.md").write_text("Offline history viewing must remain available.\n", encoding="utf-8")
        auth_dir = self.workspace / "src" / "auth"
        auth_dir.mkdir(parents=True)
        login_file = auth_dir / "login.py"
        readme_file = self.workspace / "README.md"
        login_file.write_text("def verify_token():\n    return True\n", encoding="utf-8")
        readme_file.write_text("# Demo\n", encoding="utf-8")

        def complete_turn(state, body, checkpoint):
            state.update(mode="workspace-write", phase="waiting", payload_source="codex",
                         step=1, tag="p2", payload=body)
            knowledge.stage(state, body)
            accept(state, json.dumps(dict(
                gcx="p2", action="done", text="通过",
                remember=dict(kind="change", verdict="passed", checkpoint=checkpoint))))

        with self.store.update() as state:
            enqueue(state, "实现登录校验", "console")
            complete_turn(state, "开发进度：完成登录校验",
                          "登录令牌校验入口位于 src/auth/login.py，必须校验会话签名")
            for idx in range(6):
                enqueue(state, f"其他模块 {idx}", "console")
                complete_turn(state, f"开发进度：模块 {idx}",
                              f"独立任务调度模块 {idx} 采用离线队列约束 queue_{idx}")

        # 1. Editing an unrelated file (README.md) does NOT flag src/auth/login.py as stale.
        readme_file.write_text("# Demo Updated Externally\n", encoding="utf-8")
        with self.store.update() as state:
            enqueue(state, "检查登录令牌校验 src/auth/login.py", "console")
            note_text = state["history_context"][0]["text"]
            self.assertIn("src/auth/login.py", note_text)
            self.assertNotIn("已变更", note_text)
            self.assertNotIn("当前不存在", note_text)
            # Dual-track conflict guidance is present on both Gemini and Codex prompts.
            gemini_prompt = request(state, "p2" * 8)
            codex_prompt = task_prompt(dict(state, mode="read", request="核对"))
            self.assertIn("判断项目现状以当前工作区代码与实测为准", gemini_prompt)
            self.assertIn("核实属于代码回归还是用户明确的新需求变更", gemini_prompt)
            self.assertIn("现状以当前源码与实测为准", codex_prompt)
            state["phase"] = "done"
            knowledge.release(state)

        # 2. Modifying src/auth/login.py externally without git commit marks it changed, while AGENTS.md stays intact.
        login_file.write_text("def verify_token():\n    return False  # edited externally\n", encoding="utf-8")
        with self.store.update() as state:
            enqueue(state, "继续维护登录令牌校验 src/auth/login.py", "console")
            note_text = state["history_context"][0]["text"]
            self.assertIn("关联文件 src/auth/login.py 已变更", note_text)
            self.assertIn("Offline history viewing must remain available.", state["rule_context"]["text"])
            state["phase"] = "done"
            knowledge.release(state)

        # 3. Deleting/moving src/auth/login.py marks it missing without deleting the checkpoint itself.
        login_file.unlink()
        with self.store.update() as state:
            enqueue(state, "排查登录令牌校验 src/auth/login.py", "console")
            note_text = state["history_context"][0]["text"]
            self.assertIn("关联文件 src/auth/login.py 当前不存在", note_text)
        self.assertTrue(any("src/auth/login.py" in r["checkpoint"]
                            for r in self.store.read()["checkpoints"]))


if __name__ == "__main__":
    unittest.main()
