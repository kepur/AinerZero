#!/bin/bash
# 阶段 C1-e 第 2c 步：新回合确认（BOARD「阶段 C1-e 第 2c 步」）。仓库根目录下跑，四段串行，各 300 × 3。
# 用法：run_c1i.sh smoke6|12old|12new|6old|6new|read
#   smoke6 —— c1-fix6 换新检测链只跑种子 0 的 1 个回合，验证管线和 T11d-2 复现（写到 C1/c1i-smoke6）；
#   12old / 12new —— dirchk-c1-fix（12 个盘）旧链（参照 + M）/ 新链（M）；
#   6old / 6new —— dirchk-c1-fix-n6（6 个盘）阶段 B 重做的读出 / 新链；read —— c1i_read.py。
set -u
cd "$(dirname "$0")/../../.."
D=reports/V9-DIRECTION-CHECK
PY=.venv/bin/python
M=full_gc_bc_at30_lk180_w15
REF=struct90m_lk180_w15
NEW="--gdir t11g-c1 --gcdir t11c1b-c1-confirm --bdir t11c1b-c1"
RUN="--seeds 0,1,2 --episodes 300 --audit"
go() {   # go <名字> <参数…>
    local name=$1; shift
    echo "${name}_start $(date -u +%FT%TZ)"
    timeout 10800 $PY $D/T10/t11e2.py --out $D/C1/c1i-$name "$@" > $D/C1/c1i-$name.stdout 2>&1
    echo "${name}_exit=$? $(date -u +%FT%TZ)"
}
case "${1:-}" in
smoke6) go smoke6 --episodes-from c1-fix6 $NEW --arms $M --seeds 0 --episodes 1 --audit ;;
12old)  go 12old --episodes-from c1-fix --n-disks 12 --gdir t11g-c1 --gcdir t11g-c1-confirm --arms $REF,$M $RUN ;;
12new)  go 12new --episodes-from c1-fix --n-disks 12 $NEW --arms $M $RUN ;;
6old)   go 6old --episodes-from c1-fix6 --gdir t11g-b --gcdir t11g3 --arms $M $RUN ;;
6new)   go 6new --episodes-from c1-fix6 $NEW --arms $M $RUN ;;
read)
    $PY $D/C1/c1i_read.py $D/C1/c1i-12old $D/C1/c1i-12new $D/C1/c1i-6old $D/C1/c1i-6new > $D/C1/c1i-read.stdout 2>&1
    echo "read_exit=$?" ;;
*)
    echo "模式是 smoke6、12old、12new、6old、6new 或 read"; exit 2 ;;
esac
