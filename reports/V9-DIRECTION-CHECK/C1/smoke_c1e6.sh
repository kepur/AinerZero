#!/bin/bash
# 阶段 C1-d 第 2a 步第五轮冒烟（BOARD「阶段 C1-d 第 2a 步第五轮」）：离线 3 个回合 × 种子 0，回路 3 个回合 × 种子 0（M 与 M_fxw9bf）。只验证管线。
set -u
cd "$(dirname "$0")/../../.."
D=reports/V9-DIRECTION-CHECK
PY=.venv/bin/python
M=full_gc_bc_at30_lk180_w15
echo "smoke_start $(date -u +%FT%TZ)"
$PY $D/T10/t11e2.py --out $D/C1/c1e6-smoke --episodes-from c1-diag --n-disks 12 --gdir t11g-c1 --gcdir t11g-c1-confirm --arms $M --seeds 0 --episodes 3 \
    --stream --replay-variants base,w9b,w14b,w9,w9bh20,w9bf,w14bf,w9bfd50 > $D/C1/c1e6-smoke.stdout 2>&1
echo "c1e6_smoke_exit=$? $(date -u +%FT%TZ)"
$PY $D/T10/t11e2.py --out $D/C1/c1f6-smoke --episodes-from c1-diag --n-disks 12 --gdir t11g-c1 --gcdir t11g-c1-confirm --arms $M,${M}_fxw9bf --seeds 0 --episodes 3 \
    --audit > $D/C1/c1f6-smoke.stdout 2>&1
echo "c1f6_smoke_exit=$? $(date -u +%FT%TZ)"
