#!/bin/bash
# 阶段 C1：6 个盘一致性核对（B2 dev 主臂、种子 0，逐回合比 B-I2R2/dev），一致才跑 C1-b 回路小检查（上限 3 小时），再出读数。
set -u
cd /Users/mac/AinerWorkFlow/AinerZero
D=reports/V9-DIRECTION-CHECK
PY=.venv/bin/python
M=full_gc_bc_at30_lk180_w15
$PY $D/T10/t11e2.py --out $D/C1/consist-b2dev --episodes-from b2-dev --arms $M --seeds 0 --gdir t11g-b > $D/C1/consist-b2dev.stdout 2>&1
echo "consist_exit=$?"
$PY -I - <<PYEOF || exit 3
import json, sys
a = next(r for r in json.load(open("$D/B-I2R2/dev/results.json"))["runs"] if r["seed"] == 0)
b = json.load(open("$D/C1/consist-b2dev/results.json"))["runs"][0]
same = a["$M"]["outcomes"] == b["$M"]["outcomes"] and b.get("repro_t11d2_full_first20") is True
print("consist_same", same, "repro", b.get("repro_t11d2_full_first20"))
sys.exit(0 if same else 1)
PYEOF
echo "c1b_start $(date -u +%FT%TZ)"
timeout 10800 $PY $D/T10/t11e2.py --out $D/C1/c1b --episodes-from c1-explore --n-disks 12 --gdir t11g-c1 --gcdir t11g-c1-confirm \
  --arms oracle,struct90m_lk180_w15,$M,${M}_prior,${M}_phys --episodes 100 > $D/C1/c1b.stdout 2>&1
echo "c1b_exit=$? $(date -u +%FT%TZ)"
$PY $D/C1/c1b_read.py $D/C1/c1b > $D/C1/c1b-read.stdout 2>&1
echo "read_exit=$?"
