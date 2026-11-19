# robot-push — Telegram 机器人推送项目合集

8 个项目全部以子目录存放（项目清单见 [PROJECTS.md](PROJECTS.md)），根目录只放合集说明和一键部署脚本 `deploy.sh`。前 7 个是 Telegram 推送项目，共用同一个机器人 `@nora492bot`；第 8 个 `github-radar` 是 Muse Space 网页看板，不走 Telegram、也不在本脚本的部署范围。

## 一键部署

每个子项目的 systemd 模板都把工作目录写死为 `/home/hatch/workspace/<项目名>`，所以部署形态是「一个项目一个独立目录」：`deploy.sh` 负责把子目录同步到 `~/workspace/<项目名>/`，再调用项目自己的 `systemd/install.sh` 装服务。

```bash
bash deploy.sh                       # 部署全部 Telegram 机器人项目
bash deploy.sh polymarket-monitor    # 只部署指定项目（可多个）
bash deploy.sh --list                # 列出可部署项目
bash deploy.sh --dry-run             # 只看计划，不动文件、不装服务
bash deploy.sh --sync-only           # 只同步代码，不安装/重启服务
```

部署目标目录可用环境变量覆盖：`ROBOT_PUSH_DEST=/srv/bots bash deploy.sh`（默认 `$HOME/workspace`）。

### 部署前：每个项目一份 .env

凭据不进 git。每个项目在**部署目标目录**（`~/workspace/<项目名>/.env`）放自己的 `.env`，格式见根目录 `.env.example`：

```
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

首次运行 `deploy.sh` 时，缺 `.env` 的项目只会同步代码、跳过安装并打印提示；建好 `.env` 后重跑 `bash deploy.sh <项目名>` 即可。同步永不覆盖已有的 `.env`，也永不删除目标目录里的运行状态（`data/`、日志、数据库）。

### 共享代码（shared/common.py）

7 个机器人共用的小工具（`load_env` / `now_cst` / `log` / `meta_get` /
`meta_set` / `rows` / `fetch_log`，以及 breaking-alert、global-deal-hunter、
web3-radar 三家共用的 `send_telegram`）只存一份在 `shared/common.py`，
各项目以 `from .common import ...` 引用。部署时 `deploy.sh` 会自动把它
复制进每个项目的 `src/`；在仓库里本地跑自检前，先运行一次
`python3 tools/sync_shared.py` 生成同样的副本（副本已 gitignore，
不要直接改副本，改 `shared/common.py` 本体）。各项目特有的
`send_telegram` 变体和 `http_get` / `db_connect` 差异太大，保持各自实现，
不强行合并。

### 单个项目手动部署

不用一键脚本也可以：把某个子目录整个拷到 `~/workspace/<项目名>/`，在里面建好 `.env`，然后运行它自己的 `bash systemd/install.sh`。各项目的推送规则、数据源和频率见各自子目录的 `README.md` 与 [PROJECTS.md](PROJECTS.md)。
