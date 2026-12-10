#!/bin/sh
# 生成 cordis.patch.yml(本机路径) 并安装 dsh-print-nest 插件 bundle。
# 用法: ./dsh/install.sh [profile名, 默认 web]
set -e
REPO=$(cd "$(dirname "$0")/.." && pwd)
PROFILE=${1:-web}
sed "s|__REPO_DIR__|$REPO|g" "$REPO/dsh/cordis.patch.yml.template" > "$REPO/dsh/cordis.patch.yml"
echo "generated: $REPO/dsh/cordis.patch.yml"
dsh plugin --profile "$PROFILE" add "$REPO/dsh"
echo "done: 重启 dsh / 新开会话后 print-nest 工具生效"