"""生成 Data:History 的示例数据表（2.9.2、2.9.3），写入本地镜像 wikitext/Data/History/。

输入：data/prs.json（fetch_prs.py 生成）、DreamAssemblerXXL 的各版清单、维基上的 版本/2.9.2 与 版本/2.9.3。
用法：python build_data.py
"""
import json
import os
import re
import sys
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", ".."))
OUT = os.path.join(ROOT, "wikitext", "Data", "History")
MANIFESTS = r"E:/Workspace/DreamAssemblerXXL/releases/manifests"
PAGES = os.path.join(ROOT, "wikitext", "0", "版本")
SHARD = 500
IMPORTANCE_NAMES = ["routine", "notable", "headline"]
VERSIONS = ["2.9.2", "2.9.3"]
PREVIOUS = {"2.9.2": "2.9.1", "2.9.3": "2.9.2"}
UPDATE_LABELS = ["新功能", "改进", "修复", "破坏性变更", "影响平衡", "性能", "重构", "资源变更", "杂项"]
PULL = re.compile(r"\[https://github\.com/GTNewHorizons/([^/\s\]]+)/pull/(\d+)[^\]]*\]")
LABEL = re.compile(r"\{\{UpdateLabel\|([^}]*)\}\}")
OLD_LABEL = re.compile(r"\{\{(?:FB|IMP|OPTI|NEWC|NERF)\}\}")
ITEM = re.compile(r"\{\{Item\|([^}|]+)")
MOD_HEADER = re.compile(r"^={3,6}\s*(.+?)（.*?）\s*={3,6}\s*$")


def write_tabx(path, fields, rows, note):
    """fields: [(name, type, 中文标题)]。"""
    doc = {"description": {"zh": note},
           "schema": {"fields": [{"name": n, "type": t, "title": {"en": n, "zh": z}} for n, t, z in fields]},
           "data": rows}
    full = os.path.join(OUT, path + ".tabx.wikitext")
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, ensure_ascii=False, separators=(",", ":"))
    return full


def load_manifest(version):
    with open(os.path.join(MANIFESTS, version + ".json"), encoding="utf-8") as fh:
        data = json.load(fh)
    mods = {}
    for kind, key in (("github", "github_mods"), ("external", "external_mods")):
        for name, info in data[key].items():
            mods[name] = {"build": info["version"], "side": info.get("side", ""), "source": kind}
    return mods


def build_manifest_and_events():
    manifests = {v: load_manifest(v) for v in set(VERSIONS) | set(PREVIOUS.values())}
    for v in VERSIONS:
        rows = [[n, i["build"], i["side"], i["source"]] for n, i in sorted(manifests[v].items(), key=lambda x: x[0].lower())]
        write_tabx("Manifest/" + v, [("mod", "string", "模组"), ("build", "string", "构建号"),
                                     ("side", "string", "端"), ("source", "string", "来源")],
                   rows, "整合包 %s 的模组清单，由脚本从官方清单生成" % v)
    events = []
    for v in VERSIONS:
        new, old = manifests[v], manifests[PREVIOUS[v]]
        for name in sorted(set(new) | set(old), key=str.lower):
            if name not in old:
                events.append([v, name, "add", "", new[name]["build"]])
            elif name not in new:
                events.append([v, name, "remove", old[name]["build"], ""])
            elif new[name]["build"] != old[name]["build"]:
                events.append([v, name, "update", old[name]["build"], new[name]["build"]])
    write_tabx("ModEvents/2.9", [("pack_version", "string", "整合包版本"), ("mod", "string", "模组"),
                                 ("event", "string", "事件"), ("from_build", "string", "旧构建号"),
                                 ("to_build", "string", "新构建号")],
               events, "2.9 系列各版本的模组新增、升级、移除，由脚本比较相邻两版清单生成")
    print("事件", len(events))
    return manifests


def build_repos(manifests, prs):
    names = {}
    for v in VERSIONS:
        for name, info in manifests[v].items():
            names[name] = info["source"]
    for r in prs:
        names.setdefault(r["repo"], "github")
    rows = []
    for name in sorted(names, key=str.lower):
        kind = names[name]
        if name == "GT-New-Horizons-Modpack":
            kind = "pack"
        rows.append([name, kind, "", "", "", "active", ""])
    write_tabx("Repos", [("repo", "string", "仓库或清单名"), ("kind", "string", "类型"),
                         ("zh_name", "string", "中文名"), ("role", "string", "角色"),
                         ("tags", "string", "主题标签"), ("status", "string", "状态"),
                         ("page", "string", "对应页面")], rows, "模组与仓库总表，角色与标签待整理")
    print("仓库", len(rows))


