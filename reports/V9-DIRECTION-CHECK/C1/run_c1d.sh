#!/bin/bash
# 阶段 C1-d 第 1 步（BOARD「阶段 C1-d 细化」）：先核对，再正式跑，最后读数。仓库根目录下跑。
set -u
cd "$(dirname "$0")/../../.."
D=reports/V9-DIRECTION-CHECK
PY=.venv/bin/python
M=full_gc_bc_at30_lk180_w15
G="--n-disks 12 --gdir t11g-c1 --gcdir t11g-c1-confirm"
NEW=${M}_gp_tv,${M}_gp_ty,${M}_gp_tf
echo "check_start $(date -u +%FT%TZ)"
$PY $D/T10/t11e2.py --out $D/C1/c1d-check --episodes-from c1-diag $G --arms ${M}_gp,$NEW --seeds 0 --episodes 50 --audit > $D/C1/c1d-check.stdout 2>&1
echo "check_exit=$? $(date -u +%FT%TZ)"
$PY - <<PYEOF || exit 3
import json
a = json.load(open("$D/C1/c1c/results.json"))
b = json.load(open("$D/C1/c1d-check/results.json"))
ra = next(r for r in a["runs"] if r["seed"] == 0)["${M}_gp"]["outcomes"][:50]
rb = next(r for r in b["runs"] if r["seed"] == 0)["${M}_gp"]["outcomes"]
print("consist_same", ra == rb, len(rb))
for arm in "$NEW".split(","):
    assert arm in next(r for r in b["runs"] if r["seed"] == 0), arm
raise SystemExit(0 if ra == rb and len(rb) == 50 else 1)
PYEOF
echo "c1d_start $(date -u +%FT%TZ)"
timeout 14400 $PY $D/T10/t11e2.py --out $D/C1/c1d --episodes-from c1-diag $G --arms $NEW --seeds 0,1,2 --episodes 300 --audit > $D/C1/c1d.stdout 2>&1
echo "c1d_exit=$? $(date -u +%FT%TZ)"
$PY $D/C1/c1d_read.py $D/C1/c1c $D/C1/c1d > $D/C1/c1d-read.stdout 2>&1
echo "read_exit=$?"
