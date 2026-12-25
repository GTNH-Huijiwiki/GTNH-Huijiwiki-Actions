"""更新历史采集：把整合包某个版本的 PR、模组清单和模组变动写进维基的 Data:History。

数据来源
  GTNewHorizons/DreamAssemblerXXL 的 releases/manifests/<版本>.json（模组清单）
  GTNewHorizons/DreamAssemblerXXL 的 releases/changelogs/changelog from X to Y.md（每个模组的 PR 与构建号）
  GTNewHorizons/GT-New-Horizons-Modpack 在相邻两个版本发布时间之间合并的 PR（官方日志不含整合包本体）
  GitHub GraphQL：补取标签、开启与合并时间、增删行数、改动文件数、合并提交
  各模组仓库的 git 标签（只含提交历史的裸克隆，见 history_tags.py）：按测试版清单判断 PR 首次出现的测试版

写入的表（脚本独占，人工不要改）
  Data:History/Manifest/<版本>.tabx
  Data:History/ModEvents/<系列>.tabx      系列取版本号前两段，如 2.9
  Data:History/PR/<仓库>/<编号÷500>.tabx
  Data:History/Repos.tabx                 只追加新出现的仓库，已有行不动
Notes/ 下的人工注释从不读写。

用法
  python scripts/history_sync.py                      处理最新的正式版，并同步每日构建（记在下一个版本号名下）
  python scripts/history_sync.py --versions 2.9.2 2.9.3   只处理指定的正式版（本地回填用）
  python scripts/history_sync.py --dry-run --out DIR  不连维基，把要写的页面存到 DIR
  python scripts/history_sync.py --fill-details       给线上已有的 PR 行补开启与合并时间、改动规模（本地一次性回填）
  python scripts/history_sync.py --migrate-layout     把旧布局（含 merged 列）的 PR 分片改写成新布局（一次性）

环境变量：GITHUB_TOKEN（Actions 自带；本地没有时用 gh auth token）、AUTHKEY、BOT_USERNAME、BOT_PASSWORD。
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from http.client import HTTPException

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import history_tags  # noqa: E402

SHARD = 500
OWNER = "GTNewHorizons"
SOURCE_REPO = "DreamAssemblerXXL"
PACK_REPO = "GT-New-Horizons-Modpack"
RAW = "https://raw.githubusercontent.com/%s/%s/master/releases/" % (OWNER, SOURCE_REPO)
CONTENTS = "https://api.github.com/repos/%s/%s/contents/releases/" % (OWNER, SOURCE_REPO)
CHANGELOG_NAME = re.compile(r"^changelog from (\S+) to (\S+)\.md$")
CHANGELOG_LINE = re.compile(
    r"^>\s*\*\s*(?P<title>.*?) by @(?P<author>[\w\-\[\]]+) in "
    r"https://github\.com/GTNewHorizons/(?P<repo>[^/]+)/pull/(?P<num>\d+)(?: \((?P<build>[^)]*)\))?\s*$")
STABLE = re.compile(r"^\d+(\.\d+)+$")
PRE = re.compile(r"^(?P<base>\d+(?:\.\d+)+)-(?P<kind>beta|rc|pre)-?(?P<n>\d+)$", re.I)
PRE_RANK = {"beta": 0, "pre": 0, "rc": 1}

PR_FIELDS = [("number", "number", "PR 编号"), ("title", "string", "标题"), ("author", "string", "作者"),
             ("build", "string", "构建号"), ("pack_version", "string", "整合包版本"),
             ("labels", "string", "GitHub 标签"),
             ("origin", "number", "回移自（原 PR 编号，无则为 0）"),
             ("shipped_in", "string", "已随哪个正式版发布（仅每日构建中的原 PR）"),
             ("shipped_by", "number", "发布时使用的回移 PR 编号，无则为 0"),
             ("first_seen", "string", "首次出现的测试版（直接进入正式版则为空）"),
             ("opened_at", "string", "开启时间（UTC，ISO 8601）"), ("merged_at", "string", "合并时间（UTC，ISO 8601）"),
             ("additions", "number", "新增行数"), ("deletions", "number", "删除行数"),
             ("changed_files", "number", "改动文件数")]
PR_COLUMNS = len(PR_FIELDS)
# 旧布局在 labels 后多一列 merged（只含日期的合并日，与 merged_at 重复），共 16 列；旧的短行只有前 7 列起。
# LEGACY_DEFAULTS 是旧布局第 8 列起的默认值，也恰好是新布局第 7 列（origin）起的默认值。
LEGACY_DEFAULTS = [0, "", 0, "", "", "", 0, 0, 0]
DETAIL_FIELDS = ("opened_at", "merged_at", "additions", "deletions", "changed_files")
DETAIL_DEFAULTS = ("", "", 0, 0, 0)
COL_OPENED, COL_MERGED = 10, 11  # 新布局里 opened_at、merged_at 的列号


def pr_row(row):
    """把线上读到的 PR 行统一成新布局（15 列）。旧布局的行去掉 merged 列；merged_at 为空时用 merged 的日期顶上。"""
    row = list(row)
    if len(row) == PR_COLUMNS:
        return row
    row += LEGACY_DEFAULTS[max(0, len(row) - 7):]
    merged_day = row.pop(6)
    row = row[:PR_COLUMNS]
    if not row[COL_MERGED] and merged_day:
        row[COL_MERGED] = merged_day
    return row


def read_pr_rows(wiki, title):
    return [pr_row(r) for r in wiki.read_rows(title)]
MANIFEST_FIELDS = [("mod", "string", "模组"), ("build", "string", "构建号"),
                   ("side", "string", "端"), ("source", "string", "来源")]
EVENT_FIELDS = [("pack_version", "string", "整合包版本"), ("mod", "string", "模组"),
                ("event", "string", "事件"), ("from_build", "string", "旧构建号"),
                ("to_build", "string", "新构建号")]
REPO_FIELDS = [("repo", "string", "仓库或清单名"), ("kind", "string", "类型"), ("zh_name", "string", "中文名"),
               ("role", "string", "角色"), ("tags", "string", "主题标签"), ("status", "string", "状态"),
               ("page", "string", "对应页面")]


# ── GitHub ──────────────────────────────────────────────────

_token = None


def github_token():
    global _token
    if _token is None:
        _token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
        if not _token:
            out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True)
            _token = out.stdout.strip()
    return _token


# 下载源偶尔返回临时错误（如 raw.githubusercontent.com 的 503 Backend.max_conn reached），按这些间隔重试
RETRY_DELAYS = (5, 15, 30, 60)


def http(url, data=None, accept="application/vnd.github+json"):
    """发一次只读请求（含 GraphQL 查询）；限流、服务端错误和网络错误时重试，其他错误直接抛出。"""
    headers = {"User-Agent": "GTNH-Huijiwiki-history-sync", "Accept": accept}
    if github_token() and "api.github.com" in url:
        headers["Authorization"] = "Bearer " + github_token()
    req = urllib.request.Request(url, data=data, headers=headers)
    for delay in RETRY_DELAYS + (None,):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if delay is None or (exc.code != 429 and exc.code < 500):
                raise
            reason = exc
        except (OSError, HTTPException) as exc:
            if delay is None:
                raise
            reason = exc
        print("请求失败（%s），%d 秒后重试：%s" % (reason, delay, url))
        time.sleep(delay)


def api_json(url):
    return json.loads(http(url))


def graphql(query):
    body = json.dumps({"query": query}).encode()
    return json.loads(http("https://api.github.com/graphql", data=body))["data"]


def version_key(version):
    """版本排序键：同一基础版本下，beta 在 RC 前，测试版都在正式版前。"""
    m = PRE.match(version)
    nums = tuple(int(x) for x in (m["base"] if m else version).split("."))
    if m:
        return (nums, 0, PRE_RANK[m["kind"].lower()], int(m["n"]))
    return (nums, 1, 0, 0)


# ── 官方清单与日志 ──────────────────────────────────────────


def stable_versions():
    """有清单的正式版（2.8.4 起）。更早的版本只有更新日志，用 all_stable_versions。"""
    return sorted((n for n in manifest_names() if STABLE.match(n)), key=version_key)


_manifests = None


def manifest_names():
    """官方仓库当前有清单的版本名（含测试版与 daily 等）。"""
    global _manifests
    if _manifests is None:
        _manifests = [item["name"][:-5] for item in api_json(CONTENTS + "manifests") if item["name"].endswith(".json")]
    return _manifests


_index = None


def changelog_index():
    """{(起点版本, 终点版本): 日志文件名}，包含正式版、测试版（beta、RC）和 daily。"""
    global _index
    if _index is None:
        _index = {}
        for item in api_json(CONTENTS + "changelogs"):
            m = CHANGELOG_NAME.match(item["name"])
            if m:
                _index[(m.group(1), m.group(2))] = item["name"]
    return _index


def all_stable_versions():
    found = set()
    for src, tgt in changelog_index():
        for v in (src, tgt):
            if STABLE.match(v):
                found.add(v)
    return sorted(found, key=version_key)


def previous_version(version):
    """上一个正式版及两版之间的累计日志。同一个终点有多个起点时（如 2.7.1 既有从 2.6.1、也有从 2.7.0 起的），取最近的正式版。"""
    candidates = [src for (src, tgt) in changelog_index() if tgt == version and STABLE.match(src)]
    if not candidates:
        return None, None
    src = max(candidates, key=version_key)
    return src, changelog_index()[(src, version)]


def prereleases(prev, version):
    """某个正式版之前发布的测试版（beta、RC），按发布顺序；只认从上一个正式版起的累计日志。"""
    found = [tgt for (src, tgt) in changelog_index()
             if src == prev and PRE.match(tgt) and PRE.match(tgt)["base"] == version]
    return sorted(found, key=version_key)


def load_manifest(version):
    """模组清单；官方只保留了 2.8.4 起的清单，取不到时返回 None。"""
    try:
        data = json.loads(http(RAW + "manifests/" + urllib.parse.quote(version + ".json"), accept="*/*"))
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        return None
    mods = {}
    for source, key in (("github", "github_mods"), ("external", "external_mods")):
        for name, info in data.get(key, {}).items():
            mods[name] = {"build": info.get("version", ""), "side": info.get("side", ""), "source": source}
    return mods


_texts = {}


def changelog_text(name):
    if name not in _texts:
        _texts[name] = http(RAW + "changelogs/" + urllib.parse.quote(name), accept="*/*").decode("utf-8", errors="replace")
    return _texts[name]


def parse_prs(text, version):
    rows = {}
    for line in text.splitlines():
        m = CHANGELOG_LINE.match(line)
        if m:
            rows[(m["repo"], int(m["num"]))] = {
                "title": m["title"], "author": m["author"], "build": m["build"] or "", "pack_version": version}
    return rows


def read_changelog(name, version):
    return parse_prs(changelog_text(name), version)


# 日志里模组变动的标题行有两种写法：旧的“# Updated 名称 (旧 --> 新)”，新的“# Updated - 名称 - 旧 --> 新”。
UPDATED_OLD = re.compile(r"^# Updated (?P<name>\S+) \((?P<old>\S+?)(?:@Side\.\w+)? -->\s+(?P<new>\S+?)(?:@Side\.\w+)?\)\s*$")
UPDATED_NEW = re.compile(r"^# Updated - (?P<name>.+?) - (?P<old>\S+) --> (?P<new>\S+)\s*$")
NEW_MOD = re.compile(r"^# New Mod - (?P<name>.+?)(?:(?::| \()(?P<ver>[^ )@]+))?(?:@\S+)?\)?\s*$")
LIST_ITEM = re.compile(r"^>\s*\*\s*(?P<name>.+?)\s*$")


def parse_events(text, version):
    """从更新日志的标题行得出模组新增、升级、移除；没有清单的早期版本用它。"""
    events, added = [], set()
    section = ""
    for line in text.splitlines():
        if line.startswith("# "):
            section = "removed" if line.startswith("# Mods Removed") else "new" if line.startswith("# New Mods") else ""
            m = UPDATED_OLD.match(line) or UPDATED_NEW.match(line)
            if m:
                events.append([version, m["name"], "update", m["old"], m["new"]])
                continue
            m = NEW_MOD.match(line)
            if m:
                events.append([version, m["name"], "add", "", m["ver"] or ""])
                added.add(m["name"])
        elif section:
            m = LIST_ITEM.match(line)
            if m and section == "removed":
                events.append([version, m["name"], "remove", "", ""])
            elif m and section == "new" and m["name"] not in added:
                events.append([version, m["name"], "add", "", ""])
                added.add(m["name"])
    return sorted(events, key=lambda r: r[1].lower())


def diff_events(version, new, old):
    events = []
    for name in sorted(set(new) | set(old), key=str.lower):
        if name not in old:
            events.append([version, name, "add", "", new[name]["build"]])
        elif name not in new:
            events.append([version, name, "remove", old[name]["build"], ""])
        elif new[name]["build"] != old[name]["build"]:
            events.append([version, name, "update", old[name]["build"], new[name]["build"]])
    return events


def module_events(prev, version, changelog):
    """prev 到 version 的模组变动，及 version 的清单（没有则为 None）。有两边清单就比较清单，否则读日志标题行。"""
    new, old = load_manifest(version), load_manifest(prev)
    if new is not None and old is not None:
        return diff_events(version, new, old), new
    name = changelog or changelog_index().get((prev, version))
    return (parse_events(changelog_text(name), version) if name else []), new


# ── 整合包本体仓库的 PR ─────────────────────────────────────


def release_date(version):
    try:
        info = api_json("https://api.github.com/repos/%s/%s/releases/tags/%s" % (OWNER, PACK_REPO, version))
        return info["published_at"]
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        return None


def pack_repo_prs(prev, version, until=None):
    """上个版本发布之后到本版本发布为止合并的整合包本体 PR；until 给定时取到该时刻（未发布版本用）。"""
    start, end = release_date(prev), until or release_date(version)
    if not start or not end:
        print("取不到 %s 或 %s 的发布时间，跳过整合包本体 PR" % (prev, version))
        return {}
    rows = {}
    page = 1
    while page <= 10:
        q = "repo:%s/%s is:pr is:merged merged:%s..%s" % (OWNER, PACK_REPO, start, end)
        url = "https://api.github.com/search/issues?per_page=100&page=%d&q=%s" % (page, urllib.parse.quote(q))
        items = api_json(url)["items"]
        for item in items:
            rows[(PACK_REPO, item["number"])] = {
                "title": item["title"], "author": item["user"]["login"], "build": version,
                "pack_version": version,
                "labels": [x["name"] for x in item["labels"]],
                "merged_at": item["closed_at"] or ""}
        if len(items) < 100:
            break
        page += 1
    return rows


BACKPORT_TITLE = re.compile(r"\(#(\d+)\)\s*$")
BACKPORT_BODY = re.compile(
    r"(?i)(?P<revert>\brevert(?:s|ed|ing)?\s+(?:the\s+)?)?"
    r"(?:cherry-?pick(?:ed)?|backport(?:ed)?)\s+(?:of\s+)?"
    r"(?:https://github\.com/%s/(?P<repo>[\w.\-]+)/pull/|#)(?P<number>\d+)" % OWNER)


def find_origin(repo, title, body, base):
    """回移 PR 的原 PR 编号（同仓库）；不是回移或认不出时返回 0。

    目标分支必须是发布分支（release/…），这样直接合入 master 的 PR 不会被标题里的括号误认。
    优先看标题末尾的“(#编号)”，其次看正文里的 Cherrypick of、Backport of。
    正文写的是 Reverts cherry-pick of 时，这个 PR 撤销了一次回移，本身不是回移。
    """
    if not base.startswith("release"):
        return 0
    m = BACKPORT_TITLE.search(title)
    if m:
        return int(m.group(1))
    for m in BACKPORT_BODY.finditer(body or ""):
        if not m.group("revert"):
            return int(m.group("number")) if m.group("repo") in (None, repo) else 0
    return 0


def fetch_meta(keys, titles=None):
    """按仓库分批取标签、开启与合并时间、改动规模，并识别回移（titles 给出各 PR 的标题）。"""
    by_repo = defaultdict(list)
    for repo, number in keys:
        by_repo[repo].append(number)
    meta = {}
    for repo, numbers in by_repo.items():
        for i in range(0, len(numbers), 40):
            chunk = numbers[i:i + 40]
            body = " ".join("p%d: pullRequest(number:%d){createdAt mergedAt additions deletions changedFiles baseRefName body mergeCommit{oid} labels(first:20){nodes{name}}}" % (n, n) for n in chunk)
            try:
                data = graphql('{ repository(owner:"%s", name:"%s") { %s } }' % (OWNER, repo, body))["repository"]
            except Exception as exc:
                print("取标签失败", repo, str(exc)[:100], file=sys.stderr)
                continue
            if not data:
                # 仓库已改名、删除或当前令牌无权访问时，接口返回空，跳过这一批并留下记录。
                print("取不到仓库 %s，跳过其中 %d 个 PR 的标签" % (repo, len(chunk)), file=sys.stderr)
                continue
            for n in chunk:
                pr = data.get("p%d" % n)
                if pr:
                    title = (titles or {}).get((repo, n), "")
                    meta[(repo, n)] = {
                        "opened_at": pr["createdAt"] or "", "merged_at": pr["mergedAt"] or "",
                        "additions": pr["additions"] or 0, "deletions": pr["deletions"] or 0,
                        "changed_files": pr["changedFiles"] or 0,
                        "merge_sha": (pr["mergeCommit"] or {}).get("oid", ""),
                        "labels": [x["name"] for x in pr["labels"]["nodes"]],
                        "origin": find_origin(repo, title, pr["body"], pr["baseRefName"])}
    return meta


# ── tabx 读写 ───────────────────────────────────────────────


def cell(value):
    """tabx 字符串单元格：单行、无首尾空格、不超过 400 字符。"""
    text = " ".join(str(value).replace("\t", " ").split())
    return text if len(text) <= 400 else text[:399] + "…"


def tabx_text(fields, rows, note):
    doc = {"description": {"zh": note},
           "schema": {"fields": [{"name": n, "type": t, "title": {"en": n, "zh": z}} for n, t, z in fields]},
           "data": rows}
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":"))


class Wiki:
    """读写维基页面；dry-run 时只写本地目录，且把本地目录当作“线上已有内容”。"""

    def __init__(self, dry_out=None):
        self.dry_out = dry_out
        if not dry_out:
            import wiki
            self.wiki = wiki
            user, password = os.environ.get("BOT_USERNAME", ""), os.environ.get("BOT_PASSWORD", "")
            if user and password:
                wiki.login(user, password)

    def _path(self, title):
        return os.path.join(self.dry_out, title.replace(":", "_").replace("/", os.sep))

    def read(self, title):
        if self.dry_out:
            path = self._path(title)
            if os.path.exists(path):
                with open(path, encoding="utf-8") as fh:
                    return fh.read()
            return None
        try:
            return self.wiki.get_wikitext(title)
        except ValueError:
            return None

    def list_titles(self, prefix):
        """Data 命名空间下以 prefix 开头的页面标题（prefix 不含命名空间）；dry-run 时列本地目录。"""
        if self.dry_out:
            base = os.path.join(self.dry_out, "Data_" + prefix.split("/")[0])
            root = os.path.join(self.dry_out, "Data_" + prefix.rstrip("/").replace("/", os.sep))
            found = []
            for folder, _dirs, files in os.walk(os.path.dirname(root) if not os.path.isdir(root) else root):
                for name in files:
                    rel = os.path.relpath(os.path.join(folder, name), self.dry_out).replace(os.sep, "/")
                    title = "Data:" + rel[len("Data_"):]
                    if title.startswith("Data:" + prefix):
                        found.append(title)
            return sorted(found)
        spaces = self.wiki._get({"action": "query", "meta": "siteinfo", "siprop": "namespaces", "format": "json"})
        data_ns = next(int(k) for k, v in spaces["query"]["namespaces"].items() if v.get("canonical") == "Data")
        titles, params = [], {"action": "query", "list": "allpages", "apnamespace": data_ns,
                              "apprefix": prefix, "aplimit": 500, "format": "json"}
        while True:
            data = self.wiki._get(params)
            titles += [x["title"] for x in data["query"]["allpages"]]
            if "continue" not in data:
                return titles
            params.update(data["continue"])

    def read_rows(self, title):
        text = self.read(title)
        return json.loads(text)["data"] if text else []

    def write(self, title, text, summary):
        if self.read(title) == text:
            return False
        if self.dry_out:
            path = self._path(title)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            print("写出", path)
        else:
            self.wiki.edit_page(title, text, summary=summary, bot=True)
        return True


# ── 主流程 ──────────────────────────────────────────────────


def inherit_backport_labels(prs):
    """回移 PR 常常没有标签，从原 PR 取（原 PR 与回移在同一个仓库）。"""
    need = {(repo, row["origin"]): key for key, row in prs.items()
            for repo in [key[0]] if row.get("origin") and not row.get("labels")}
    if not need:
        return
    meta = fetch_meta(list(need))
    for origin_key, key in need.items():
        info = meta.get(origin_key)
        if info and info["labels"]:
            prs[key]["labels"] = info["labels"]


def collect_prs(prev, version, changelog, until=None, with_pack=True, extra=None):
    """一个整合包版本的全部 PR：官方日志里的，加上整合包本体仓库在两版发布之间合并的。

    extra 是只出现在测试版、没有进入最终日志的 PR（保持它们自己的 pack_version）。
    """
    prs = dict(read_changelog(changelog, version))
    for key, row in (extra or {}).items():
        prs.setdefault(key, row)
    if with_pack:
        for key, row in pack_repo_prs(prev, version, until).items():
            prs.setdefault(key, row)
    titles = {k: r["title"] for k, r in prs.items()}
    meta = fetch_meta(list(prs), titles)
    for key, row in prs.items():
        info = meta.get(key, {})
        if "labels" not in row:
            row["labels"] = info.get("labels", [])
            row["origin"] = info.get("origin", 0)
        for field, default in zip(DETAIL_FIELDS, DETAIL_DEFAULTS):
            if field in info:
                row[field] = info[field]
            else:
                row.setdefault(field, default)
        row["merge_sha"] = info.get("merge_sha", "")  # 只用于按标签判断测试版，不写进表
        row["no_meta"] = not info  # 私有仓库等读不到时，写入时保留线上已有的标签、日期、回移信息和详情
    inherit_backport_labels(prs)
    return prs


def first_seen_logs(prev, version):
    """判断“首次出现”用的日志：[(测试版, 日志文件名)]，按发布顺序。

    优先用从上一个正式版累计的日志。有些测试版官方只给了增量日志（如 2.3.0-RC-2 只有 RC-1 到 RC-2 的），
    这时改用从最近的更早测试版起的增量日志：增量日志里的 PR 就是在该测试版首次出现的。
    """
    index = changelog_index()
    targets = sorted({tgt for (_, tgt) in index if PRE.match(tgt) and PRE.match(tgt)["base"] == version}, key=version_key)
    found = []
    for tgt in targets:
        name = index.get((prev, tgt))
        if not name:
            srcs = [src for (src, t) in index
                    if t == tgt and PRE.match(src) and PRE.match(src)["base"] == version and version_key(src) < version_key(tgt)]
            name = index[(max(srcs, key=version_key), tgt)] if srcs else None
        if name:
            found.append((tgt, name))
    return found


def prerelease_names(prev, version):
    """本版本的全部测试版（有日志的与有清单的），按发布顺序。"""
    found = {pre for pre, _ in first_seen_logs(prev, version)}
    found.update(n for n in manifest_names() if PRE.match(n) and PRE.match(n)["base"] == version)
    return sorted(found, key=version_key)


_mirrors = None


def mirror_root():
    global _mirrors
    if _mirrors is None:
        _mirrors = tempfile.TemporaryDirectory(prefix="history-mirrors-", ignore_cleanup_errors=True)
    return _mirrors.name


def tag_first_seen(pres, dates, prs):
    """按各测试版清单里的模组版本标签，给出 {(仓库, 编号): 最早包含它的测试版}。

    只处理带合并时间的行；整合包本体仓库不在清单里。取不到仓库或没有清单的部分略过。
    """
    by_repo = defaultdict(list)
    for (repo, number), row in prs.items():
        if repo != PACK_REPO and row.get("merged_at"):
            by_repo[repo].append(dict(row, number=number))
    if not by_repo:
        return {}
    manifests = [(pre, load_manifest(pre), dates.get(pre)) for pre in pres]
    found = {}
    for repo, rows in sorted(by_repo.items()):
        builds = [(pre, mods[repo]["build"], date) for pre, mods, date in manifests if mods and repo in mods]
        folder = history_tags.clone(repo, mirror_root()) if builds else None
        if not folder:
            continue
        for number, pre in history_tags.first_in_tags(folder, rows, builds).items():
            found[(repo, number)] = pre
    return found


def first_seen(prev, version, prs):
    """给每个 PR 标出首次出现的测试版；返回只出现在测试版里的 PR（没有进入 prs）。

    取两种依据里较早的一个：最早列出它的测试版日志（日志的取法见 first_seen_logs，日志会漏列），
    和最早包含它的测试版模组标签（见 tag_first_seen）。
    整合包本体仓库的 PR 不在日志和清单里，按合并时刻与各测试版发布时刻比较。
    """
    seen, orphans = {}, {}
    for pre, name in first_seen_logs(prev, version):
        for key, row in parse_prs(changelog_text(name), pre).items():
            seen.setdefault(key, pre)
            orphans.setdefault(key, row)
    pres = prerelease_names(prev, version)
    dates = {pre: release_date(pre) for pre in pres}
    tagged = tag_first_seen(pres, dates, prs)
    for key, row in prs.items():
        found = [v for v in (seen.get(key), tagged.get(key)) if v]
        row["first_seen"] = min(found, key=version_key) if found else ""
        if key[0] == PACK_REPO and row.get("merged_at"):
            for pre in pres:
                if dates[pre] and row["merged_at"] <= dates[pre]:
                    row["first_seen"] = pre
                    break
    return {k: r for k, r in orphans.items() if k not in prs}


def write_manifest(wiki, version, mods, summary):
    if mods is None:
        return
    rows = [[n, i["build"], i["side"], i["source"]] for n, i in sorted(mods.items(), key=lambda x: x[0].lower())]
    wiki.write("Data:History/Manifest/%s.tabx" % version,
               tabx_text(MANIFEST_FIELDS, rows, "整合包 %s 的模组清单，由脚本从官方清单生成" % version), summary)


def write_events(wiki, version, events, summary):
    series = ".".join(version.split(".")[:2])
    title = "Data:History/ModEvents/%s.tabx" % series
    kept = [r for r in wiki.read_rows(title) if r[0] != version]
    merged = sorted(kept + events, key=lambda r: (version_key(r[0]), r[1].lower()))
    wiki.write(title, tabx_text(EVENT_FIELDS, merged, "%s 系列各版本的模组新增、升级、移除，由脚本比较相邻两版清单或读更新日志得出" % series), summary)


def keep_marks(old, new):
    """整行覆盖前保留线上已有、本次算不出的两类标记。

    已发布于：只有每日构建能认出主分支原 PR 随哪个正式版发布过（且只看当前系列），新版本正式发布后的采集
    算不出来，所以线上有值就不清空；除非这一行现在就记在那个版本名下。
    首次出现的测试版：线上值与本行属于同一个版本时，取两者中较早的（补写过的值不会被日志漏列冲掉）。
    """
    if old[7] and not new[7] and old[7] != new[4]:
        new[7], new[8] = old[7], old[8]
    m = PRE.match(old[9] or "")
    if m and m["base"] == new[4] and (not new[9] or version_key(old[9]) < version_key(new[9])):
        new[9] = old[9]


def write_prs(wiki, version, prs, summary, claim=None):
    """写 PR 索引分片。claim 给出时处理的是未发布版本：只覆盖线上还没有的行，或 claim 认领的行。"""
    shards = defaultdict(dict)
    blind = {key for key, row in prs.items() if row.get("no_meta")}
    for (repo, number), row in prs.items():
        shards[(repo, number // SHARD)][number] = [
            number, cell(row["title"]), row["author"], row["build"], row.get("pack_version", version),
            ",".join(row["labels"]), row.get("origin", 0), row.get("shipped_in", ""),
            row.get("shipped_by", 0), row.get("first_seen", "")] + [row.get(f, d) for f, d in zip(DETAIL_FIELDS, DETAIL_DEFAULTS)]
    for (repo, k), new_rows in sorted(shards.items()):
        title = "Data:History/PR/%s/%d.tabx" % (repo, k)
        existing = {r[0]: r for r in read_pr_rows(wiki, title)}
        for n, row in list(new_rows.items()):
            if (repo, n) in blind and n in existing:
                row[5:9] = existing[n][5:9]  # 标签、回移自、已发布版本、发布用的回移 PR
                row[COL_OPENED:] = existing[n][COL_OPENED:]
            if n in existing:
                keep_marks(existing[n], row)
        if claim:
            new_rows = {n: r for n, r in new_rows.items() if n not in existing or claim(repo, existing[n])}
        existing.update(new_rows)
        data = [existing[n] for n in sorted(existing)]
        wiki.write(title, tabx_text(PR_FIELDS, data, "PR 索引，只由脚本写入"), summary)
    return len(shards)


def add_repos(wiki, mods, prs, summary):
    """新出现的仓库追加到 Repos.tabx。"""
    known = {r[0]: r for r in wiki.read_rows("Data:History/Repos.tabx")}
    added = 0
    for name, info in (mods or {}).items():
        if name not in known:
            known[name] = [name, info["source"], "", "", "", "active", ""]
            added += 1
    for repo, _ in prs:
        if repo not in known:
            known[repo] = [repo, "pack" if repo == PACK_REPO else "github", "", "", "", "active", ""]
            added += 1
    if added:
        data = [known[k] for k in sorted(known, key=str.lower)]
        wiki.write("Data:History/Repos.tabx", tabx_text(REPO_FIELDS, data, "模组与仓库总表，角色与标签待整理"), summary)
        print("Repos 新增", added, "行")


def sync_prerelease(wiki, version, pred, label=""):
    """一个测试版的清单与模组变动（相对上一个测试版，第一个测试版相对上一个正式版）。PR 不在这里写。"""
    summary = "更新历史采集：整合包 %s（测试版）" % version
    events, mods = module_events(pred, version, changelog_index().get((pred, version)))
    write_manifest(wiki, version, mods, summary)
    write_events(wiki, version, events, summary)
    print("   测试版 %s（上一版 %s）：模组变动 %d 条%s" % (version, pred, len(events), "" if mods is not None else "，无清单，读日志得出"))


def sync_prereleases(wiki, prev, pres):
    pred = prev
    for pre in pres:
        sync_prerelease(wiki, pre, pred)
        pred = pre


def sync_stable(wiki, version):
    prev, changelog = previous_version(version)
    if not prev:
        print("找不到 %s 的更新日志，跳过" % version)
        return
    print("== %s（上一版 %s）" % (version, prev))
    summary = "更新历史采集：整合包 %s" % version
    pres = prereleases(prev, version)
    sync_prereleases(wiki, prev, pres)
    events, mods = module_events(prev, version, changelog)
    write_manifest(wiki, version, mods, summary)
    write_events(wiki, version, events, summary)
    # 先找出只出现在测试版、没有进入最终日志的 PR，再收集全部 PR 并标首次出现
    orphans = first_seen(prev, version, read_changelog(changelog, version))
    prs = collect_prs(prev, version, changelog, extra=orphans)
    first_seen(prev, version, prs)  # 含只出现在测试版的 PR：此时有了合并时间，可按标签判断
    count = write_prs(wiki, version, prs, summary)
    print("PR %d 条（其中 %d 条只出现在测试版），分片 %d 个；模组变动 %d 条" % (len(prs), len(orphans), count, len(events)))
    add_repos(wiki, mods, prs, summary)


def sync_daily(wiki, latest):
    """每日构建：相对最新正式版的全部 PR 都算作下一个版本的内容，不做筛选。

    这个版本如果已经发布过测试版，测试版的清单、变动和“首次出现”也一起处理。
    正式版发布后，原先记在它名下却没有进入它的日志的 PR 会被重新认领到下一个版本（见 claim）。
    """
    info = json.loads(http(RAW + "manifests/daily.json", accept="*/*"))
    m = re.match(r"^(\d+\.\d+\.\d+)", info.get("config", ""))
    if not m:
        print("无法从 daily 清单得知下一个版本号：%s" % info.get("config"))
        return
    version = m.group(1)
    changelog = "changelog from %s to daily.md" % latest
    if changelog not in changelog_index().values():
        print("没有 %s，跳过每日构建" % changelog)
        return
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    backports = released_backports(latest)
    print("同系列正式版里已发布过的回移：%d 个" % len(backports))
    print("== %s（上一版 %s，未发布）" % (version, latest))
    summary = "更新历史采集：整合包 %s（每日构建）" % version
    pres = prereleases(latest, version)
    sync_prereleases(wiki, latest, pres)
    events, daily_mods = module_events(latest, "daily", changelog)
    events = [[version] + r[1:] for r in events]
    write_manifest(wiki, version, daily_mods, summary)
    write_events(wiki, version, events, summary)

    prs = collect_prs(latest, version, changelog, until=now)
    first_seen(latest, version, prs)
    for key, row in prs.items():
        row["pack_version"] = version
        row["shipped_in"], row["shipped_by"] = "", 0
        if key in backports:
            row["shipped_by"], row["shipped_in"] = backports[key]

    # 认领规则：线上没有的行；已记在这个版本名下的行；以及记在最新正式版名下、却不在它的日志里的行
    # （正式版发布后才合并的内容，之前被暂记为这个正式版）。整合包本体仓库的 PR 则看合并日期是否晚于正式版发布。
    latest_prev, latest_log = previous_version(latest)
    shipped = set(read_changelog(latest_log, latest)) if latest_log else set()
    released_at = (release_date(latest) or "")[:10]

    def claim(repo, row):
        if row[4] == version:
            return True
        if row[4] != latest:
            return False
        if repo == PACK_REPO:
            return bool(released_at) and row[COL_MERGED][:10] > released_at
        return (repo, row[0]) not in shipped

    count = write_prs(wiki, version, prs, summary, claim)
    print("PR %d 条，分片 %d 个；模组变动 %d 条" % (len(prs), count, len(events)))
    add_repos(wiki, daily_mods, prs, summary)


def released_backports(latest):
    """最新正式版所在系列（如 2.9）内各正式版里的回移：{(仓库, 原 PR 编号): (回移 PR 编号, 版本)}。

    每日构建来自主分支，其中的原 PR 若已经通过回移随这些版本发布，就不算下一个版本的新内容。
    """
    series = ".".join(latest.split(".")[:2])
    found = {}
    for version in stable_versions():
        if ".".join(version.split(".")[:2]) != series:
            continue
        if version.split(".")[2:3] == ["0"]:
            continue  # 系列的首个版本来自主分支，没有回移
        prev, changelog = previous_version(version)
        if not prev:
            continue
        for (repo, number), row in collect_prs(prev, version, changelog, with_pack=False).items():
            if row.get("origin"):
                found.setdefault((repo, row["origin"]), (number, version))
    return found


def fill_details(wiki, repo=None, limit=None):
    """给已有的 PR 行补开启时间、合并时间和改动规模：只补 opened_at 为空的行，其余列原样保留。

    读不到的行（私有仓库、已删除的仓库）opened_at 仍为空，下次运行会再试一次。
    limit 给出时最多补这么多行（试跑用）。
    """
    prefix = "History/PR/" + (repo + "/" if repo else "")
    filled = tried = 0
    for title in wiki.list_titles(prefix):
        shard_repo = title.split("/")[2]
        rows = read_pr_rows(wiki, title)
        todo = [r for r in rows if not r[COL_OPENED]]
        if limit is not None:
            todo = todo[:max(0, limit - tried)]
        if not todo:
            continue
        tried += len(todo)
        meta = fetch_meta([(shard_repo, r[0]) for r in todo])
        for row in todo:
            info = meta.get((shard_repo, row[0]))
            if info:
                row[COL_OPENED:] = [info[f] for f in DETAIL_FIELDS]
                filled += 1
        wiki.write(title, tabx_text(PR_FIELDS, rows, "PR 索引，只由脚本写入"), "更新历史采集：补全 PR 的开启与合并时间、改动规模")
        if limit is not None and tried >= limit:
            break
    print("补全详情：尝试 %d 行，成功 %d 行" % (tried, filled))


def migrate_layout(wiki, repo=None):
    """把线上仍是旧布局（16 列，含 merged）的 PR 分片改写成新布局（15 列）。已是新布局的分片不动。"""
    prefix = "History/PR/" + (repo + "/" if repo else "")
    changed = total = 0
    for title in wiki.list_titles(prefix):
        raw = wiki.read_rows(title)
        total += 1
        if all(len(r) == PR_COLUMNS for r in raw):
            continue
        rows = [pr_row(r) for r in raw]
        wiki.write(title, tabx_text(PR_FIELDS, rows, "PR 索引，只由脚本写入"), "更新历史采集：PR 表去掉与合并时间重复的 merged 列")
        changed += 1
    print("分片 %d 个，改写 %d 个" % (total, changed))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--versions", nargs="+", help="要处理的正式版（其测试版一并处理）；默认处理最新的正式版，并同步每日构建")
    parser.add_argument("--no-daily", action="store_true", help="不同步每日构建")
    parser.add_argument("--fill-details", action="store_true",
                        help="只给线上已有的 PR 行补开启时间、合并时间和改动规模，不处理版本；可与 --repo、--limit 合用")
    parser.add_argument("--migrate-layout", action="store_true",
                        help="只把线上旧布局（含 merged 列）的 PR 分片改写成新布局，不处理版本；可与 --repo 合用")
    parser.add_argument("--repo", help="与 --fill-details、--migrate-layout 合用，只处理一个仓库")
    parser.add_argument("--limit", type=int, help="与 --fill-details 合用，最多补这么多行")
    parser.add_argument("--dry-run", action="store_true", help="不连维基，只写到 --out 目录")
    parser.add_argument("--out", default="history-out", help="dry-run 的输出目录")
    args = parser.parse_args()
    stable = stable_versions()
    versions = args.versions or stable[-1:]
    wiki = Wiki(args.out if args.dry_run else None)
    if args.migrate_layout:
        migrate_layout(wiki, args.repo)
        return
    if args.fill_details:
        fill_details(wiki, args.repo, args.limit)
        return
    for version in versions:
        sync_stable(wiki, version)
    if not args.versions and not args.no_daily:
        sync_daily(wiki, stable[-1])


if __name__ == "__main__":
    main()
