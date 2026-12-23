# Copyright © 2026 Sonomos, Inc.
# SPDX-License-Identifier: Apache-2.0

"""crux.landed (D42): an ordinary PR says in Slack that it landed, once.

GitHub and Slack are both faked: no network, no real token.
"""
from __future__ import annotations

import datetime
import json
import os
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import crux.landed as landed
import crux.slack as slack
from crux.models import Config, CruxError, RepoInfo

URL = "https://github.com/o/r/pull/7"


def ago(days: float) -> str:
    when = (datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(days=days))
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def merged_pr(**over) -> dict:
    return {"state": "closed", "merged": True, "merged_at": ago(0.1),
            "title": "Add <b> & c", "merged_by": {"login": "sam"}, **over}


class LandedTest(unittest.TestCase):
    def setUp(self) -> None:
        env = mock.patch.dict(os.environ, {"SLACK_BOT_TOKEN": "xoxb-test",
                                           "HOME": tempfile.mkdtemp()})
        env.start()
        self.addCleanup(env.stop)
        self.cfg = Config(slack_channel="C0123456")
        self.pr: dict | None = {"state": "open"}
        self.posts: list[dict] = []
        self.thread: list[dict] = []
        self.slack_up = True
        self.bundles: list = []
        for target, fake in (("crux.slack._call", self._slack),
                             ("crux.post._run_gh", self._gh),
                             ("crux.bundle.load_all", lambda: self.bundles)):
            patch = mock.patch(target, side_effect=fake)
            patch.start()
            self.addCleanup(patch.stop)

    def _slack(self, method, token, *, params=None, payload=None):
        if method == "conversations.history":
            return {"ok": True, "messages": []}
        if method == "conversations.replies":
            return {"ok": True, "messages": list(self.thread)}
        self.assertEqual(method, "chat.postMessage")
        if not self.slack_up:
            return None
        self.posts.append(payload)
        self.thread.append({"text": payload["text"]})
        return {"ok": True, "ts": "1.0"}

    def _gh(self, args, **_):
        if args[1] == "users/sam":
            return json.dumps({"name": "Sam Rivers"})
        if self.pr is None:
            raise CruxError("offline")
        return json.dumps(self.pr)

    def announce(self) -> None:
        info = RepoInfo(root="/r", branch="f", head_sha="h" * 40,
                        base_sha="b" * 40, owner="o", repo="r")
        slack.announce_pr(self.cfg, info, 7, "t", URL, summary="Adds a buffer.")
        self.posts.clear()

    def test_reports_the_merge_once_in_the_announcement_thread(self) -> None:
        self.announce()
        self.assertEqual(landed.sweep(self.cfg), [])  # still open
        self.pr = merged_pr()
        self.assertEqual(landed.sweep(self.cfg), ["o/r#7"])
        self.assertEqual(landed.sweep(self.cfg), [])
        self.assertEqual(self.posts, [{
            "channel": "C0123456", "thread_ts": "1.0", "unfurl_links": False,
            "text": (f"✅ <{URL}|#7 Add &lt;b&gt; &amp; c> landed in "
                     "<https://github.com/o/r|o/r>, merged by Sam R."
                     "\n_Adds a buffer._")}])
        self.assertEqual(landed.pending(), [])

    def test_a_button_and_a_sweep_together_post_once(self) -> None:
        self.announce()
        self.pr = merged_pr()
        threads = [threading.Thread(target=landed.report,
                                    args=(self.cfg, "o/r", 7)) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.posts), 1)

    def test_a_teammates_crux_already_said_it(self) -> None:
        self.announce()
        self.thread.append({"text": f"✅ <{URL}|#7 x> landed in o/r."})
        self.pr = merged_pr()
        self.assertEqual(landed.sweep(self.cfg), [])
        self.assertEqual((self.posts, landed.pending()), ([], []))

    def test_unknown_state_or_slack_down_stays_pending(self) -> None:
        self.announce()
        self.pr = None
        self.assertEqual(landed.sweep(self.cfg), [])
        self.pr, self.slack_up = merged_pr(), False
        self.assertEqual(landed.sweep(self.cfg), [])
        self.assertEqual(landed.pending(), [("o/r", 7)])
        self.slack_up = True
        self.assertEqual(landed.sweep(self.cfg), ["o/r#7"])

    def test_closed_unmerged_or_long_merged_settles_silently(self) -> None:
        for pr in (merged_pr(merged=False), merged_pr(merged_at=ago(30))):
            os.environ["HOME"] = tempfile.mkdtemp()
            self.announce()
            self.pr = pr
            self.assertEqual(landed.sweep(self.cfg), [])
            self.assertEqual((self.posts, landed.pending()), ([], []))

    def test_a_super_pr_member_is_left_to_the_super_pr(self) -> None:
        self.announce()
        self.pr = merged_pr()
        member = SimpleNamespace(owner="O", repo="R", pr=7, state="open")
        self.bundles = [SimpleNamespace(members=[member], closed=False)]
        self.assertEqual(landed.sweep(self.cfg), [])
        self.assertEqual(landed.pending(), [("o/r", 7)])
        member.state, self.bundles[0].closed = "merged", True
        self.assertEqual(landed.sweep(self.cfg), [])
        self.assertEqual((self.posts, landed.pending()), ([], []))

    def test_markers_from_before_the_feature_are_ignored(self) -> None:
        self.announce()
        marker = landed._dir() / "o-r-7.json"
        marker.write_text('{"channel": "C1", "ts": "1.0", "head": "x"}')
        self.assertEqual(landed.pending(), [])
        self.assertFalse(landed.due())

    def test_hooks_start_at_most_one_sweep_every_two_minutes(self) -> None:
        self.assertFalse(landed.due())  # nothing pending
        self.announce()
        self.assertEqual([landed.due(), landed.due()], [True, False])
        old = time.time() - 600
        os.utime(landed._dir() / "last-sweep", (old, old))
        self.assertTrue(landed.due())

    def test_merging_through_crux_reports_and_never_raises(self) -> None:
        import crux.superact as superact
        with mock.patch("crux.superact.pr_author", return_value="pat"), \
             mock.patch("crux.superact._approve", return_value=""), \
             mock.patch("crux.superact.admin_on", return_value=True), \
             mock.patch("crux.superact.superpost.comment"), \
             mock.patch("crux.superact.retire_tickets"), \
             mock.patch("crux.supermerge._merge_one", return_value=(True, "")), \
             mock.patch("crux.config.load", return_value=self.cfg), \
             mock.patch("crux.landed.report",
                        side_effect=RuntimeError("boom")) as report, \
             self.assertLogs("crux", level="WARNING"):
            self.assertTrue(superact.merge_pr("o/r", 7, login="sam")[0])
            self.assertTrue(superact.admin_merge_pr("o/r", 7, login="sam")[0])
        self.assertEqual(report.call_args_list,
                         [mock.call(self.cfg, "o/r", 7)] * 2)


if __name__ == "__main__":
    unittest.main()
