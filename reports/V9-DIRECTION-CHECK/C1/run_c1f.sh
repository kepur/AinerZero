#!/bin/bash
# 阶段 C1-d 第 2b、2c 步（BOARD「阶段 C1-d 第 2 步细化」）。仓库根目录下跑。
# 用法：run_c1f.sh dev <选项串>      —— 2b：c1-diag 300 × 3 只跑 M_fx<选项串>，与 C1-c 的 M 配对，再读数；
#                                       选项串可以用逗号分开几个（第三轮：X,l,Xl），每个各跑一个修法臂
#       run_c1f.sh confirm <选项串>  —— 2c：新回合 c1-fix（12 个盘：参照、M、M′）和 c1-fix6（6 个盘：M、M′），各 300 × 3，再读数
set -u
cd "$(dirname "$0")/../../.."
D=reports/V9-DIRECTION-CHECK
PY=.venv/bin/python
M=full_gc_bc_at30_lk180_w15
FX=${M}_fx$2
FXS=$(echo "$2" | sed "s/[^,][^,]*/${M}_fx&/g")
G="--n-disks 12 --gdir t11g-c1 --gcdir t11g-c1-confirm"
case "$1" in
dev)
    OUT=c1f-dev-$(echo "$2" | tr , -)
    N=$(echo "$2" | tr , '\n' | wc -l)
    echo "dev_start $FXS $(date -u +%FT%TZ)"
    TO=10800; [ "$N" -gt 1 ] && TO=$((6000 * N))       # 一个臂上限 3 小时；几个臂每个 100 分钟
    timeout $TO $PY $D/T10/t11e2.py --out $D/C1/$OUT --episodes-from c1-diag $G --arms $FXS --seeds 0,1,2 --episodes 300 --audit > $D/C1/$OUT.stdout 2>&1
    echo "dev_exit=$? $(date -u +%FT%TZ)"
    $PY $D/C1/c1f_read.py dev $D/C1/c1c $D/C1/$OUT > $D/C1/$OUT-read.stdout 2>&1
    echo "read_exit=$?"
    ;;
confirm)
    case "$2" in *,*) echo "confirm 只接一个选项串"; exit 2 ;; esac
    O12=c1f-fix-$2; O6=c1f-fix6-$2
    echo "fix12_start $FX $(date -u +%FT%TZ)"
    timeout 18000 $PY $D/T10/t11e2.py --out $D/C1/$O12 --episodes-from c1-fix $G --arms struct90m_lk180_w15,$M,$FX --seeds 0,1,2 --episodes 300 --audit \
        > $D/C1/$O12.stdout 2>&1
    echo "fix12_exit=$? $(date -u +%FT%TZ)"
    timeout 10800 $PY $D/T10/t11e2.py --out $D/C1/$O6 --episodes-from c1-fix6 --gdir t11g-b --gcdir t11g3 --arms $M,$FX --seeds 0,1,2 --episodes 300 --audit \
        > $D/C1/$O6.stdout 2>&1
    echo "fix6_exit=$? $(date -u +%FT%TZ)"
    $PY $D/C1/c1f_read.py confirm $D/C1/$O12 $D/C1/$O6 > $D/C1/$O12-read.stdout 2>&1
    echo "read_exit=$?"
    ;;
*)
    echo "模式是 dev 或 confirm"; exit 2 ;;
esac
