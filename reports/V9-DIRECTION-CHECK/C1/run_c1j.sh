#!/bin/bash
# 阶段 C1-b 新链重查（BOARD「阶段 C1-b 新链重查」）。仓库根目录下跑。
# 用法：run_c1j.sh smoke|dev|read
#   smoke —— 种子 0 的 2 个回合，五个臂，只验证管线（写到 C1/c1j-smoke，结局不看）；
#   dev   —— dirchk-c1-explore 100 × 3，五个臂，只换检测链，其余照 C1-b（写到 C1/c1j）；
#   read  —— c1b_read.py 原样读数，再 c1j_cmp.py 与 C1-b 并排。
set -u
cd "$(dirname "$0")/../../.."
D=reports/V9-DIRECTION-CHECK
PY=.venv/bin/python
M=full_gc_bc_at30_lk180_w15
ARMS=oracle,struct90m_lk180_w15,$M,${M}_prior,${M}_phys
G="--episodes-from c1-explore --n-disks 12 --gdir t11g-c1 --gcdir t11c1b-c1-confirm --bdir t11c1b-c1 --arms $ARMS"
case "${1:-}" in
smoke)
    echo "smoke_start $(date -u +%FT%TZ)"
    timeout 3600 $PY $D/T10/t11e2.py --out $D/C1/c1j-smoke $G --seeds 0 --episodes 2 > $D/C1/c1j-smoke.stdout 2>&1
    echo "smoke_exit=$? $(date -u +%FT%TZ)"
    ;;
dev)
    echo "dev_start $(date -u +%FT%TZ)"
    timeout 10800 $PY $D/T10/t11e2.py --out $D/C1/c1j $G --seeds 0,1,2 --episodes 100 > $D/C1/c1j.stdout 2>&1
    echo "dev_exit=$? $(date -u +%FT%TZ)"
    ;;
read)
    $PY $D/C1/c1b_read.py $D/C1/c1j > $D/C1/c1j-read.stdout 2>&1
    echo "read_exit=$?"
    $PY $D/C1/c1j_cmp.py $D/C1/c1b $D/C1/c1j > $D/C1/c1j-cmp.stdout 2>&1
    echo "cmp_exit=$?"
    ;;
*)
    echo "模式是 smoke、dev 或 read"; exit 2 ;;
esac
