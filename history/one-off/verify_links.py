"""核实版本页里“一条说明对应多个 PR”的写法：成员之间在 GitHub 上必须互相提到，才算关联。

读取 版本/2.9.2、2.9.3 中带多个 PR 链接的条目，向 GitHub 取每个 PR 的正文提及和交叉引用，
输出 data/links.json：{"仓库#编号": ["仓库#编号", …]}，表示该 PR 提到过或被提到过的、同样出现在多 PR 条目里的 PR。
用法：python verify_links.py
"""
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PAGES = os.path.join(HERE, "..", "..", "wikitext", "0", "版本")
PULL = re.compile(r"\[https://github\.com/GTNewHorizons/([^/\s\]]+)/pull/(\d+)[^\]]*\]")
URL = re.compile(r"GTNewHorizons/([\w.\-]+)/(?:pull|issues)/(\d+)")
SHORT = re.compile(r"(?<![\w/])#(\d+)\b")


def multi_groups():
    groups = []
    for version in ("2.9.2", "2.9.3"):
        with open(os.path.join(PAGES, version + ".wikitext"), encoding="utf-8") as fh:
            for line in fh:
                if not line.startswith("* "):
                    continue
                links = [(m.group(1), int(m.group(2))) for m in PULL.finditer(line)]
                if len(links) > 1:
                    groups.append(links)
    return groups


def graphql(query):
    out = subprocess.run(["gh", "api", "graphql", "-f", "query=" + query],
                         capture_output=True, text=True, encoding="utf-8")
    if out.returncode != 0:
        raise RuntimeError(out.stderr[:200])
    return json.loads(out.stdout)


def fetch_refs(keys):
    """返回 key → 该 PR 提到的、或交叉引用了它的 PR 集合。"""
    by_repo = {}
    for repo, num in keys:
        by_repo.setdefault(repo, []).append(num)
    refs = {}
    for repo, nums in by_repo.items():
        for i in range(0, len(nums), 20):
            chunk = nums[i:i + 20]
            body = " ".join(
                f"p{n}: pullRequest(number:{n}){{ body timelineItems(first:60, itemTypes:[CROSS_REFERENCED_EVENT]) "
                f"{{ nodes {{ ... on CrossReferencedEvent {{ source {{ __typename ... on PullRequest {{ number repository {{ name }} }} }} }} }} }} }}"
                for n in chunk)
            try:
                data = graphql(f'{{ repository(owner:"GTNewHorizons", name:"{repo}") {{ {body} }} }}')["data"]["repository"]
            except Exception as exc:
                print("失败", repo, exc, file=sys.stderr)
                continue
            for n in chunk:
                pr = data.get(f"p{n}")
                found = set()
                if pr:
                    text = pr["body"] or ""
                    for r, m in URL.findall(text):
                        found.add((r, int(m)))
                    for m in SHORT.findall(text):
                        found.add((repo, int(m)))
                    for node in pr["timelineItems"]["nodes"]:
                        src = (node or {}).get("source") or {}
                        if src.get("__typename") == "PullRequest":
                            found.add((src["repository"]["name"], src["number"]))
                refs[(repo, n)] = found
    return refs


BACKPORT = re.compile(r"Backport of https://github\.com/GTNewHorizons/([\w.\-]+)/pull/(\d+)", re.I)


def origin_of(key, titles, refs_bodies):
    """回移 PR 的原 PR：正文写 Backport of …，或标题以 (#编号) 结尾。"""
    body = refs_bodies.get(key, "")
    m = BACKPORT.search(body)
    if m:
        return (m.group(1), int(m.group(2)))
    m = re.search(r"\(#(\d+)\)\s*$", titles.get(key, ""))
    return (key[0], int(m.group(1))) if m else None


def fetch_body(key):
    out = subprocess.run(["gh", "api", "repos/GTNewHorizons/%s/pulls/%d" % key, "--jq", ".body"],
                         capture_output=True, text=True, encoding="utf-8")
    return out.stdout if out.returncode == 0 else ""


def main():
    groups = multi_groups()
    members = {k for g in groups for k in g}
    refs = fetch_refs(sorted(members))
    # 回移 PR 的关联体现在原 PR 上：再取原 PR 的提及，两边一起比较。
    with open(os.path.join(HERE, "data", "prs.json"), encoding="utf-8") as fh:
        titles = {(r["repo"], r["number"]): r["title"] for r in json.load(fh)}
    bodies = {}
    for k in members:
        bodies[k] = fetch_body(k)
    origin = {k: origin_of(k, titles, bodies) for k in members}
    extra = sorted({o for o in origin.values() if o and o not in refs})
    refs.update(fetch_refs(extra))
    def nodes(k):
        return {k} | ({origin[k]} if origin.get(k) else set())
    def mentioned(k):
        out = set()
        for n in nodes(k):
            out |= refs.get(n, set())
        return out
    links = {}
    for g in groups:
        for a in g:
            for b in g:
                if a == b:
                    continue
                if nodes(b) & mentioned(a) or nodes(a) & mentioned(b):
                    links.setdefault("%s#%d" % a, set()).add("%s#%d" % b)
    result = {k: sorted(v) for k, v in links.items()}
    with open(os.path.join(HERE, "data", "links.json"), "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=0)
    linked = sum(1 for g in groups if len({k for k in g if "%s#%d" % k in result}) == len(g))
    print("多 PR 条目", len(groups), "涉及 PR", len(members), "全部成员都有互相引用的条目", linked)


if __name__ == "__main__":
    main()
