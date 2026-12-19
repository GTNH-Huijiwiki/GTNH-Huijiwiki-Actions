"""更新历史采集：把整合包某个版本的 PR、模组清单和模组变动写进维基的 Data:History。

数据来源
  GTNewHorizons/DreamAssemblerXXL 的 releases/manifests/<版本>.json（模组清单）
  GTNewHorizons/DreamAssemblerXXL 的 releases/changelogs/changelog from X to Y.md（每个模组的 PR 与构建号）
  GTNewHorizons/GT-New-Horizons-Modpack 在相邻两个版本发布时间之间合并的 PR（官方日志不含整合包本体）
  GitHub GraphQL：补取标签与合并日期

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

环境变量：GITHUB_TOKEN（Actions 自带；本地没有时用 gh auth token）、AUTHKEY、BOT_USERNAME、BOT_PASSWORD。
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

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

PR_FIELDS = [("number", "number", "PR 编号"), ("title", "string", "标题"), ("author", "string", "作者"),
             ("build", "string", "构建号"), ("pack_version", "string", "整合包版本"),
             ("labels", "string", "GitHub 标签"), ("merged", "string", "合并日期"),
             ("origin", "number", "回移自（原 PR 编号，无则为 0）"),
             ("shipped_in", "string", "已随哪个正式版发布（仅每日构建中的原 PR）"),
             ("shipped_by", "number", "发布时使用的回移 PR 编号，无则为 0")]
PR_COLUMNS = len(PR_FIELDS)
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


def http(url, data=None, accept="application/vnd.github+json"):
    headers = {"User-Agent": "GTNH-Huijiwiki-history-sync", "Accept": accept}
    if github_token() and "api.github.com" in url:
        headers["Authorization"] = "Bearer " + github_token()
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def api_json(url):
    return json.loads(http(url))


def graphql(query):
    body = json.dumps({"query": query}).encode()
    return json.loads(http("https://api.github.com/graphql", data=body))["data"]


def version_key(version):
    return tuple(int(x) for x in version.split("."))


# ── 官方清单与日志 ──────────────────────────────────────────


def stable_versions():
    names = [item["name"] for item in api_json(CONTENTS + "manifests")]
    return sorted((n[:-5] for n in names if n.endswith(".json") and STABLE.match(n[:-5])), key=version_key)


def changelog_names():
    names = [item["name"] for item in api_json(CONTENTS + "changelogs")]
    return {m.group(2): n for n in names for m in [CHANGELOG_NAME.match(n)] if m}


def previous_version(version):
    """日志文件名 changelog from X to Y 里的 X。"""
    for name in api_json(CONTENTS + "changelogs"):
        m = CHANGELOG_NAME.match(name["name"])
        if m and m.group(2) == version:
            return m.group(1), name["name"]
    return None, None


def load_manifest(version):
    data = json.loads(http(RAW + "manifests/" + urllib.parse.quote(version + ".json"), accept="*/*"))
    mods = {}
    for source, key in (("github", "github_mods"), ("external", "external_mods")):
        for name, info in data.get(key, {}).items():
            mods[name] = {"build": info.get("version", ""), "side": info.get("side", ""), "source": source}
    return mods


def read_changelog(name, version):
    text = http(RAW + "changelogs/" + urllib.parse.quote(name), accept="*/*").decode("utf-8", errors="replace")
    rows = {}
    for line in text.splitlines():
        m = CHANGELOG_LINE.match(line)
        if m:
            rows[(m["repo"], int(m["num"]))] = {
                "title": m["title"], "author": m["author"], "build": m["build"] or "", "pack_version": version}
    return rows


# ── 整合包本体仓库的 PR ─────────────────────────────────────


def release_date(version):
    try:
        info = api_json("https://api.github.com/repos/%s/%s/releases/tags/%s" % (OWNER, PACK_REPO, version))
        return info["published_at"]
    except Exception:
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
                "labels": [x["name"] for x in item["labels"]], "merged": (item["closed_at"] or "")[:10]}
        if len(items) < 100:
            break
        page += 1
    return rows


BACKPORT_TITLE = re.compile(r"\(#(\d+)\)\s*$")
BACKPORT_BODY = re.compile(
    r"(?i)(?:cherry-?pick(?:ed)?|backport(?:ed)?)\s+(?:of\s+)?"
    r"(?:https://github\.com/%s/([\w.\-]+)/pull/|#)(\d+)" % OWNER)


def find_origin(repo, title, body, base):
    """回移 PR 的原 PR 编号（同仓库）；不是回移或认不出时返回 0。

    目标分支必须是发布分支（release/…），这样直接合入 master 的 PR 不会被标题里的括号误认。
    优先看标题末尾的“(#编号)”，其次看正文里的 Cherrypick of、Backport of。
    """
    if not base.startswith("release"):
        return 0
    m = BACKPORT_TITLE.search(title)
    if m:
        return int(m.group(1))
    m = BACKPORT_BODY.search(body or "")
    if m and (m.group(1) in (None, repo)):
        return int(m.group(2))
    return 0


def fetch_meta(keys, titles=None):
    """按仓库分批取标签、合并日期，并识别回移（titles 给出各 PR 的标题）。"""
    by_repo = defaultdict(list)
    for repo, number in keys:
        by_repo[repo].append(number)
    meta = {}
    for repo, numbers in by_repo.items():
        for i in range(0, len(numbers), 40):
            chunk = numbers[i:i + 40]
            body = " ".join("p%d: pullRequest(number:%d){mergedAt baseRefName body labels(first:20){nodes{name}}}" % (n, n) for n in chunk)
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
                    meta[(repo, n)] = {"merged": (pr["mergedAt"] or "")[:10],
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


def collect_prs(prev, version, changelog, until=None, with_pack=True):
    """一个整合包版本的全部 PR：官方日志里的，加上整合包本体仓库在两版发布之间合并的。"""
    prs = dict(read_changelog(changelog, version))
    if with_pack:
        for key, row in pack_repo_prs(prev, version, until).items():
            prs.setdefault(key, row)
    titles = {k: r["title"] for k, r in prs.items()}
    meta = fetch_meta([k for k, r in prs.items() if "labels" not in r], titles)
    for key, row in prs.items():
        if "labels" not in row:
            info = meta.get(key, {})
            row["labels"] = info.get("labels", [])
            row["merged"] = info.get("merged", "")
            row["origin"] = info.get("origin", 0)
            row["no_meta"] = not info  # 私有仓库等读不到时，写入时保留线上已有的标签、日期和回移信息
    return prs


def sync_version(wiki, version, prev, changelog, new, old, until=None, unreleased=False, backports=None):
    """写入一个整合包版本的清单、模组变动和 PR 索引。

    unreleased 为真时处理的是尚未发布的版本（每日构建）：已经记在更早正式版名下的 PR 不改动，
    且整合包本体仓库的 PR 取到当前时刻为止。
    """
    backports = backports or {}
    print("== %s（上一版 %s%s）" % (version, prev, "，未发布" if unreleased else ""))
    summary = "更新历史采集：整合包 %s%s" % (version, "（每日构建）" if unreleased else "")

    # 模组清单与变动
    rows = [[n, i["build"], i["side"], i["source"]] for n, i in sorted(new.items(), key=lambda x: x[0].lower())]
    wiki.write("Data:History/Manifest/%s.tabx" % version,
               tabx_text(MANIFEST_FIELDS, rows, "整合包 %s 的模组清单，由脚本从官方清单生成" % version), summary)
    events = []
    for name in sorted(set(new) | set(old), key=str.lower):
        if name not in old:
            events.append([version, name, "add", "", new[name]["build"]])
        elif name not in new:
            events.append([version, name, "remove", old[name]["build"], ""])
        elif new[name]["build"] != old[name]["build"]:
            events.append([version, name, "update", old[name]["build"], new[name]["build"]])
    series = ".".join(version.split(".")[:2])
    title = "Data:History/ModEvents/%s.tabx" % series
    kept = [r for r in wiki.read_rows(title) if r[0] != version]
    merged = sorted(kept + events, key=lambda r: (version_key(r[0]), r[1].lower()))
    wiki.write(title, tabx_text(EVENT_FIELDS, merged, "%s 系列各版本的模组新增、升级、移除，由脚本比较相邻两版清单生成" % series), summary)

    # PR 索引
    prs = collect_prs(prev, version, changelog, until)
    for key, row in prs.items():
        row["shipped_in"], row["shipped_by"] = "", 0
        if unreleased and key in backports:
            row["shipped_by"], row["shipped_in"] = backports[key]
    shards = defaultdict(dict)
    blind = {key for key, row in prs.items() if row.get("no_meta")}
    for (repo, number), row in prs.items():
        shards[(repo, number // SHARD)][number] = [
            number, cell(row["title"]), row["author"], row["build"], version, ",".join(row["labels"]), row["merged"],
            row.get("origin", 0), row["shipped_in"], row["shipped_by"]]
    for (repo, k), new_rows in sorted(shards.items()):
        title = "Data:History/PR/%s/%d.tabx" % (repo, k)
        existing = {r[0]: (list(r) + [0, "", 0][len(r) - 7:]) for r in wiki.read_rows(title)}
        for n, row in list(new_rows.items()):
            if (repo, n) in blind and n in existing:
                row[5:10] = existing[n][5:10]
        if unreleased:
            # 已记在更早版本名下的 PR 不改动（回移后同一功能可能在两边都出现）。
            new_rows = {n: r for n, r in new_rows.items() if n not in existing or existing[n][4] == version}
        existing.update(new_rows)
        data = [existing[n] for n in sorted(existing)]
        wiki.write(title, tabx_text(PR_FIELDS, data, "PR 索引，只由脚本写入"), summary)
    print("PR %d 条，分片 %d 个；模组变动 %d 条" % (len(prs), len(shards), len(events)))

    # 新出现的仓库追加到 Repos.tabx
    known = {r[0]: r for r in wiki.read_rows("Data:History/Repos.tabx")}
    added = 0
    for name, info in new.items():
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


def sync_stable(wiki, version):
    prev, changelog = previous_version(version)
    if not prev:
        print("找不到 %s 的更新日志，跳过" % version)
        return
    sync_version(wiki, version, prev, changelog, load_manifest(version), load_manifest(prev))


def sync_daily(wiki, latest):
    """每日构建：相对最新正式版的全部 PR 都算作下一个版本的内容，不做筛选。"""
    info = json.loads(http(RAW + "manifests/daily.json", accept="*/*"))
    m = re.match(r"^(\d+\.\d+\.\d+)", info.get("config", ""))
    if not m:
        print("无法从 daily 清单得知下一个版本号：%s" % info.get("config"))
        return
    version = m.group(1)
    changelog = "changelog from %s to daily.md" % latest
    if changelog not in changelog_files():
        print("没有 %s，跳过每日构建" % changelog)
        return
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    backports = released_backports(latest)
    print("同系列正式版里已发布过的回移：%d 个" % len(backports))
    sync_version(wiki, version, latest, changelog, load_manifest("daily"), load_manifest(latest),
                 until=now, unreleased=True, backports=backports)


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


def changelog_files():
    return {item["name"] for item in api_json(CONTENTS + "changelogs")}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--versions", nargs="+", help="要处理的正式版；默认处理最新的正式版，并同步每日构建")
    parser.add_argument("--no-daily", action="store_true", help="不同步每日构建")
    parser.add_argument("--dry-run", action="store_true", help="不连维基，只写到 --out 目录")
    parser.add_argument("--out", default="history-out", help="dry-run 的输出目录")
    args = parser.parse_args()
    stable = stable_versions()
    versions = args.versions or stable[-1:]
    wiki = Wiki(args.out if args.dry_run else None)
    for version in versions:
        sync_stable(wiki, version)
    if not args.versions and not args.no_daily:
        sync_daily(wiki, stable[-1])


if __name__ == "__main__":
    main()
