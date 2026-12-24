# GTNH-Huijiwiki-Actions

[GTNH 中文维基](https://gtnh.huijiwiki.com/)的定时任务与自动发布流程，运行在 GitHub Actions 上。脚本只使用 Python 标准库。

## 工作流

| 工作流 | 触发方式 | 执行内容 |
|---|---|---|
| [每日 Python 脚本](.github/workflows/daily-python.yml) | 每天 10:00（北京时间），或手动 | [`scripts/daily_task.py`](scripts/daily_task.py)：从 Paratranz 读取汉化项目的统计与议题，写入维基的 `Data:ParatranzStats.json` |
| [采集更新历史](.github/workflows/history-sync.yml) | 每天 11:00（北京时间），或手动 | [`scripts/history_sync.py`](scripts/history_sync.py)：把整合包版本的 PR、模组清单和模组变动写入 `Data:History`。手动运行时可指定版本 |
| [发布编辑技能到维基](.github/workflows/publish-skills.yml) | [GTNH-Huijiwiki-Editing](https://github.com/GTNH-Huijiwiki/GTNH-Huijiwiki-Editing) 推送后触发，或手动 | [`scripts/publish_skills.py`](scripts/publish_skills.py)：用 pandoc 把技能文档转成 wikitext，写入 `Project:编辑技能/` 下的页面 |

## 目录

| 路径 | 内容 |
|---|---|
| `scripts/` | 工作流调用的脚本，以及公用的 MediaWiki API 工具 [`wiki.py`](scripts/wiki.py) |
| `history/` | 更新历史任务的数据与一次性脚本，见 [history/README.md](history/README.md) |
| `examples/` | 历史迁移决定文件的示例 |
| `tests/` | 更新历史采集脚本的测试 |

## 配置

三个工作流都使用名为 `Wiki` 的 GitHub 环境，需要以下 Secrets：

| 名称 | 说明 |
|---|---|
| `WIKI_AUTHKEY` | 维基 API 的 Authkey |
| `BOT_USERNAME` | 机器人账号用户名 |
| `BOT_PASSWORD` | 机器人账号密码 |

发布技能还需要在 Editing 仓库配置用于触发本仓库的令牌，见该仓库 README 的“需要的配置”一节。

## 本地运行

脚本从环境变量读取账号。在 PowerShell 中：

```powershell
$env:AUTHKEY = "…"
$env:BOT_USERNAME = "…"
$env:BOT_PASSWORD = "…"
python scripts/history_sync.py --versions 2.9.2
```

不连维基、只看输出时，加 `--dry-run --out 目录`。发布技能可用 `python scripts/publish_skills.py <Editing 仓库目录> --dry-run` 预览，本机需要安装 pandoc。

运行测试（不访问网络）：

```powershell
python -m unittest discover -s tests
```

## 许可证

[MIT](LICENSE)
