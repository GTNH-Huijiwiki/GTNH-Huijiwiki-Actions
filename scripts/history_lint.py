"""检查更新历史注释（Data:History/Notes）的说明、链接与涉及页面，给人和子代理写完注释后自检用。

写完注释先跑本脚本，错误必须清零，警告要逐条处理：确实该链就补上，确实不该链就写进决定文件的 lint_ok。
规范全文见维基页面 Project:历史重构 的“注释写作规范”一节。

  python scripts/history_lint.py --decisions decisions.json     检查决定文件里的说明与页面（apply 之前）
  python scripts/history_lint.py --online                       检查线上全部 Notes
  python scripts/history_lint.py --online --repo GT5-Unofficial 只查一个仓库
  python scripts/history_lint.py --refresh ...                  重新下载页面名清单（缓存在 history-out-lint/）
  python scripts/history_lint.py --icons ...                    另外渲染每个 {{Item}}，找出显示不出图标的（名称不是游戏内准确名称，
                                                                或是系列总称却没写 icon=）；会逐批请求维基，比较慢

检查项：
  错误  含 Markdown、版本号或破折号；单元格超过 400 字符；{{Item}} 显示不出图标（仅 --icons）
  警告  涉及页面里的名称现在没有对应页面（可能是红链物品，也可能写错）；说明里出现了本站页面名或系列名，却没有用 {{Item}} 或 [[链接]] 包住；同一词重复套 Item；
        说明里套了 {{Item}} 却没有列入涉及页面；说明里是系列的某一档却没有写总称；出现禁用的口语词
清单来源：主命名空间全部页面名与重定向、Data:单方块机器.tabx 的系列与档位名。
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import history_sync as hs  # noqa: E402

CACHE_DIR = "history-out-lint"
STOPLIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "history", "lint-stoplist.txt")
BANNED = ["怎么", "什么", "怎样", "一下", "其实", "喂饱", "塞进", "打进", "搞定", "咱", "挺好", "很多人"]
VERSION_NUMBER = re.compile(r"(?<![\w.#])\d+\.\d+(?:\.\d+)+(?![\w.])")
MARKDOWN = re.compile(r"\*\*|`|^#{1,6}\s|^\s*[-*]\s", re.M)
MASK = re.compile(r"\{\{.*?\}\}|\[\[.*?\]\]|<code>.*?</code>|<ref.*?</ref>|<[^>]+>", re.S)
ITEM = re.compile(r"\{\{\s*Item\s*\|\s*([^|}]+?)\s*(?:\|[^}]*)?\}\}")
LINK = re.compile(r"\[\[([^\]|#]+)")


def ensure_login():
    """列页面的接口只对登录会话开放；机器人账号优先，没有就用编辑者账号（只读取，不写入）。"""
    import wiki
    for user_key, password_key in (("BOT_USERNAME", "BOT_PASSWORD"), ("EDITOR_USERNAME", "EDITOR_PASSWORD")):
        user, password = os.environ.get(user_key, ""), os.environ.get(password_key, "")
        if user and password:
            wiki.login(user, password)
            return
    raise SystemExit("没有账号环境变量（BOT_USERNAME/BOT_PASSWORD 或 EDITOR_USERNAME/EDITOR_PASSWORD），无法读取页面清单")


def load_dictionary(refresh):
    path = os.path.join(CACHE_DIR, "dict.json")
    if os.path.exists(path) and not refresh:
        return json.load(open(path, encoding="utf-8"))
    import wiki
    ensure_login()
    titles, redirects = [], {}
    for flt in ("nonredirects", "redirects"):
        params = {"action": "query", "list": "allpages", "apnamespace": 0, "aplimit": 500, "apfilterredir": flt, "format": "json"}
        while True:
            data = wiki._get(params)
            for page in data["query"]["allpages"]:
                (titles if flt == "nonredirects" else redirects.setdefault("_names", [])).append(page["title"])
            if "continue" not in data:
                break
            params.update(data["continue"])
    families = {}
    text = wiki.get_wikitext("Data:单方块机器.tabx")
    table = json.loads(text)
    names = [f["name"] for f in table["schema"]["fields"]]
    for row in table["data"]:
        record = dict(zip(names, row))
        family = record.get("type")
        if not family:
            continue
        tiers = [v for k, v in record.items() if k not in ("type",) and isinstance(v, str) and v]
        families[family] = tiers
    result = {"titles": titles, "redirects": redirects.get("_names", []), "families": families}
    os.makedirs(CACHE_DIR, exist_ok=True)
    json.dump(result, open(path, "w", encoding="utf-8"), ensure_ascii=False)
    return result


class Dictionary:
    def __init__(self, raw, stop):
        self.pages = set(raw["titles"]) | set(raw["redirects"])
        self.families = raw["families"]
        self.tier_of = {}
        for family, tiers in self.families.items():
            for tier in tiers:
                self.tier_of.setdefault(tier, family)
        terms = {t for t in self.pages if len(t) >= 2} | set(self.families) | set(self.tier_of)
        self.terms = {t for t in terms if t not in stop and not re.fullmatch(r"[A-Za-z0-9 .:_-]+", t)}
        self.by_first = {}
        for t in self.terms:
            self.by_first.setdefault(t[0], []).append(t)
        for lst in self.by_first.values():
            lst.sort(key=len, reverse=True)

    def resolves(self, name):
        return name in self.pages or name in self.families or name in self.tier_of

    def scan(self, text):
        """最长匹配，返回 [(词, 位置)]。"""
        found, i = [], 0
        while i < len(text):
            hit = None
            for term in self.by_first.get(text[i], ()):
                if text.startswith(term, i):
                    hit = term
                    break
            if hit:
                found.append(hit)
                i += len(hit)
            else:
                i += 1
        return found


def lint_note(key, text, pages, lint_ok, dic):
    out = []
    items = [m.group(1) for m in ITEM.finditer(text)]
    links = [m.group(1).strip() for m in LINK.finditer(text)]
    if len(text) > 400:
        out.append(("错误", "说明超过 400 字符，tabx 单元格放不下"))
    if "\n" in text:
        out.append(("错误", "说明含换行，tabx 单元格必须单行"))
    if MARKDOWN.search(text):
        out.append(("错误", "含 Markdown 写法（**、反引号、行首 -/*/#）；加粗写 ''' ''，代码写 <code>"))
    unmasked = MASK.sub(" ", text)
    if VERSION_NUMBER.search(unmasked):
        out.append(("错误", "说明里出现版本号；版本归属由 PR 表给出，注释里不写"))
    if "——" in text or "—" in text:
        out.append(("错误", "含破折号，改用逗号、冒号或拆句"))
    for word in BANNED:
        if word in text:
            out.append(("警告", "含口语词“%s”，改成书面表达" % word))
    seen = {}
    for name in items:
        seen[name] = seen.get(name, 0) + 1
    for name, count in seen.items():
        if count > 1:
            out.append(("警告", "“%s”在同一条注释里套了 %d 次 {{Item}}，只有第一次保留，之后写纯文字或 [[%s]]" % (name, count, name)))
    linked = set(items) | set(links)
    for term in dict.fromkeys(dic.scan(unmasked)):
        if term in lint_ok or term in linked:
            continue  # 已写进 lint_ok，或同一条注释里前面已经套过模板、做过链接
        if term in dic.tier_of and term not in dic.families:
            out.append(("警告", "“%s”是“%s”系列的一档：改动涉及整个系列时写 {{Item|%s|icon=%s}}，只涉及这一档时写 {{Item|%s}}"
                        % (term, dic.tier_of[term], dic.tier_of[term], term, term)))
        elif term in dic.families:
            first = dic.families[term][0] if dic.families[term] else "基础型号名"
            out.append(("警告", "“%s”是单方块机器系列的总称，应写 {{Item|%s|icon=%s}}" % (term, term, first)))
        else:
            out.append(("警告", "“%s”是本站页面名，没有链接：物品、方块、生物写 {{Item|%s}}，机制与主题页写 [[%s]]；确不该链时写入 lint_ok" % (term, term, term)))
    names = [p.strip() for p in pages.split(",") if p.strip()] if isinstance(pages, str) else list(pages or [])
    for name in names:
        if not dic.resolves(name):
            out.append(("警告", "涉及页面“%s”现在没有对应页面、重定向或系列档位：确认它是游戏内的准确名称，页面建好后才会显示；写错字则永远匹配不上" % name))
    for name in items:
        if name not in names and name not in lint_ok and dic.resolves(name) and not pages:
            out.append(("警告", "说明里的“%s”是本站已有页面，但涉及页面为空；改动直接涉及它时请列入涉及页面" % name))
    return [(key, level, message) for level, message in out]


ITEM_CALL = re.compile(r"\{\{\s*Item\s*\|[^{}]*\}\}")


def broken_icons(texts):
    """渲染所有 {{Item}} 调用，返回显示不出图标（出现 mw-broken-media）的调用文本集合。"""
    import wiki
    ensure_login()
    calls = sorted({m.group(0) for text in texts for m in ITEM_CALL.finditer(text)})
    broken = set()
    for start in range(0, len(calls), 40):
        batch = calls[start:start + 40]
        html = wiki._post({"action": "parse", "text": "\n\n".join(batch), "contentmodel": "wikitext", "prop": "text",
                           "format": "json", "title": "沙盒测试"})["parse"]["text"]["*"]
        paragraphs = re.findall(r"<p>(.*?)</p>", html, re.S)
        if len(paragraphs) != len(batch):
            raise SystemExit("渲染结果与调用数量对不上，无法判断图标")
        for call, paragraph in zip(batch, paragraphs):
            if "mw-broken-media" in paragraph:
                broken.add(call)
    return broken


def online_notes(repo):
    import wiki
    ensure_login()
    titles = []
    # Data 命名空间编号取自站点；这里用前缀查询，避免写死编号
    info = wiki._get({"action": "query", "meta": "siteinfo", "siprop": "namespaces", "format": "json"})
    data_ns = next(int(k) for k, v in info["query"]["namespaces"].items() if v.get("*") == "Data")
    params = {"action": "query", "list": "allpages", "apnamespace": data_ns, "apprefix": "History/Notes/" + (repo + "/" if repo else ""),
              "aplimit": 500, "format": "json"}
    while True:
        data = wiki._get(params)
        titles += [p["title"] for p in data["query"]["allpages"]]
        if "continue" not in data:
            break
        params.update(data["continue"])
    reader = hs.Wiki(None)
    for title in titles:
        shard_repo = title.split("/")[2]
        for row in reader.read_rows(title):
            number, status, _labels, _importance, pages, text, _merge = (row + [""] * 7)[:7]
            if status == "done" and text:
                yield "%s#%s" % (shard_repo, number), text, pages, set()


def decision_notes(path):
    decisions = json.load(open(path, encoding="utf-8"))
    for page, spec in decisions.get("pages", {}).items():
        for note in spec.get("notes", []):
            if note.get("text"):
                yield note["pr"], note["text"], note.get("pages", [page]) or [page], set(note.get("lint_ok", []))
    for note in decisions.get("notes", []):
        if note.get("text"):
            yield note["pr"], note["text"], note.get("pages", []), set(note.get("lint_ok", []))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--decisions", help="迁移决定文件")
    source.add_argument("--online", action="store_true", help="读取线上全部 Notes")
    parser.add_argument("--repo", help="与 --online 合用，只查一个仓库")
    parser.add_argument("--refresh", action="store_true", help="重新下载页面名清单")
    parser.add_argument("--icons", action="store_true", help="渲染 {{Item}}，检查显示不出图标的")
    args = parser.parse_args()
    stop = set()
    if os.path.exists(STOPLIST):
        stop = {line.strip() for line in open(STOPLIST, encoding="utf-8") if line.strip() and not line.startswith("#")}
    dic = Dictionary(load_dictionary(args.refresh), stop)
    notes = list(decision_notes(args.decisions) if args.decisions else online_notes(args.repo))
    broken = broken_icons([n[1] for n in notes]) if args.icons else set()
    total = errors = warnings = 0
    for key, text, pages, lint_ok in notes:
        for call in ITEM_CALL.findall(text):
            if call in broken:
                errors += 1
                print("%s\t错误\t%s 显示不出图标：名称不是游戏内的准确名称，或是系列总称而没有写 icon=；改用页面链接或纯文字，或补 icon=" % (key, call))
        total += 1
        for _key, level, message in lint_note(key, text, pages, lint_ok, dic):
            errors += level == "错误"
            warnings += level == "警告"
            print("%s\t%s\t%s" % (key, level, message))
    print("共检查 %d 条注释：错误 %d，警告 %d" % (total, errors, warnings))
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
