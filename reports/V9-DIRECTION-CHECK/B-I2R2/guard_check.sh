#!/bin/bash
# 阶段 B 重做的守卫实测：每个用例都应在生成回合之前报错（不训练、不生成回合）。输出写进 guard_check.txt。
# 要拿 m0-worker 锁；锁忙时 t11e2 退出 75，这里照实记下。用法（仓库根目录）：bash reports/V9-DIRECTION-CHECK/B-I2R2/guard_check.sh
set -u
cd "$(dirname "$0")/../../.."
D=reports/V9-DIRECTION-CHECK/B-I2R2
O=$(mktemp -d)
G="--gdir t11g-b"   # run_b2.sh 带的读出目录；缺它或换掉的用例把 G 置空或另给
ALL=oracle,struct90m,struct90m_lk180_w15,full,full_gc,full_bc_at30_lk180_w15,full_gc_bc_at30_lk180_w15,full_gc_bc_at30_lk180_w15_shift,full_gc_bc_at30_lk180_w15_prior
{
  echo "# $(date -u +%FT%TZ) t11e2 $(shasum -a 256 reports/V9-DIRECTION-CHECK/T10/t11e2.py | cut -c1-12)"
  for c in "--episodes-from b2-final --arms full" \
           "--episodes-from b2-dev --arms full,full_gc_bc_at30_lk90" \
           "--episodes-from b2-dev --arms full,full --episodes 1" \
           "--episodes-from b2-dev --arms full --skip-repro" \
           "--episodes-from b2-dev --arms full --trace-arms full" \
           "--episodes-from b2-dev --arms full --audit" \
           "--episodes-from b2-dev --arms full --diagnostic-allow-unpassed-readout" \
           "--episodes-from b2-final --arms $ALL --episodes 300" \
           "--episodes-from b2-final --arms $ALL --episodes 30 --freeze $O/x.json" \
           "--episodes-from b2-final --arms $ALL --episodes 300 --seeds 0,1 --freeze $O/x.json" \
           "--episodes-from b2-final --arms $ALL --episodes 300 --freeze $O/missing.json" \
           "--episodes-from b2-dev --arms full --subset $O/subset.json" \
           "--episodes-from b2-dev --arms full --feat" \
           "--episodes-from b2-dev --arms full --gcdir t11g-b" \
           "--episodes-from b2-dev --arms full --vdir t11e1" \
           "--episodes-from b2-dev --arms full --pdir a3" \
           "--episodes-from b2-dev --arms full --samples 100" \
           "--episodes-from b2-dev --arms full --n-cal 5" \
           "NOGDIR --episodes-from b2-dev --arms full" \
           "NOGDIR --episodes-from b2-final --arms $ALL --episodes 300 --freeze $O/x.json"; do
    G="--gdir t11g-b"; case "$c" in NOGDIR*) G=""; c=${c#NOGDIR };; esac
    echo "== $G $c"
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/t11e2.py --out $O/o $G $c 2>&1 | tail -1
    echo "exit ${PIPESTATUS[0]}；日志里的 [data] 行（生成过回合才有）：$(grep -c '^\[data\]' $O/o/log.txt 2> /dev/null)"
    rm -rf $O/o
  done
} > $D/guard_check.txt 2>&1
rm -rf "$O"
cat $D/guard_check.txt
