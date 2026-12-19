"""把条目页里手写的“章节-历史”迁到 Data:History 的 PR 注释（Notes）。

旧的写法是页面里手写版本标签和说明，大多数条目没有标明对应的 PR（2026-12 抽查：788 条里只有 26 条带 PR 链接）。
迁移分三步，前两步可以交给人或子代理判断，第三步由脚本执行。条目模板在没有填写 章节-历史 时会自动读取数据表，所以迁完的页面只需删掉该参数。

  1. scan：读本地镜像里的页面，列出每一条的版本、说明和已有的 PR 引用。
       python scripts/history_migrate.py scan 基岩 工业电弧炉
  2. search：在某个正式版的官方更新日志里按英文关键词找候选 PR（标题、仓库、构建号）。
       python scripts/history_migrate.py search 2.9.0 "electric arc" EAF
     判断某条说明对应哪个 PR，把结果写进一个决定文件（见下）。
  3. apply：按决定文件写入 Notes，并改写页面。
       python scripts/history_migrate.py apply decisions.json [--dry-run]

决定文件（JSON）：
  {
    "pages": {
      "基岩": {
        "finish": true,                 # 已对应的条目迁完，删除页面的章节-历史参数，之后由条目模板自动生成
        "keep": [0],                    # 可选：finish 时仍保留手写的条目序号（scan 里的 [n]），挪到章节-历史-首
        "notes": [
          {"pr": "NewHorizonsCoreMod#1916", "text": "说明（缺省时取原条目去掉版本和引用后的文字）",
           "importance": "routine"}     # 可选：routine、notable、headline
        ]
      }
    }
  }
没有对应页面的注释（拆写旧条目等）放在顶层的 "notes" 列表里，格式相同，pages 可选。
一个 PR 一行；说明写不下的、对应不上 PR 的条目不写进决定文件，页面保留手写的章节-历史（finish 为 false）。
同一个 PR 已经有注释（涉及别的页面）时，只把页面名追加到它的 pages 列，说明不覆盖。

环境变量与 history_sync.py 相同；本地镜像目录用 --mirror 指定（默认 ../GTNH-Huijiwiki-Editing/wikitext）。
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import history_sync as hs  # noqa: E402

NOTES_FIELDS = [("number", "number", "PR 编号"), ("status", "string", "状态"), ("labels", "string", "更新标签"),
                ("importance", "string", "重要度"), ("pages", "string", "涉及页面"), ("text", "string", "说明"),
                ("merge_into", "string", "合并到")]
DEFAULT_MIRROR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..",
                              "GTNH-Huijiwiki-Editing", "wikitext")
PR_LINK = re.compile(r"github\.com/GTNewHorizons/([^/\s\]]+)/pull/(\d+)")
VERSION_LABEL = re.compile(r"^\*+\s*\{\{VersionLabel\|(?P<v>[^}|]+)[^}]*\}\}\s*[：:]?\s*")
REF = re.compile(r"<ref[^>]*>.*?</ref>", re.S)
SECTION = re.compile(r"\|章节-历史=(?P<body>.*?)(?=\n\|[^\n=|]*=|\n\}\})", re.S)


def page_path(mirror, page):
    """本地镜像里的页面文件；条目放在按首字分的文件夹下，找不到时在整个镜像里按文件名查。"""
    for root, _, files in os.walk(mirror):
        if page + ".wikitext" in files:
            return os.path.join(root, page + ".wikitext")
    raise SystemExit("镜像里找不到页面：%s（先 python wiki.py pull 页面名）" % page)


def bullets(body):
    return [line for line in body.split("\n") if line.strip().startswith("*")]


def clean_text(line):
    text = REF.sub("", VERSION_LABEL.sub("", line.strip())).strip()
    return re.sub(r"^\*+\s*", "", text)


def scan(args):
    for page in args.pages:
        text = open(page_path(args.mirror, page), encoding="utf-8").read()
        m = SECTION.search(text)
        print("== %s" % page)
        if not m:
            print("   没有章节-历史，或写法不是单个参数")
            continue
        for i, line in enumerate(bullets(m.group("body"))):
            version = VERSION_LABEL.match(line.strip())
            refs = ["%s#%s" % x for x in PR_LINK.findall(line)]
            print("   [%d] %s | PR 引用：%s | %s" % (i, version["v"] if version else "?", ", ".join(refs) or "无", clean_text(line)[:80]))


def search(args):
    prev, changelog = hs.previous_version(args.version)
    if not changelog:
        raise SystemExit("找不到 %s 的更新日志" % args.version)
    rows = hs.read_changelog(changelog, args.version)
    patterns = [re.compile(k, re.I) for k in args.keywords]
    found = 0
    for (repo, number), row in sorted(rows.items()):
        if all(p.search(row["title"] + " " + repo) for p in patterns):
            print("%s#%d\t%s\t%s" % (repo, number, row["build"], row["title"]))
            found += 1
    print("共 %d 条（%s 的 %d 个 PR 中）" % (found, args.version, len(rows)))


def notes_title(repo, number):
    return "Data:History/Notes/%s/%d.tabx" % (repo, number // hs.SHARD)


def apply(args):
    decisions = json.load(open(args.file, encoding="utf-8"))
    wiki = hs.Wiki(args.out if args.dry_run else None)
    shards = {}

    def load(repo, number):
        title = notes_title(repo, number)
        if title not in shards:
            shards[title] = {r[0]: list(r) for r in wiki.read_rows(title)}
        return shards[title]

    def upsert(note, pages):
        repo, number = note["pr"].rsplit("#", 1)
        number = int(number)
        rows = load(repo, number)
        row = rows.get(number)
        if row:
            have = [x for x in row[4].split(",") if x]
            row[4] = ",".join(have + [x for x in pages if x not in have])
        else:
            if note.get("text") is None:
                raise SystemExit("%s 没有写 text" % note["pr"])
            rows[number] = [number, "done", "", note.get("importance", "routine"), ",".join(pages), hs.cell(note["text"]), ""]

    for page, spec in decisions.get("pages", {}).items():
        path = page_path(args.mirror, page)
        source = open(path, encoding="utf-8").read()
        m = SECTION.search(source)
        lines = bullets(m.group("body")) if m else []
        for note in spec.get("notes", []):
            upsert(note, [page])
        if spec.get("finish") and m:
            # 条目模板在没有填写 章节-历史 时自动读取数据表，所以迁完的页面直接删掉这个参数；
            # 仍要保留的手写条目挪到 章节-历史-首，显示在自动生成的表格之前。
            kept = [lines[i] for i in spec.get("keep", [])]
            if kept:
                new = source[:m.start()] + "|章节-历史-首=" + "\n".join(kept) + source[m.end():]
            else:
                new = source[:m.start()] + source[m.end() + 1:]
            if args.dry_run:
                print("%s：章节-历史（%d 条）将删除，保留 %d 条放进章节-历史-首" % (page, len(lines), len(spec.get("keep", []))))
            else:
                open(path, "w", encoding="utf-8").write(new)
                print("已改写本地页面 %s，需要 python wiki.py push 上传" % page)
    # 不涉及具体页面的注释（如拆写合并过的条目）：{"notes": [{"pr": "仓库#编号", "text": "…", "pages": ["页面名"]}]}
    for note in decisions.get("notes", []):
        upsert(note, note.get("pages", []))
    for title, rows in shards.items():
        data = [rows[n] for n in sorted(rows)]
        wiki.write(title, hs.tabx_text(NOTES_FIELDS, data, "PR 注释，由人和子代理填写"), "更新历史：迁移条目页的历史说明")
    print("写入 %d 个 Notes 分片" % len(shards))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mirror", default=DEFAULT_MIRROR, help="本地镜像 wikitext 目录")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("scan")
    p.add_argument("pages", nargs="+")
    p.set_defaults(func=scan)
    p = sub.add_parser("search")
    p.add_argument("version")
    p.add_argument("keywords", nargs="+", help="正则，全部匹配才算命中；匹配标题与仓库名，不分大小写")
    p.set_defaults(func=search)
    p = sub.add_parser("apply")
    p.add_argument("file")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--out", default="history-out")
    p.set_defaults(func=apply)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
