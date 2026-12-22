# 更新历史任务的工具与数据

任务的目标、数据结构、写作规则与进度写在维基页面 [Project:历史重构](https://gtnh.huijiwiki.com/wiki/Project:历史重构)，接手前先读它。本目录只放接手时要用到的文件。

| 文件 | 用途 |
|---|---|
| `../scripts/history_sync.py` | 采集：把整合包版本的 PR、模组清单、模组变动写进维基的 `Data:History`。每天由 `history-sync.yml` 运行，也可在本地回填旧版本 |
| `../scripts/history_tags.py` | 采集脚本调用：按测试版清单里的模组版本标签判断 PR 最早进入哪个测试版 |
| `../scripts/history_migrate.py` | 迁移：把条目页手写的 `章节-历史` 转成 PR 注释，见该脚本开头的说明 |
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

## 整行覆盖时保留的值

采集按整行覆盖 PR 表，下面两类值本次算不出时沿用线上值（`history_sync.py` 的 `keep_marks`）：

| 列 | 规则 |
|---|---|
| `shipped_in`、`shipped_by` | 线上有值就不清空。只有每日构建能认出主分支原 PR 随哪个正式版发布过，且只看当前系列 |
| `first_seen` | 与本行属于同一版本时取较早者。要改晚或清空只能手工改 |

## 首次出现的测试版

取测试版日志与模组标签两种依据里较早的一个。官方日志会漏列 PR，标签判断需要对有测试版的版本做只含提交历史的裸克隆（`git clone --bare --filter=tree:0`，不占 GitHub API 配额）；读不到的仓库略过。清单只有 2.8.4 起的版本还在官方仓库当前目录，更早的版本只能用日志。

## 测试

```powershell
python -m unittest discover -s tests
```

不访问网络；标签判断用本地临时仓库检验。

回填一个版本约 6 到 10 分钟（8000 余个 PR 的版本更久），主要时间花在向 GitHub 取标签。一次只跑一个，不要并行，以免互相覆盖同一个分片。
