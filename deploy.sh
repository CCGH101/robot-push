#!/bin/bash
# robot-push 一键部署：把子目录项目同步到 ~/workspace/<项目名>/ 并安装其 systemd 服务。
#
# 为什么要同步一份到 ~/workspace/<项目名>/：
#   每个子项目的 systemd 模板都把 WorkingDirectory 写死为
#   /home/hatch/workspace/<项目名>（见各项目 systemd/*.service.template），
#   所以部署形态就是「一个项目一个独立目录」，本脚本负责把仓库里的
#   子目录搬到那个位置，再调用项目自己的 systemd/install.sh。
#
# 用法：
#   bash deploy.sh                     # 部署全部 Telegram 机器人项目
#   bash deploy.sh polymarket-monitor  # 只部署指定项目（可多个）
#   bash deploy.sh --list              # 列出可部署项目
#   bash deploy.sh --dry-run           # 只打印将要做什么，不动文件、不装服务
#   bash deploy.sh --sync-only         # 只同步代码，不安装/重启 systemd 服务
#
# 部署目标目录可用环境变量覆盖（默认 $HOME/workspace）：
#   ROBOT_PUSH_DEST=/srv/bots bash deploy.sh
#
# 说明：
#   - 共享模块 shared/common.py 会在同步后被 vendoring 到每个项目的
#     src/common.py（各项目 from .common import 它）；仓库里只存
#     shared/common.py 一份，src/common.py 是生成物、不进 git。
#   - 可部署项目 = 含 systemd/install.sh 的子目录（自动发现）。
#     github-radar 是 Muse Space 网页看板、没有 systemd 安装脚本，
#     会被自动跳过，不在本脚本的部署范围。
#   - 同步永不覆盖目标目录的 .env，也永不删除目标目录的文件：
#     运行状态（data/ 里的状态文件、logs.txt、数据库）都留在目标目录。
#   - 目标目录缺 .env 的项目会被跳过安装并给出提示：先照 .env.example
#     建好 .env 再重跑本脚本即可。
#   - 单个项目失败不会中断其余项目；结尾汇总，任一失败时退出码为 1。
set -u
cd "$(dirname "$0")"
ROOT="$(pwd)"
DEST_BASE="${ROBOT_PUSH_DEST:-$HOME/workspace}"

DRY_RUN=0
SYNC_ONLY=0
WANT_LIST=0
SELECTED=()

for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --sync-only) SYNC_ONLY=1 ;;
    --list) WANT_LIST=1 ;;
    -h|--help)
      sed -n '2,30p' "$0"
      exit 0
      ;;
    --*) echo "未知参数：$arg（见 --help）" >&2; exit 2 ;;
    *) SELECTED+=("$arg") ;;
  esac
done

# 自动发现可部署项目：含 systemd/install.sh 的一级子目录
ALL_PROJECTS=()
for d in */; do
  name="${d%/}"
  if [ -f "$name/systemd/install.sh" ]; then
    ALL_PROJECTS+=("$name")
  fi
done

if [ "$WANT_LIST" = "1" ]; then
  echo "可部署项目（目标：$DEST_BASE/<项目名>）："
  for p in "${ALL_PROJECTS[@]}"; do echo "  $p"; done
  exit 0
fi

# 决定本次部署哪些
PROJECTS=()
if [ "${#SELECTED[@]}" -gt 0 ]; then
  for want in "${SELECTED[@]}"; do
    found=0
    for p in "${ALL_PROJECTS[@]}"; do
      if [ "$p" = "$want" ]; then found=1; break; fi
    done
    if [ "$found" = "0" ]; then
      echo "错误：'$want' 不是可部署项目（没有 systemd/install.sh）。--list 查看可用项目。" >&2
      exit 2
    fi
    PROJECTS+=("$want")
  done
else
  PROJECTS=("${ALL_PROJECTS[@]}")
fi

if [ "${#PROJECTS[@]}" -eq 0 ]; then
  echo "没有发现可部署项目（当前目录对吗？）" >&2
  exit 1
