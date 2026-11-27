#!/bin/bash
# 阶段 C1-e 修复的回路检查（BOARD「阶段 C1-e 修复」）。仓库根目录下跑。
# 用法：run_c1h.sh smoke —— 前 3 个回合 × 种子 0，只验证管线（写到 C1/c1h-smoke）；
#       run_c1h.sh dev   —— c1-diag 300 × 3，只跑 M（连通块换成 t11c1b-c1），与 C1-c 的 M 配对，再读数。
set -u
cd "$(dirname "$0")/../../.."
D=reports/V9-DIRECTION-CHECK
PY=.venv/bin/python
M=full_gc_bc_at30_lk180_w15
G="--n-disks 12 --gdir t11g-c1 --gcdir t11c1b-c1-confirm --bdir t11c1b-c1"
case "${1:-}" in
smoke)
    echo "smoke_start $(date -u +%FT%TZ)"
    timeout 3600 $PY $D/T10/t11e2.py --out $D/C1/c1h-smoke --episodes-from c1-diag $G --arms $M --seeds 0 --episodes 3 --audit > $D/C1/c1h-smoke.stdout 2>&1
    echo "smoke_exit=$? $(date -u +%FT%TZ)"
    ;;
dev)
    echo "dev_start $(date -u +%FT%TZ)"
    timeout 10800 $PY $D/T10/t11e2.py --out $D/C1/c1h-dev --episodes-from c1-diag $G --arms $M --seeds 0,1,2 --episodes 300 --audit > $D/C1/c1h-dev.stdout 2>&1
    echo "dev_exit=$? $(date -u +%FT%TZ)"
    $PY $D/C1/c1h_read.py $D/C1/c1c $D/C1/c1h-dev > $D/C1/c1h-dev-read.stdout 2>&1
    echo "read_exit=$?"
    ;;
*)
    echo "模式是 smoke 或 dev"; exit 2 ;;
esac
