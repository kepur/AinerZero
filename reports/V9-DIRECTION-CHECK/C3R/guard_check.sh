#!/bin/bash
# 阶段 C3 登记段的守卫实测：每个用例都应在生成回合之前报错（不训练、不生成回合）。输出写进 guard_check.txt。
# 要拿 m0-worker 锁；锁忙时 t11e2 退出 75，这里照实记下。用法（仓库根目录）：bash reports/V9-DIRECTION-CHECK/C3R/guard_check.sh
set -u
cd "$(dirname "$0")/../../.."
D=reports/V9-DIRECTION-CHECK/C3R
O=$(mktemp -d)
echo '{}' > $O/x.json
M=full_gc_bc_at30_lk180_w15
ALL=oracle,struct90m_lk180_w15,struct180m_lk180_w15,$M,${M}_c180,${M}_vpn,${M}_c180_vpn
RD="--gdir t11g-c1 --gcdir t11c1b-c1-confirm --vdir t11e1b --pdir a3b --bdir t11c1b-c1"   # run_c3r.sh 带的读出
F="--episodes-from c3-final --seeds 0,1,2 --episodes 300"
{
  echo "# $(date -u +%FT%TZ) t11e2 $(shasum -a 256 reports/V9-DIRECTION-CHECK/T10/t11e2.py | cut -c1-12)"
  for c in "$F --arms $ALL" \
           "$F --arms $ALL --freeze $O/missing.json" \
           "$F --arms $ALL --freeze $O/x.json" \
           "$F --arms $ALL --freeze reports/V9-DIRECTION-CHECK/B-I2R2/FREEZE.json" \
           "$F --arms oracle,$M,${M}_c180,${M}_c180_vpn --freeze $O/x.json" \
           "$F --arms $ALL,$M --freeze $O/x.json" \
           "--episodes-from c3-final --seeds 0,1,2 --episodes 30 --arms $ALL --freeze $O/x.json" \
           "--episodes-from c3-final --seeds 0,1 --episodes 300 --arms $ALL --freeze $O/x.json" \
           "$F --arms $ALL --freeze $O/x.json --audit" \
           "$F --arms $ALL --freeze $O/x.json --skip-repro" \
           "$F --arms $ALL --freeze $O/x.json --trace-arms $M" \
           "$F --arms $ALL --freeze $O/x.json --subset $O/x.json" \
           "$F --arms $ALL --freeze $O/x.json --n-disks 12" \
           "$F --arms $ALL --freeze $O/x.json --samples 100" \
           "$F --arms $ALL --freeze $O/x.json --diagnostic-allow-unpassed-readout" \
           "$F --arms $ALL,full_gc --freeze $O/x.json" \
           "NORD $F --arms $ALL --freeze $O/x.json" \
           "GC $F --arms $ALL --freeze $O/x.json" \
           "--episodes-from b2-dev --arms ${M}_c180 --episodes 1" \
           "--episodes-from t11d2 --arms struct180m_lk180_w15 --episodes 1"; do
    R=$RD
    case "$c" in NORD*) R=""; c=${c#NORD };; GC*) R="--gdir t11g-c1 --gcdir t11g3 --vdir t11e1b --pdir a3b --bdir t11c1b-c1"; c=${c#GC };; esac
    echo "== $R $c"
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/t11e2.py --out $O/o $R $c 2>&1 | tail -1
    echo "exit ${PIPESTATUS[0]}；日志里的 [data] 行（生成过回合才有）：$(grep -c '^\[data\]' $O/o/log.txt 2> /dev/null)"
    rm -rf $O/o
  done
} > $D/guard_check.txt 2>&1
rm -rf "$O"
cat $D/guard_check.txt
