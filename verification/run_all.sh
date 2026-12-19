#!/bin/bash
# 四插件协作重构的验证入口。
#
# 默认按「四个插件目录互为同级」解析（AstrBot 部署时的真实形态）；
# 也可用 COLLAB_REPOS=/path/a:/path/b:/path/c:/path/d 显式指定。
set -u

HERE="$(cd "$(dirname "$0")" && pwd)"

banner() {
    echo
    echo "=============================================================="
    echo "== $1"
    echo "=============================================================="
}

FAIL=0

banner "检查点 A：契约文件四仓一致 + 进程内单例收敛"
python3 "$HERE/check_contract.py" || FAIL=1

banner "检查点 B：无跨插件直接 import（只走显式接口）"
python3 "$HERE/check_storage_isolation.py" || FAIL=1

banner "检查点 C：跨插件注入去重 / 长度比 / 软依赖"
python3 "$HERE/check_injection_dedup.py" || FAIL=1

banner "检查点 D：情感上下文被记忆层感知"
python3 "$HERE/check_emotion_bridge.py" || FAIL=1

banner "检查点 E：AngelHeart 决策输入不偏移"
python3 "$HERE/check_decision_drift.py" || FAIL=1

banner "结果"
if [ $FAIL -eq 0 ]; then
    echo "全部通过"
else
    echo "存在失败"
fi
exit $FAIL

