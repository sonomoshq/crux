# Copyright © 2026 Sonomos, Inc.
# SPDX-License-Identifier: Apache-2.0

"""The one-sentence summary written from the commits (crux.blurb)."""

import subprocess
import tempfile
import unittest
from unittest import mock

import crux.blurb as blurb
from crux.models import Config, LlmError, RepoInfo


class TestFromCommits(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self._git("init", "-q")
        self.base = self._commit("start")
        self.head = self._commit("Add a write buffer")

    def _git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
             "-c", "core.hooksPath=/dev/null", *args],
            cwd=self.root, check=True, capture_output=True, text=True).stdout.strip()

    def _commit(self, message: str) -> str:
        self._git("commit", "-q", "--allow-empty", "-m", message)
        return self._git("rev-parse", "HEAD")

    def _run(self, answer, base="") -> tuple[str, mock.MagicMock]:
        info = RepoInfo(root=self.root, branch="b", head_sha=self.head,
                        base_sha=base or self.base, owner="o", repo="r")
        with mock.patch("crux.blurb.claude_json", side_effect=[answer]) as call:
            return blurb.from_commits([info], Config()), call

    def test_the_sentence_comes_from_this_branch_s_commits(self) -> None:
        text, call = self._run({"summary": "Writes are\n buffered."})
        self.assertEqual(text, "Writes are buffered.")
        prompt = call.call_args.args[0]
        self.assertIn("Add a write buffer", prompt)
        self.assertNotIn("start", prompt.split("<<<CHANGE")[1])

    def test_claude_out_of_reach_is_empty_not_an_error(self) -> None:
        self.assertEqual(self._run(LlmError("no claude"))[0], "")
        self.assertEqual(self._run({"summary": None})[0], "")

    def test_nothing_to_describe_asks_nothing(self) -> None:
        text, call = self._run({"summary": "x"}, base=self.head)
        self.assertEqual(text, "")
        call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
