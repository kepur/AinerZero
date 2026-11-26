#!/bin/bash
# 阶段 C1-c：12 个盘一致性核对（c1-explore 主臂、种子 0，逐回合比 C1-b），冒烟（c1-diag 前 3 个回合，只查不崩），再跑诊断（上限 5 小时），出读数。
set -u
cd /Users/mac/AinerWorkFlow/AinerZero
D=reports/V9-DIRECTION-CHECK
PY=.venv/bin/python
M=full_gc_bc_at30_lk180_w15
G="--n-disks 12 --gdir t11g-c1 --gcdir t11g-c1-confirm"
ARMS=struct90m_lk180_w15,$M,${M}_gp,${M}_tt,full_detstruct_bc_at30_lk180_w15
# 第一次运行在冒烟崩了（守卫写在 wl 定义之前，_gp 一跑就崩，见 C1/c1c-smoke-crash1.stdout）；一致性核对已跑过、只挪了守卫，不重跑，只重比
if [ ! -f $D/C1/consist-c1b/results.json ]; then
  $PY $D/T10/t11e2.py --out $D/C1/consist-c1b --episodes-from c1-explore $G --arms $M --seeds 0 --episodes 100 > $D/C1/consist-c1b.stdout 2>&1
  echo "consist_exit=$?"
fi
$PY -I - <<PYEOF || exit 3
import json, sys
a = next(r for r in json.load(open("$D/C1/c1b/results.json"))["runs"] if r["seed"] == 0)
b = json.load(open("$D/C1/consist-c1b/results.json"))["runs"][0]
same = a["$M"]["outcomes"] == b["$M"]["outcomes"]
print("consist_same", same)
sys.exit(0 if same else 1)
PYEOF
$PY $D/T10/t11e2.py --out $D/C1/c1c-smoke --episodes-from c1-diag $G --arms $ARMS --seeds 0 --episodes 3 --audit > $D/C1/c1c-smoke.stdout 2>&1
echo "smoke_exit=$?"
[ -f $D/C1/c1c-smoke/results.json ] || exit 4
echo "c1c_start $(date -u +%FT%TZ)"
timeout 18000 $PY $D/T10/t11e2.py --out $D/C1/c1c --episodes-from c1-diag $G --arms $ARMS --seeds 0,1,2 --episodes 300 --audit > $D/C1/c1c.stdout 2>&1
echo "c1c_exit=$? $(date -u +%FT%TZ)"
$PY $D/C1/c1c_read.py $D/C1/c1c > $D/C1/c1c-read.stdout 2>&1
echo "read_exit=$?"
