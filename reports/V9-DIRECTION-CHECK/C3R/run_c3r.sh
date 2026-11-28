#!/bin/bash
# 阶段 C3 登记段的 final 运行（预登记 reports/V9-DIRECTION-CHECK/C3R/PREREG.md，冻结记录 FREEZE.json）。
# 守卫：
#   1. c3_freeze.py check：代码清单（传递闭包）、权重与结果文件、预登记稿、MLX 版本都要与冻结记录一致，否则不跑；
#      t11e2.py 在生成 final 回合之前还会再核对一次；
#   2. 输出目录已有 results.json 就不跑（不覆盖）；
#   3. Preview 在运行就不跑（会触发 GPU 复位）；
#   4. 总时长上限取 FREEZE.json 的 budget.cap_total_sec，超时就杀掉并记账；
#   5. m0-worker 锁忙（退出码 75）就等 30 秒重试，等待时间不计入预算。
# 用法：caffeinate -i -s bash reports/V9-DIRECTION-CHECK/C3R/run_c3r.sh
set -u
cd "$(dirname "$0")/../../.."
PY=${C3R_PY:-.venv/bin/python}
D=reports/V9-DIRECTION-CHECK/C3R
FREEZE=$D/FREEZE.json
OUT=$D/final
LEDGER=$D/ledger.txt
[ -f $FREEZE ] || { echo "没有冻结记录 $FREEZE"; exit 2; }
$PY $D/c3_freeze.py check --freeze $FREEZE || exit 1
if [ -f $OUT/results.json ]; then echo "$OUT 已有结果，不覆盖" | tee -a $LEDGER; exit 5; fi
if pgrep -x Preview > /dev/null; then echo "Preview 在运行，先关掉"; exit 3; fi
CAP=$($PY -c "import json; print(int(json.load(open('$FREEZE'))['budget']['cap_total_sec']))")
M=full_gc_bc_at30_lk180_w15
ARMS="oracle,struct90m_lk180_w15,struct180m_lk180_w15,$M,${M}_c180,${M}_vpn,${M}_c180_vpn"
RD="--gdir t11g-c1 --gcdir t11c1b-c1-confirm --vdir t11e1b --pdir a3b --bdir t11c1b-c1"
echo "$(date -u +%FT%TZ) 开始 final：臂 $ARMS，上限 ${CAP}s" | tee -a $LEDGER
while true; do
  start=$(date +%s)
  $PY reports/V9-DIRECTION-CHECK/T10/t11e2.py --out $OUT --arms $ARMS $RD --episodes-from c3-final --seeds 0,1,2 \
    --episodes 300 --freeze $FREEZE > $D/final.stdout 2>&1 &
  pid=$!
  killed=0
  while kill -0 $pid 2> /dev/null; do
    sleep 10
    if [ $(( $(date +%s) - start )) -gt $CAP ]; then pkill -TERM -P $pid 2> /dev/null; kill $pid; killed=1; break; fi
  done
  wait $pid; rc=$?
  el=$(( $(date +%s) - start ))
  if [ $rc -eq 75 ] && [ $killed -eq 0 ]; then echo "$(date -u +%FT%TZ) 锁忙，30 秒后重试" | tee -a $LEDGER; sleep 30; continue; fi
  echo "$(date -u +%FT%TZ) final exit=$rc 用时 ${el}s$([ $killed -eq 1 ] && echo '（超过上限，已停止）')" | tee -a $LEDGER
  break
done
[ $killed -eq 1 ] && exit 4
[ $rc -eq 0 ] || exit $rc
$PY $D/c3_freeze.py check --freeze $FREEZE | tee -a $LEDGER
$PY $D/judge_c3.py --results $OUT/results.json --expect c3-final --out $OUT/verdict.json | tee $OUT/judge.txt
