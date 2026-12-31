"""Offline quota checks. Never read the developer's accounts or Gemini window."""
import io
import json
import subprocess
import threading
import time
import unittest
from unittest.mock import Mock, patch

from gcx import usage


class CodexUsage(unittest.TestCase):
    def test_pick_only_codex_and_invert_used(self):
        data = dict(rateLimitsByLimitId={
            "codex": dict(limitId="codex",accountId="private",credits="private",
                          primary=dict(usedPercent=83,windowDurationMins=300,resetsAt=1798559548),
                          secondary=dict(usedPercent=100,windowDurationMins=10080,resetsAt=None)),
            "other": dict(primary=dict(usedPercent=1))
        }, rateLimits=dict(primary=dict(usedPercent=0)))
        result = usage.codex_limits(data)
        self.assertEqual(result["windows"],[
            dict(period="primary",remaining=17,minutes=300,resetAt=1798559548),
            dict(period="secondary",remaining=0,minutes=10080,resetAt=None)])
        self.assertNotIn("private",json.dumps(result))

    def test_legacy_and_sparse_fields(self):
        result = usage.codex_limits(dict(rateLimits=dict(
            ordinaryUsageAllowed=False,secondary=dict(usedPercent=0,resetsAt=-1))))
        self.assertTrue(result["limited"])
        self.assertEqual(result["windows"],[dict(period="secondary",remaining=100,minutes=None,resetAt=None)])
        for invalid in [None,True,-5,102,"4",float("nan")]:
            self.assertEqual(usage.codex_limits(dict(rateLimits=dict(primary=dict(usedPercent=invalid)))),
                             dict(status="unavailable"))
        self.assertEqual(usage.codex_limits(dict(rateLimits=dict(limitId="reviews",primary=dict(usedPercent=1)))),
                         dict(status="unavailable"))

    def test_rpc_handshake_never_starts_a_turn(self):
        proc = Mock(stdin=io.BytesIO(),stdout=io.BytesIO(
            b'{"id":1,"result":{}}\n{"method":"account/updated"}\n{"id":2,"result":{"rateLimits":{}}}\n'))
        self.assertEqual(usage._codex_request(proc),{"rateLimits":{}})
        messages = [json.loads(row) for row in proc.stdin.getvalue().splitlines()]
        self.assertEqual([m["method"] for m in messages],
                         ["initialize","initialized","account/rateLimits/read"])
        self.assertTrue(messages[-1]["params"]["excludeResetCreditDetails"])

    @patch("gcx.usage.codex_executable",return_value="test-codex.exe")
    @patch("gcx.usage.subprocess.Popen")
    def test_failure_is_bounded_and_private(self, popen, _):
        proc = popen.return_value.__enter__.return_value
        proc.stdout=io.BytesIO(b'{"id":1,"error":{"message":"private account details"}}\n')
        proc.wait.side_effect=subprocess.TimeoutExpired("app-server",1)
        self.assertEqual(usage.sample(usage.read_codex),dict(status="unavailable"))
        proc.kill.assert_called_once()
        proc.stdin.close.assert_called_once()


class GeminiUsage(unittest.TestCase):
    @patch("gcx.usage.time.time",return_value=2000)
    def test_chinese_split_labels_and_relative_reset(self, _):
        result = usage.gemini_limits(["5 小时限额","已使用","8％","1小时30分钟后重置",
                                      "每周限额","剩余 80%","1月3日 12:15 重置"])
        self.assertEqual(result["windows"],[
            dict(period="primary",remaining=92,minutes=300,resetAt=7400),
            dict(period="secondary",remaining=80,minutes=10080,resetLabel="1月3日 12:15 重置")])

    def test_english_and_no_assumed_direction(self):
        result = usage.gemini_limits(["Current session","100% used","Resets at 3:00 pm",
                                      "Weekly limit", "22.5% left"])
        self.assertEqual([w["remaining"] for w in result["windows"]],[0,22.5])
        for fields in [["5-hour limit","10%"], ["Weekly","200% used"],
                       ["93% remaining"], ["5 hours","10% left","5% used"],
                       ["Weekly","10% used","20% used"],["5-hour and weekly limit","80% used"]]:
            self.assertEqual(usage.gemini_limits(fields),dict(status="unavailable"))

    @patch("gcx.usage.FileLock")
    @patch("gcx.usage.build",return_value="test.exe")
    @patch("gcx.usage.run_json")
    def test_panel_read_does_not_open_or_send(self, run, _, lock):
        lock.return_value.acquire.return_value=True
        run.return_value = dict(status="closed",fields=["每周限额","剩余 90%"])
        self.assertEqual(usage.read_gemini(),dict(status="closed"))
        self.assertEqual(json.loads(run.call_args.args[1]),{"op":"usage"})
        run.return_value = dict(status="panel",fields=["5 hours","19% used"])
        self.assertEqual(usage.read_gemini()["windows"][0]["remaining"],81)

    @patch("gcx.usage.FileLock")
    @patch("gcx.usage.build",return_value="test.exe")
    @patch("gcx.usage.run_json")
    def test_sync_uses_live_origin_without_a_saved_task(self, run, _, lock):
        lock.return_value.acquire.return_value=True
        run.side_effect=[dict(status="deferred"),
                         dict(status="panel",fields=["用量限额","已使用 2%","每周限额","已使用 1%"])]
        self.assertEqual(usage.read_gemini(sync=True),dict(status="deferred"))
        # Give connections a chance to run before the next scheduled poll.
        lock.return_value.close.assert_called_once()
        result=usage.read_gemini(sync=True)
        self.assertEqual([row["remaining"] for row in result["windows"]],[98,99])
        bodies=[json.loads(call.args[1]) for call in run.call_args_list]
        self.assertEqual(bodies,[dict(op="sync_usage")]*2)

    @patch("gcx.usage.FileLock")
    @patch("gcx.usage.build",return_value="test.exe")
    @patch("gcx.usage.run_json")
    def test_busy_does_not_touch_desktop_and_other_reasons_remain_distinct(self, run, _, lock):
        lock.return_value.acquire.return_value=False
        self.assertEqual(usage.read_gemini(sync=True),dict(status="busy"))
        run.assert_not_called()
        lock.return_value.acquire.return_value=True
        for status in ("foreground","draft","generating","temporary","restore"):
            run.return_value=dict(status=status,fields=["private"])
            self.assertEqual(usage.read_gemini(sync=True),dict(status=status))
        self.assertEqual(usage.gemini_limits(["用量限额"]),dict(status="unavailable"))

    @patch("gcx.usage.FileLock")
    @patch("gcx.usage.build",return_value="test.exe")
    @patch("gcx.usage.run_json")
    def test_quota_menu_reuse_and_safe_failure_details(self,run,_,lock):
        lock.return_value.acquire.return_value=True
        fields=["用量限额","已使用 22%","每周限额","已使用 5%"]
        for reused in (True,False):
            run.return_value=dict(status="panel",reused=reused,restored=True,fields=fields)
            result=usage.read_gemini(sync=True)
            self.assertEqual([w["remaining"] for w in result["windows"]],[78,95])
        for reason in ("settings-menu","return-link","unknown detail"):
            run.return_value=dict(status="closed",reason=reason,fields=fields)
            result=usage.read_gemini(sync=True)
            self.assertEqual(result,dict(status="closed",reason=reason) if reason!="unknown detail" else dict(status="closed"))
        run.return_value=dict(status="restore",fields=fields)
        self.assertEqual(usage.read_gemini(sync=True),dict(status="restore"))
        self.assertTrue(all(json.loads(c.args[1])=={"op":"sync_usage"} for c in run.call_args_list))


