"""history_sync 的离线测试：网络与官方日志全部替换掉，维基用 dry-run 目录代替。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import history_sync as hs  # noqa: E402
import history_tags  # noqa: E402

SHARD_TITLE = "Data:History/PR/Demo/0.tabx"


def line(number, repo="Demo"):
    return "> * change %d by @someone in https://github.com/GTNewHorizons/%s/pull/%d (1.0.0)" % (number, repo, number)


def row(number, pack_version, shipped_in="", shipped_by=0, first_seen="", origin=0):
    return [number, "change %d" % number, "someone", "1.0.0", pack_version, "", origin, shipped_in, shipped_by,
            first_seen, "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z", 1, 1, 1]


def meta(keys, titles=None):
    return {k: {"opened_at": "2026-01-01T00:00:00Z", "merged_at": "2026-01-02T00:00:00Z", "additions": 1,
                "deletions": 1, "changed_files": 1, "labels": [], "origin": 0} for k in keys}


def http_error(code):
    return hs.urllib.error.HTTPError("https://example.invalid", code, "error", {}, None)


class RetryTest(unittest.TestCase):
    """下载出错时的重试：临时错误重试，404 立即返回。"""

    def setUp(self):
        for target in (mock.patch.object(hs.time, "sleep"), mock.patch.object(hs, "github_token", lambda: ""),
                       mock.patch("builtins.print")):
            target.start()
            self.addCleanup(target.stop)

    def urlopen(self, *results):
        opened = mock.patch.object(hs.urllib.request, "urlopen", side_effect=results).start()
        self.addCleanup(mock.patch.stopall)
        return opened

    def response(self, body):
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = body
        return resp

    def test_temporary_errors_are_retried(self):
        opened = self.urlopen(http_error(503), hs.urllib.error.URLError("reset"), self.response(b"ok"))
        self.assertEqual(hs.http("https://example.invalid"), b"ok")
        self.assertEqual(opened.call_count, 3)

    def test_gives_up_after_last_delay(self):
        tries = len(hs.RETRY_DELAYS) + 1
        opened = self.urlopen(*[http_error(503) for _ in range(tries)])
        with self.assertRaises(hs.urllib.error.HTTPError):
            hs.load_manifest("2.9.3")
        self.assertEqual(opened.call_count, tries)

    def test_missing_manifest_is_not_retried(self):
        opened = self.urlopen(http_error(404))
        self.assertIsNone(hs.load_manifest("2.0.0"))
        self.assertEqual(opened.call_count, 1)


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.wiki = hs.Wiki(self.tmp.name)
        self.logs = {}
        patches = {"changelog_index": lambda: {k: "%s>%s" % k for k in self.logs},
                   "changelog_text": lambda name: self.logs[tuple(name.split(">"))],
                   "load_manifest": lambda version: None,
                   "pack_repo_prs": lambda prev, version, until=None: {},
                   "release_date": lambda version: None,
                   "manifest_names": lambda: [],
                   "fetch_meta": meta}
        for name, fake in patches.items():
            patcher = mock.patch.object(hs, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def put(self, *rows):
        self.wiki.write(SHARD_TITLE, hs.tabx_text(hs.PR_FIELDS, list(rows), "t"), "s")

    def rows(self):
        return {r[0]: r for r in json.loads(self.wiki.read(SHARD_TITLE))["data"]}

    def test_stable_sync_keeps_shipped_marks(self):
        """已随 2.9.x 发布的原 PR，2.10.0 正式版采集后仍带“已发布于”。"""
        self.logs = {("2.9.3", "2.10.0"): "\n".join([line(1), line(2)])}
        self.put(row(1, "2.10.0", "2.9.1", 7), row(2, "2.10.0"))
        hs.sync_stable(self.wiki, "2.10.0")
        rows = self.rows()
        self.assertEqual(rows[1][7:9], ["2.9.1", 7])
        self.assertEqual(rows[2][7:9], ["", 0])

    def test_stable_sync_keeps_backfilled_first_seen(self):
        """日志漏列、又取不到标签时，补写过的首次出现测试版不被空值覆盖。"""
        self.logs = {("2.9.3", "2.10.0"): line(1), ("2.9.3", "2.10.0-beta-1"): line(2)}
        self.put(row(1, "2.10.0", first_seen="2.10.0-beta-1"))
        hs.sync_stable(self.wiki, "2.10.0")
        self.assertEqual(self.rows()[1][9], "2.10.0-beta-1")

    def test_first_seen_takes_earlier_of_log_and_tag(self):
        """日志只在 beta-2 列出、但 beta-1 的模组标签已经包含时记 beta-1。"""
        self.logs = {("2.9.3", "2.10.0"): line(1), ("2.9.3", "2.10.0-beta-1"): line(9),
                     ("2.9.3", "2.10.0-beta-2"): line(1)}
        with mock.patch.object(hs, "tag_first_seen", lambda pres, dates, prs: {("Demo", 1): "2.10.0-beta-1"}):
            hs.sync_stable(self.wiki, "2.10.0")
        self.assertEqual(self.rows()[1][9], "2.10.0-beta-1")


class OriginTest(unittest.TestCase):
    """回移识别。"""

    URL = "https://github.com/GTNewHorizons/Demo/pull/5"

    def origin(self, body, title="change", base="release/2.8.x"):
        return hs.find_origin("Demo", title, body, base)

    def test_backport_wording(self):
        for body in ("Backport of %s to `release/2.9.x`." % self.URL, "Cherrypick of #5", "cherry-picked #5"):
            self.assertEqual(self.origin(body), 5, body)
        self.assertEqual(self.origin("Backport of " + self.URL, base="master"), 0)

    def test_revert_of_backport_is_not_backport(self):
        for body in ("Reverts cherry-pick of " + self.URL, "Revert the backport of #5"):
            self.assertEqual(self.origin(body), 0, body)

    def test_backport_of_revert_keeps_origin(self):
        self.assertEqual(self.origin("Backport of " + self.URL, 'Revert "nerf" (#5)'), 5)


class TagTest(unittest.TestCase):
    """用本地临时仓库检验标签包含判断。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.repo = self.tmp.name
        self.git("init", "--quiet", "-b", "master")

    def git(self, *args, date="2026-03-01T00:00:00Z"):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_NAME="t",
                   GIT_COMMITTER_EMAIL="t@example.invalid", GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        return subprocess.run(["git", "-C", self.repo, *args], check=True, capture_output=True, text=True,
                              env=env).stdout.strip()

    def commit(self, subject, date="2026-03-01T00:00:00Z"):
        self.git("commit", "--quiet", "--allow-empty", "-m", subject, date=date)
        return self.git("rev-parse", "HEAD")

    def test_ancestor_title_and_guards(self):
        self.commit("upstream change (#3)", "2020-01-01T00:00:00Z")  # 上游旧提交，编号碰巧相同
        first = self.commit("feature (#1)")
        self.git("tag", "1.0.0")
        self.commit("cherry picked change (#2)")
        self.commit("too late (#4)")
        self.git("tag", "v1.1.0")

        def pr(number, sha="", merged="2026-03-01T00:00:00Z"):
            return {"number": number, "merge_sha": sha, "opened_at": "2026-02-01T00:00:00Z", "merged_at": merged}

        prs = [pr(1, first), pr(2, "0" * 40), pr(3, "0" * 40), pr(4, "0" * 40, "2026-05-01T00:00:00Z")]
        builds = [("2.0.0-beta-1", "1.0.0", "2026-04-01T00:00:00Z"), ("2.0.0-beta-2", "1.1.0", "2026-04-02T00:00:00Z")]
        self.assertEqual(history_tags.first_in_tags(self.repo, prs, builds),
                         {1: "2.0.0-beta-1", 2: "2.0.0-beta-2"})


if __name__ == "__main__":
    unittest.main()
