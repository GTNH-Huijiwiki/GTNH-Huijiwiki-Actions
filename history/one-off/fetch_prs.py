"""读取官方更新日志与版本页，向 GitHub 补取标签，输出 data/prs.json。

只覆盖示例范围：2.9.2、2.9.3 两个整合包版本。
用法：python fetch_prs.py
"""
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CHANGELOGS = r"E:/Workspace/DreamAssemblerXXL/releases/changelogs"
WIKI = os.path.join(HERE, "..", "..", "wikitext", "0", "版本")
# 官方日志文件 → 对应的整合包版本
FILES = {
    "changelog from 2.9.1 to 2.9.2.md": "2.9.2",
    "changelog from 2.9.2 to 2.9.3.md": "2.9.3",
}
LINE = re.compile(
    r"^>\s*\*\s*(?P<title>.*?) by @(?P<author>[\w\-\[\]]+) in "
    r"https://github\.com/GTNewHorizons/(?P<repo>[^/]+)/pull/(?P<num>\d+)(?: \((?P<build>[^)]*)\))?\s*$")
PULL = re.compile(r"github\.com/GTNewHorizons/([^/\s\]]+)/pull/(\d+)")


def read_changelog(name, version):
    rows = {}
    with open(os.path.join(CHANGELOGS, name), encoding="utf-8") as fh:
        for line in fh:
            m = LINE.match(line.rstrip("\n"))
            if m:
                key = (m["repo"], int(m["num"]))
                rows[key] = {"repo": m["repo"], "number": int(m["num"]), "title": m["title"],
                             "author": m["author"], "build": m["build"] or "", "pack_version": version}
    return rows


def gh_graphql(query):
    out = subprocess.run(["gh", "api", "graphql", "-f", "query=" + query],
                         capture_output=True, text=True, encoding="utf-8")
    if out.returncode != 0:
        raise RuntimeError(out.stderr)
    return json.loads(out.stdout)


def fetch_meta(keys):
    """按仓库分批取 PR 的标题、作者、合并时间和标签。"""
    by_repo = {}
    for repo, num in keys:
        by_repo.setdefault(repo, []).append(num)
    meta = {}
    for repo, nums in by_repo.items():
        for i in range(0, len(nums), 40):
            chunk = nums[i:i + 40]
            body = " ".join(
                f"p{n}: pullRequest(number:{n}){{title author{{login}} mergedAt labels(first:20){{nodes{{name}}}}}}"
                for n in chunk)
            query = f'{{ repository(owner:"GTNewHorizons", name:"{repo}") {{ {body} }} }}'
            try:
                data = gh_graphql(query)["data"]["repository"]
            except Exception as exc:  # 个别仓库已改名或删除时，跳过并记录
                print("失败", repo, str(exc)[:120], file=sys.stderr)
                continue
            for n in chunk:
                pr = data.get(f"p{n}")
                if pr:
                    meta[(repo, n)] = {
                        "title": pr["title"], "author": (pr["author"] or {}).get("login", ""),
                        "merged": (pr["mergedAt"] or "")[:10],
                        "labels": [x["name"] for x in pr["labels"]["nodes"]]}
    return meta


def main():
    prs = {}
    for name, version in FILES.items():
        prs.update(read_changelog(name, version))
    print("官方日志 PR：", len(prs))
    # 版本页里出现、官方日志里没有的 PR（整合包本体仓库等）
    extra = {}
    for version in ("2.9.2", "2.9.3"):
        with open(os.path.join(WIKI, version + ".wikitext"), encoding="utf-8") as fh:
            for repo, num in PULL.findall(fh.read()):
                key = (repo, int(num))
                if key not in prs:
                    extra[key] = version
    print("版本页额外 PR：", len(extra))
    meta = fetch_meta(list(prs) + list(extra))
    rows = []
    for key, row in prs.items():
        info = meta.get(key, {})
        row["labels"] = info.get("labels", [])
        row["merged"] = info.get("merged", "")
        rows.append(row)
    for key, version in extra.items():
        info = meta.get(key)
        if not info:
            print("取不到：", key, file=sys.stderr)
            continue
        rows.append({"repo": key[0], "number": key[1], "title": info["title"], "author": info["author"],
                     "build": version, "pack_version": version, "labels": info["labels"],
                     "merged": info["merged"]})
    with open(os.path.join(HERE, "data", "prs.json"), "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False, indent=0)
    print("写出", len(rows), "行；有标签的", sum(1 for r in rows if r["labels"]))


if __name__ == "__main__":
    main()
