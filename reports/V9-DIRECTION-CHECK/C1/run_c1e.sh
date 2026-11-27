#!/bin/bash
# 阶段 C1-d 第 2a 步（BOARD「阶段 C1-d 第 2 步细化」）：在 c1-diag 前 100 个回合 × 3 个种子上录 M 的检测流，同一进程里离线回放修法候选。
# 用法：run_c1e.sh [输出目录名，默认 c1e] [回放清单，默认 c1e_replay 的全部]；读数另跑 c1e_read.py。仓库根目录下跑。
set -u
cd "$(dirname "$0")/../../.."
D=reports/V9-DIRECTION-CHECK
PY=.venv/bin/python
M=full_gc_bc_at30_lk180_w15
G="--n-disks 12 --gdir t11g-c1 --gcdir t11g-c1-confirm"
OUT=${1:-c1e}
VAR=${2:-}
echo "c1e_start $OUT $(date -u +%FT%TZ)"
timeout 10800 $PY $D/T10/t11e2.py --out $D/C1/$OUT --episodes-from c1-diag $G --arms $M --seeds 0,1,2 --episodes 100 --stream \
    ${VAR:+--replay-variants $VAR} > $D/C1/$OUT.stdout 2>&1
echo "c1e_exit=$? $(date -u +%FT%TZ)"
