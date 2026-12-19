# 更新历史任务的工具与数据

任务的目标、数据结构、写作规则与进度写在维基页面 [Project:历史重构](https://gtnh.huijiwiki.com/wiki/Project:历史重构)，接手前先读它。本目录只放接手时要用到的文件。

| 文件 | 用途 |
|---|---|
| `../scripts/history_sync.py` | 采集：把整合包版本的 PR、模组清单、模组变动写进维基的 `Data:History`。每天由 `history-sync.yml` 运行，也可在本地回填旧版本 |
| `../scripts/history_migrate.py` | 迁移：把条目页手写的 `章节-历史` 转成 PR 注释，见该脚本开头的说明 |
| `../scripts/history_lint.py` | 注释检查：漏链、系列总称、涉及页面、文风、图标；写完注释必须先跑，规范见维基页面 Project:历史重构 的“注释写作规范” |
| `lint-stoplist.txt` | 检查脚本不当作漏链候选的泛称 |
| `../examples/migrate-pilot.json` | 迁移决定文件的示例（基岩、工业电弧炉两页） |
| `todo-split.json` | 88 条待拆写的旧说明。旧版本页把多个 PR 合成一条，其中成员在 GitHub 上没有互相引用，需要逐个 PR 写说明 |
| `one-off/` | 一次性脚本，仅供参考：`build_data.py` 把 2.9.2、2.9.3 的旧版本页转成注释，`verify_links.py` 核对多 PR 条目的成员是否互相引用，`fetch_prs.py` 取 PR 信息。它们依赖早先的任务目录，不能直接重跑 |

## 本地运行采集脚本

脚本从环境变量读取机器人账号。在 PowerShell 中：

```powershell
$env:AUTHKEY = "…"
$env:BOT_USERNAME = "…"
$env:BOT_PASSWORD = "…"
python scripts/history_sync.py --versions 2.9.1
```

GitHub 令牌没有设置时，脚本调用 `gh auth token` 取用已登录的 GitHub CLI。先加 `--dry-run --out 目录` 看输出，再去掉它写入线上。`--dry-run` 把本地目录当作“线上已有内容”，所以它输出的 `Repos.tabx`、`ModEvents` 等合并型页面只含这一次的数据，不能直接上传。

回填一个版本约 6 到 10 分钟（8000 余个 PR 的版本更久），主要时间花在向 GitHub 取标签。一次只跑一个，不要并行，以免互相覆盖同一个分片。
