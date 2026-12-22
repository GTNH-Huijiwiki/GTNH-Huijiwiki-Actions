"""按模组版本标签判断一个 PR 最早进入哪个测试版。

官方测试版日志会漏列 PR，测试版清单里的模组版本号对应的 git 标签才是实际打进包里的内容。
做法：对每个仓库做只含提交历史的裸克隆（--filter=tree:0，体积小，不占 GitHub API 配额），
一个 PR 满足下列任一条即算包含在标签里：
  合并提交是标签的祖先；
  标签历史里有标题引用该编号的提交（“… (#N)”或“Merge pull request #N”，用于摘樱桃），且不早于 PR 开启时间。
"""
import datetime
import os
import re
import subprocess
import sys

OWNER = "GTNewHorizons"
TITLE_END = re.compile(r"\(#(\d+)\)\s*$")
TITLE_MERGE = re.compile(r"^Merge pull request #(\d+)(?:\s|$)")


def git(folder, *args):
    # 读不到的仓库（私有、已删除）直接失败，不弹出凭据提示
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", GIT_NO_LAZY_FETCH="1")
    out = subprocess.run(["git", *(["-C", folder] if folder else []), *args], capture_output=True, env=env,
                         encoding="utf-8", errors="replace", timeout=900)
    if out.returncode:
        raise RuntimeError(out.stderr.strip()[:200])
    return out.stdout


def clone(repo, root):
    """返回裸仓库目录；取不到时返回 None。同一次运行里重复使用。"""
    folder = os.path.join(root, repo + ".git")
    if not os.path.isdir(folder):
        try:
            git(None, "clone", "--quiet", "--bare", "--filter=tree:0",
                "https://github.com/%s/%s.git" % (OWNER, repo), folder)
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            print("克隆不了 %s，跳过标签判断：%s" % (repo, exc), file=sys.stderr)
            return None
    return folder


def resolve_tag(names, version):
    """清单里的版本号对应的标签名；清单与标签偶尔差一个 v 前缀。"""
    bare = version[1:] if version[:1] in ("v", "V") else version
    for candidate in (version, "v" + bare, bare):
        if candidate in names:
            return candidate
    return None


def epoch(stamp):
    return datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() if stamp else 0


def first_in_tags(folder, prs, builds):
    """prs：[{number, merge_sha, opened_at, merged_at}]；builds：按发布顺序的 [(测试版, 模组版本号, 发布时间或 None)]。

    返回 {编号: 最早包含它的测试版}。发布时间早于 PR 合并时间的测试版不算。
    """
    names = set(git(folder, "for-each-ref", "--format=%(refname:short)", "refs/tags").split())
    pending = {p["number"]: p for p in prs if p.get("merged_at")}
    found = {}
    for pre, build, released in builds:
        tag = resolve_tag(names, build)
        if not pending:
            break
        if not tag:
            print("%s 没有版本号 %s 对应的标签" % (os.path.basename(folder), build), file=sys.stderr)
            continue
        shas, titled = set(), {}
        for line in git(folder, "log", "refs/tags/" + tag, "--format=%H%x09%ct%x09%s").split("\n"):
            parts = line.split("\t", 2)
            if len(parts) < 3:
                continue
            shas.add(parts[0])
            for pattern in (TITLE_END, TITLE_MERGE):
                m = pattern.search(parts[2])
                if m:
                    number = int(m.group(1))
                    titled[number] = max(titled.get(number, 0), int(parts[1]))
        for number, p in list(pending.items()):
            if released and p["merged_at"] > released:
                continue
            opened = epoch(p.get("opened_at") or p["merged_at"])
            if p.get("merge_sha") in shas or titled.get(number, -1) >= opened:
                found[number] = pre
                del pending[number]
    return found
