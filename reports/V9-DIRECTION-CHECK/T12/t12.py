"""T12（方向验证板，探索，不算证据）：稀有新机制的自驱与学习保护（方向 14）。

用 S6 二期摸底脚本 reports/V9-S6P2-DESIGN/tier1-explore/explore_p2f.py（I 轮设置：600 个候选世界，60 个大柱子带环，
诱饵 30 小 + 30 超大无环），在 3 个探索命名空间 s6x-t12-cand-r{0,1,2} 上各跑一个重复，臂 O+、R+、U+、Q+、W+、O−。
本脚本只负责拿共享锁、按重复调用摸底脚本、汇总并按判据计算。判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T12 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T12/t12.py --out reports/V9-DIRECTION-CHECK/T12/t12
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
LOCK = ROOT / "artifacts" / "locks" / "m0-worker.lock"
EXPLORE = ROOT / "reports" / "V9-S6P2-DESIGN" / "tier1-explore" / "explore_p2f.py"
ARMS = "O+,R+,U+,Q+,W+,O-"
D_A0 = 0.8189


def summarize(reps):
    last = {arm: [r["arms"][arm][-1] for r in reps] for arm in reps[0]["arms"]}
    H = {a: [x["H"] for x in v] for a, v in last.items()}
    DA = {a: [x["D_A"] for x in v] for a, v in last.items()}
    decoy = [float(np.mean([row["picks"]["tiny_world"] for row in r["arms"]["O+"][1:]])) for r in reps]
    gain_w = np.mean(H["W+"]) - np.mean(H["R+"])
    crit = {
        "O_minus_R_each": [o - r for o, r in zip(H["O+"], H["R+"])],
        "O_vs_half_W_gain": float(np.mean(H["O+"]) - np.mean(H["R+"]) - 0.5 * gain_w),
        "decoy_share_O": decoy,
        "O_minus_U": float(np.mean(H["O+"]) - np.mean(H["U+"])),
        "O_minus_Q": float(np.mean(H["O+"]) - np.mean(H["Q+"])),
        "DA_O_minus_start": float(np.mean(DA["O+"]) - D_A0),
        "DA_O_minus_Ominus": float(np.mean(DA["O+"]) - np.mean(DA["O-"])),
    }
    ok = (all(d >= 0.20 for d in crit["O_minus_R_each"]) and crit["O_vs_half_W_gain"] >= 0 and np.mean(decoy) <= 0.10
          and crit["O_minus_U"] >= -0.05 and crit["O_minus_Q"] >= -0.05 and crit["DA_O_minus_start"] >= -0.01
          and crit["DA_O_minus_Ominus"] >= 0.02)
    return {"H": H, "D_A": DA, "criteria": crit, "pass": bool(ok)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--reps", default="0,1,2")
    ap.add_argument("--arms", default=ARMS)
    ap.add_argument("--extra", nargs="*", default=[], help="传给摸底脚本的 per rounds steps lr（冒烟用）")
    ap.add_argument("--worlds", default="600,60,30,30", help="候选世界数、大柱子、小诱饵、超大诱饵")
    args = ap.parse_args()
    fh = open(LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    nw, nb, nt, nl = args.worlds.split(",")
    t0 = time.time()
    reps = []
    for r in args.reps.split(","):
        env = dict(os.environ, S6P2_NS=f"s6x-t12-cand-r{r}", S6P2_WORLDS=nw, S6P2_BIG=nb, S6P2_TINY=nt, S6P2_LARGE=nl)
        res_path = out / f"rep{r}.json"
        with open(out / f"rep{r}.log", "w") as lf:
            rc = subprocess.run([sys.executable, str(EXPLORE), str(res_path), args.arms, *args.extra],
                                cwd=EXPLORE.parent, env=env, stdout=lf, stderr=subprocess.STDOUT).returncode
        print(f"[rep {r}] exit {rc}，{time.time() - t0:.0f}s", flush=True)
        if rc != 0:
            return rc
        reps.append(json.loads(res_path.read_text()))
    summ = summarize(reps)
    (out / "results.json").write_text(json.dumps(summ, ensure_ascii=False, indent=1))
    print(json.dumps(summ, ensure_ascii=False), flush=True)
    print(f"[done] {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