class Polling(unittest.TestCase):
    def test_failed_refresh_keeps_cached_quota_but_replaces_previous_reason(self):
        read=Mock(side_effect=[dict(status="ok",windows=[{"remaining":64}]),
                               dict(status="closed",reason="return-link"),dict(status="draft")])
        monitor=usage.UsageMonitor(dict(gemini=read))
        for expected in ("ok","closed","draft"):
            monitor.refresh(manual=True)
            result=self.wait(monitor,"gemini")
            self.assertEqual(result["status"],expected)
            self.assertEqual(result["windows"],[{"remaining":64}])
            self.assertEqual(result.get("reason"),"return-link" if expected=="closed" else None)
            monitor._started["gemini"]-=4

    def wait(self, monitor, name):
        deadline = time.monotonic()+2
        while monitor.snapshot()[name].get("loading"):
            self.assertLess(time.monotonic(),deadline)
            time.sleep(.005)
        return monitor.snapshot()[name]

    def test_no_overlap_nonblocking_and_failure_keeps_old_timestamp(self):
        gate = threading.Event()
        def slow():
            gate.wait(2)
            return dict(status="ok",windows=[dict(remaining=40)])
        gemini = Mock(side_effect=slow)
        codex = Mock(return_value=dict(status="missing"))
        monitor = usage.UsageMonitor(dict(gemini=gemini,codex=codex))
        monitor.refresh()
        self.assertFalse(monitor.snapshot())
        monitor.automatic=True
        try:
            monitor.refresh()
            self.assertEqual(self.wait(monitor,"codex")["status"],"missing")
            self.assertTrue(monitor.snapshot()["gemini"]["loading"])
            monitor.refresh(manual=True)
        finally:
            gate.set()
        previous = self.wait(monitor,"gemini")
        gemini.assert_called_once()
        codex.assert_called_once()
        gemini.side_effect = RuntimeError("private server error")
        monitor._started["gemini"]-=16
        monitor.refresh()
        current = self.wait(monitor,"gemini")
        self.assertEqual(current,dict(previous,status="unavailable",loading=False))
        self.assertEqual(previous["status"],"ok")
        self.assertIn("updatedAt",current)
        codex.assert_called_once()

    def test_off_allows_manual_and_throttles_repeated_clicks(self):
        read = Mock(return_value=dict(status="closed"))
        monitor = usage.UsageMonitor(dict(gemini=read))
        monitor.refresh(manual=True)
        self.wait(monitor,"gemini")
        monitor.refresh(manual=True)
        read.assert_called_once()
        monitor._started["gemini"]-=4
        monitor.refresh()
        read.assert_called_once()
        monitor.refresh(manual=True)
        self.wait(monitor,"gemini")
        self.assertEqual(read.call_count,2)

    @patch("gcx.usage.read_gemini", return_value=dict(status="ok",windows=[]))
    def test_automatic_sync_runs_before_project_binding(self, read):
        monitor=usage.UsageMonitor()
        monitor.readers.pop("codex")
        monitor.automatic=True
        monitor.refresh()
        self.assertEqual(self.wait(monitor,"gemini")["status"],"ok")
        read.assert_called_once_with(sync=True)

    def test_short_retry_only_for_transient_contention(self):
        read=Mock(side_effect=[dict(status="busy"),dict(status="deferred"),
                               dict(status="ok",windows=[dict(remaining=98)])])
        monitor=usage.UsageMonitor(dict(gemini=read))
        monitor.automatic=True
        for expected in ("busy","deferred","ok"):
            monitor.refresh()
            self.assertEqual(self.wait(monitor,"gemini")["status"],expected)
            monitor._started["gemini"]-=4
        monitor.refresh()
        self.assertEqual(read.call_count,3)
