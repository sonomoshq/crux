# Copyright © 2026 Sonomos, Inc.
# SPDX-License-Identifier: Apache-2.0

"""crux bump (D43): a PR's or super PR's thread shows at the end of the channel.

GitHub and Slack are both faked: no network, no real token.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import crux.cli as cli
import crux.slack as slack
from crux.models import Bundle, BundleMember, Config, CruxError, RepoInfo

PR = "https://github.com/o/r/pull/1"
SUPER = "https://github.com/o/home/issues/41"


class BumpTest(unittest.TestCase):
    def setUp(self) -> None:
        env = mock.patch.dict(os.environ, {"SLACK_BOT_TOKEN": "xoxb-test",
                                           "HOME": tempfile.mkdtemp()})
        env.start()
        self.addCleanup(env.stop)
        self.posts: list[dict] = []
        self.pages: list[list[dict]] = [[]]
        self.bundles: list[Bundle] = []
        self.state = "open"
        self.slack_up = True
        self.info = RepoInfo(root="/r", branch="f", head_sha="h" * 40,
                             base_sha="b" * 40, owner="o", repo="r")
        cfg = Config(slack_channel="C0AAAAAAA", super_home="o/home")
        for target, fake in (("crux.slack._call", self._slack),
                             ("crux.post._run_gh", self._gh),
                             ("crux.post.find_pr", lambda info: 1),
                             ("crux.gitio.repo_info", lambda: self.info),
                             ("crux.config.load", lambda *_: cfg),
                             ("crux.bundle.load_all", lambda: self.bundles)):
            patch = mock.patch(target, side_effect=fake)
            patch.start()
            self.addCleanup(patch.stop)

    def _slack(self, method, token, *, params=None, payload=None):
        if method == "conversations.history":
            page = int(params.get("cursor") or 0)
            more = str(page + 1) if page + 1 < len(self.pages) else ""
            return {"ok": True, "messages": self.pages[page],
                    "response_metadata": {"next_cursor": more}}
        self.assertEqual(method, "chat.postMessage")
        self.posts.append(payload)
        return {"ok": True, "ts": "9.9"} if self.slack_up else None

    def _gh(self, args, **_):
        if "/issues/41" in args[1]:
            return json.dumps({"title": "🦸 Super PR #41: Pause [super-pr-41]",
                               "state": self.state})
        if "/pulls/1" in args[1]:
            return json.dumps({"title": "Fix <b>", "state": self.state})
        raise CruxError(f"no such thing: {args[1]}")

    def bump(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["bump", *args])
        return code, out.getvalue()

    def test_a_pr_from_further_back_than_one_page(self) -> None:
        self.pages = [[{"ts": "5.0", "text": f"<{PR}8|r PR #18>"}],
                      [{"ts": "2.0", "text": f"<{PR}|r PR #1>"}]]
        for ref in ([], ["1"], ["r#1"], ["o/r#1"], [PR]):
            self.posts.clear()
            self.assertEqual(self.bump(*ref)[0], 0, ref)
            self.assertEqual(self.posts, [{
                "channel": "C0AAAAAAA", "thread_ts": "2.0",
                "reply_broadcast": True, "unfurl_links": False,
                "text": f"⬆️ <{PR}|*r PR #1*> was bumped — Fix &lt;b&gt;"}])

    def test_a_pr_this_machine_announced_needs_no_search(self) -> None:
        slack.announce_pr(Config(slack_channel="C0BBBBBBB"), self.info, 1, "t", PR)
        self.posts.clear()
        self.assertEqual(self.bump()[0], 0)
        self.assertEqual((self.posts[0]["channel"], self.posts[0]["thread_ts"]),
                         ("C0BBBBBBB", "9.9"))

    def test_a_super_pr_by_number_or_link(self) -> None:
        self.pages = [[{"ts": "3.0", "text": f"<{SUPER}|Super PR #41>"}]]
        for ref in (["--super", "41"], [SUPER]):
            self.posts.clear()
            self.assertEqual(self.bump(*ref)[0], 0, ref)
            self.assertEqual(self.posts[0]["thread_ts"], "3.0")
            self.assertEqual(self.posts[0]["text"],
                             f"⬆️ <{SUPER}|*Super PR #41*> was bumped — Pause")

    def test_a_member_bumps_its_super_pr(self) -> None:
        self.bundles = [Bundle(number=4, home="o/home", issue=41, slack_ts="7.0",
                               slack_channel="C0AAAAAAA", members=[
                                   BundleMember(owner="o", repo="r", branch="f", pr=1)])]
        self.assertEqual(self.bump()[0], 0)
        self.assertEqual(self.posts[0]["thread_ts"], "7.0")
        self.assertIn("Super PR #41", self.posts[0]["text"])

    def test_says_why_it_did_nothing(self) -> None:
        self.assertIn("found no Slack message", self.bump()[1])
        self.assertIn("not a pull request", self.bump("what?")[1])
        self.assertIn("which super PR", self.bump("--super")[1])
        self.pages = [[{"ts": "2.0", "text": PR}]]
        self.state = "closed"
        self.assertIn("not open", self.bump()[1])
        self.assertEqual(self.posts, [])
        self.state, self.slack_up = "open", False
        self.assertEqual(self.bump(), (1, "❌ Slack did not accept the message\n"))


if __name__ == "__main__":
    unittest.main()