fi

sync_project() {
  # $1=项目名 $2=源目录 $3=目标目录
  local name="$1" src_dir="$2" dest_dir="$3"
  mkdir -p "$dest_dir"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a \
      --exclude='.env' \
      --exclude='__pycache__/' \
      --exclude='*.pyc' \
      --exclude='logs.txt' \
      --exclude='systemd/*.service' \
      "$src_dir/" "$dest_dir/"
  else
    # 无 rsync 时的回退：逐文件复制，跳过同样的排除项；不删除目标文件
    ( cd "$src_dir" && find . -type f \
        ! -name '.env' ! -name '*.pyc' ! -name 'logs.txt' \
        ! -path './systemd/*.service' ! -path '*/__pycache__/*' -print0 ) |
    while IFS= read -r -d '' f; do
      mkdir -p "$dest_dir/$(dirname "$f")"
      cp -a "$src_dir/$f" "$dest_dir/$f"
    done
  fi
}

OK=()
SKIPPED=()
FAILED=()

echo "部署目标：$DEST_BASE/<项目名>"
[ "$DRY_RUN" = "1" ] && echo "（dry-run：只打印计划，不执行）"
echo

for name in "${PROJECTS[@]}"; do
  src_dir="$ROOT/$name"
  dest_dir="$DEST_BASE/$name"
  echo "== $name =="

  if [ "$DRY_RUN" = "1" ]; then
    echo "  将同步：$src_dir/ -> $dest_dir/"
    echo "  将写入：$dest_dir/src/common.py（共享模块 vendoring）"
    if [ "$SYNC_ONLY" = "1" ]; then
      echo "  将跳过安装：--sync-only"
      OK+=("$name")
    elif [ ! -f "$dest_dir/.env" ]; then
      echo "  将跳过安装：$dest_dir/.env 不存在"
      SKIPPED+=("$name")
    else
      echo "  将安装：bash $dest_dir/systemd/install.sh"
      OK+=("$name")
    fi
    continue
  fi

  if ! sync_project "$name" "$src_dir" "$dest_dir"; then
    echo "  同步失败"
    FAILED+=("$name")
    continue
  fi
  echo "  已同步 -> $dest_dir/"
  if [ -f "$ROOT/shared/common.py" ]; then
    cp "$ROOT/shared/common.py" "$dest_dir/src/common.py"
    echo "  已写入共享模块 -> $dest_dir/src/common.py"
  fi

  if [ "$SYNC_ONLY" = "1" ]; then
    OK+=("$name")
    continue
  fi

  if [ ! -f "$dest_dir/.env" ]; then
    # 把示例放到目标目录方便照着填（如果源项目自带 .env.example，
    # 上面的同步已经带过去了；没有的用根目录的共享模板补上）
    if [ ! -f "$dest_dir/.env.example" ] && [ -f "$ROOT/.env.example" ]; then
      cp "$ROOT/.env.example" "$dest_dir/.env.example"
    fi
    echo "  跳过安装：$dest_dir/.env 不存在"
    echo "    先建好它（格式见 $dest_dir/.env.example）："
    echo "      TELEGRAM_BOT_TOKEN="
    echo "      TELEGRAM_CHAT_ID="
    echo "    然后重跑：bash deploy.sh $name"
    SKIPPED+=("$name")
    continue
  fi

  if bash "$dest_dir/systemd/install.sh"; then
    echo "  安装完成"
    OK+=("$name")
  else
    echo "  安装失败（上面的输出有具体原因）"
    FAILED+=("$name")
  fi
done

echo
echo "===== 汇总 ====="
echo "成功：${#OK[@]} ${OK[*]:-}"
echo "跳过（缺 .env）：${#SKIPPED[@]} ${SKIPPED[*]:-}"
echo "失败：${#FAILED[@]} ${FAILED[*]:-}"

if [ "${#FAILED[@]}" -gt 0 ]; then
  exit 1
fi
exit 0
