#!/bin/bash
# 阶段 C3 小检查（BOARD「阶段 C3 细化」）。仓库根目录下跑。
# 用法：run_c3.sh consist|smoke|dev|read
#   consist —— dirchk-b2-dev 上跑 M、种子 0、100 个回合（旧链），逐回合与 B-I2R2/dev 比，查一台相机这条路和被挡检验的改写；
#   smoke   —— c3-explore 种子 0 的 2 个回合，七个臂，只验证管线（结局不看）；
#   dev     —— c3-explore 100 × 3，七个臂，--audit；
#   read    —— c3_read.py。
set -u
cd "$(dirname "$0")/../../.."
D=reports/V9-DIRECTION-CHECK
PY=.venv/bin/python
M=full_gc_bc_at30_lk180_w15
ARMS=oracle,struct90m_lk180_w15,struct180m_lk180_w15,$M,${M}_c180,${M}_vpn,${M}_c180_vpn
G="--episodes-from c3-explore --gdir t11g-c1 --gcdir t11c1b-c1-confirm --vdir t11e1b --pdir a3b --bdir t11c1b-c1 --arms $ARMS"
case "${1:-}" in
consist)
    echo "consist_start $(date -u +%FT%TZ)"
    timeout 3600 $PY $D/T10/t11e2.py --out $D/C3/consist-b2dev --episodes-from b2-dev --gdir t11g-b --gcdir t11g3 --arms $M --seeds 0 --episodes 100 > $D/C3/consist-b2dev.stdout 2>&1
    echo "consist_exit=$? $(date -u +%FT%TZ)"
    $PY $D/C3/c3_read.py consist $D/C3/consist-b2dev $D/B-I2R2/dev
    echo "consist_ok=$?"
    ;;
smoke)
    echo "smoke_start $(date -u +%FT%TZ)"
    timeout 3600 $PY $D/T10/t11e2.py --out $D/C3/c3-smoke $G --seeds 0 --episodes 2 --audit > $D/C3/c3-smoke.stdout 2>&1
    echo "smoke_exit=$? $(date -u +%FT%TZ)"
    ;;
dev)
    echo "dev_start $(date -u +%FT%TZ)"
    timeout 10800 $PY $D/T10/t11e2.py --out $D/C3/c3 $G --seeds 0,1,2 --episodes 100 --audit > $D/C3/c3.stdout 2>&1
    echo "dev_exit=$? $(date -u +%FT%TZ)"
    ;;
read)
    $PY $D/C3/c3_read.py $D/C3/c3 > $D/C3/c3-read.stdout 2>&1
    echo "read_exit=$?"
    ;;
*)
    echo "模式是 consist、smoke、dev 或 read"; exit 2 ;;
esac