def build_prs(prs):
    shards = defaultdict(list)
    for r in sorted(prs, key=lambda x: (x["repo"], x["number"])):
        shards[(r["repo"], r["number"] // SHARD)].append(
            [r["number"], r["title"], r["author"], r["build"], r["pack_version"], ",".join(r["labels"]), r["merged"]])
    for (repo, k), rows in shards.items():
        write_tabx("PR/%s/%d" % (repo, k),
                   [("number", "number", "PR 编号"), ("title", "string", "标题"), ("author", "string", "作者"),
                    ("build", "string", "构建号"), ("pack_version", "string", "整合包版本"),
                    ("labels", "string", "GitHub 标签"), ("merged", "string", "合并日期")],
                   rows, "PR 索引，只由脚本写入")
    print("PR 分片", len(shards))


def load_links():
    path = os.path.join(HERE, "data", "links.json")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


LINKS = load_links()
SKIPPED = []  # 多 PR 条目中成员之间没有互相引用的，不写注释，留给人按 PR 拆写


def connected(links):
    """条目里的 PR 在 GitHub 上互相提到（直接或经由回移前的原 PR），连成一片才算关联。"""
    keys = ["%s#%d" % k for k in links]
    seen, stack = {keys[0]}, [keys[0]]
    while stack:
        cur = stack.pop()
        for nxt in LINKS.get(cur, []):
            if nxt in keys and nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return len(seen) == len(keys)


def parse_page(version):
    """返回 notes: {(repo,num): dict} 和 importance: {(repo,num): int}。"""
    with open(os.path.join(PAGES, version + ".wikitext"), encoding="utf-8") as fh:
        lines = fh.read().split("\n")
    notes, main_hits = {}, []
    section = ""
    for line in lines:
        head = re.match(r"^==\s*([^=].*?)\s*==\s*$", line)
        if head:
            section = head.group(1)
            continue
        if not line.startswith("* "):
            continue
        links = [(m.group(1), int(m.group(2))) for m in PULL.finditer(line)]
        if not links:
            continue
        labels = [x.strip() for x in LABEL.findall(line)]
        important = "重要更新" in labels
        labels = [x for x in labels if x in UPDATE_LABELS]
        text = LABEL.sub("", line[2:])
        text = OLD_LABEL.sub("", text)
        text = PULL.sub("", text)
        text = re.sub(r"\[https?://[^\]\s]+ [^\]]*\]", "", text)  # 其余外部链接（如 issues）不进说明
        text = re.sub(r"\s+", " ", text).strip()
        if section == "主要更改":
            main_hits.append((links, important, labels, text))
            continue
        if len(links) > 1 and not connected(links):
            SKIPPED.append({"version": version, "prs": ["%s#%d" % k for k in links], "text": text})
            continue
        main = links[0]
        if main in notes:
            continue
        pages = []
        for name in ITEM.findall(text):
            name = name.strip()
            if name and not name.startswith("@") and name not in pages:
                pages.append(name)
        notes[main] = {"labels": labels, "importance": 2 if important else 0, "pages": pages,
                       "text": text, "merge_into": "", "version": version}
        for extra in links[1:]:
            if extra not in notes:
                notes[extra] = {"labels": [], "importance": 0, "pages": [], "text": "",
                                "merge_into": "%s#%d" % main, "version": version}
    # 主要更改：只提高重要度；找不到对应说明的 PR 才补一条
    for links, important, labels, text in main_hits:
        level = 2 if important else 1
        for key in links:
            row = notes.get(key)
            if row is None and len(links) > 1:
                continue
            if row is None:
                pages = [n.strip() for n in ITEM.findall(text) if not n.strip().startswith("@")]
                notes[key] = {"labels": labels, "importance": level, "pages": pages, "text": text,
                              "merge_into": "", "version": version}
                continue
            if row["merge_into"]:
                repo, num = row["merge_into"].split("#")
                row = notes[(repo, int(num))]
            row["importance"] = max(row["importance"], level)
    return notes


def build_notes(prs):
    known = {(r["repo"], r["number"]) for r in prs}
    all_notes = {}
    for v in VERSIONS:
        for key, row in parse_page(v).items():
            if key in known:
                all_notes[key] = row
            else:
                print("忽略（不在 PR 表中）", key)
    shards = defaultdict(list)
    for (repo, num), n in sorted(all_notes.items()):
        # 平台限制：表格单元格是不超过 400 字符的单行字符串。过长的说明在句号处截断，并在日志中留痕。
        if len(n["text"]) > 400:
            cut = n["text"][:399]
            stop = cut.rfind("。")
            n["text"] = cut[:stop + 1] if stop > 100 else cut
            print("说明过长，已截断", repo, num)
        shards[(repo, num // SHARD)].append(
            [num, "done", ",".join(n["labels"]), IMPORTANCE_NAMES[n["importance"]], ",".join(n["pages"]), n["text"], n["merge_into"]])
    for (repo, k), rows in shards.items():
        write_tabx("Notes/%s/%d" % (repo, k),
                   [("number", "number", "PR 编号"), ("status", "string", "状态"), ("labels", "string", "更新标签"),
                    ("importance", "string", "重要度"), ("pages", "string", "涉及页面"),
                    ("text", "string", "说明"), ("merge_into", "string", "合并到")],
                   rows, "PR 注释，由人和子代理填写；示例数据由版本页解析而来")
    with open(os.path.join(HERE, "待拆写.json"), "w", encoding="utf-8") as fh:
        json.dump(SKIPPED, fh, ensure_ascii=False, indent=1)
    print("成员之间没有互相引用、未写注释的多 PR 条目", len(SKIPPED))
    print("注释行", sum(len(v) for v in shards.values()), "分片", len(shards))
    with_pages = [(k, n["pages"]) for k, n in all_notes.items() if n["pages"]]
    print("有 pages 的注释", len(with_pages))
    return all_notes


def build_meta():
    meta = {"schema": 1, "shard_size": SHARD,
            "status": {"pending": "未标注", "done": "已标注", "skip": "无需标注"},
            "importance": {"routine": "例行", "notable": "值得一提", "headline": "头条"},
            "roles": {"content": "内容", "library": "库与前置", "ui": "界面与辅助", "server": "服务端与工具", "pack": "整合包定制"},
            "events": {"add": "新增", "update": "升级", "remove": "移除"}}
    full = os.path.join(OUT, "Meta.json.wikitext")
    os.makedirs(OUT, exist_ok=True)
    with open(full, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=1)


def main():
    with open(os.path.join(HERE, "data", "prs.json"), encoding="utf-8") as fh:
        prs = json.load(fh)
    manifests = build_manifest_and_events()
    build_repos(manifests, prs)
    build_prs(prs)
    build_notes(prs)
    build_meta()


if __name__ == "__main__":
    main()
