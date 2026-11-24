"""修复 R5-b 诊断（方向验证板「修复 R5-b 细化」）的读数：full_gc_bc_at30 比 struct90m 多走的步数从哪来。
`dirchk-r3-eval` 里每种子随机 200 个回合（`T10/r5b-slow/subset_idx.json`），四个臂；只比四个臂都成功的回合的步数。
区间按（种子, 回合）重抽样，4000 次，随机种子 0。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/r5b_read.py --r4 reports/V9-DIRECTION-CHECK/T10/r4-confirm/results.json \
        --r5b reports/V9-DIRECTION-CHECK/T10/r5b-slow/results.json --out reports/V9-DIRECTION-CHECK/T10/r5b-slow/reading.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

N_BOOT, BOOT_SEED = 4000, 0
BC, GP, TT, ST = "full_gc_bc_at30", "full_gc_bc_at30_gp", "full_gc_bc_at30_tt", "struct90m"
ARMS = (BC, GP, TT, ST)
PARTS = {"ghost": (BC, GP, "重复或没有真盘的跟踪"), "state": (GP, TT, "跟踪的位置与速度不准"), "rest": (TT, ST, "其余（检测覆盖、跟踪区域、动力学、位姿）")}


def boot(x):
    rng = np.random.default_rng(BOOT_SEED)
    n = len(x)
    v = [x[rng.integers(0, n, n)].mean() for _ in range(N_BOOT)]
    lo, hi = np.percentile(v, [2.5, 97.5])
    return float(lo), float(hi)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--r4", type=Path, required=True)
    ap.add_argument("--r5b", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    r4 = {r["seed"]: r for r in json.loads(args.r4.read_text())["runs"]}
    d = json.loads(args.r5b.read_text())
    if d["args"]["episodes_from"] != "r3":
        raise RuntimeError("不是 dirchk-r3-eval")
    runs = {r["seed"]: r for r in d["runs"]}
    out = {"check": {}}
    ok = True
    for s, r in runs.items():                                # 核对：回放与 R4 确认段逐回合相同
        for a in (BC, ST):
            bad = sum(r[a]["outcomes"][k] != r4[s][a]["outcomes"][i] for k, i in enumerate(r["subset"]))
            out["check"][f"{s}/{a}"] = int(bad)
            ok &= bad == 0
    out["check_ok"] = bool(ok)
    res = {a: {o: sum(r[a]["outcomes"].count(o) for r in runs.values()) for o in ("success", "collision", "timeout")} for a in ARMS}
    out["outcomes"] = res
    steps = {a: [] for a in ARMS}                            # 四个臂都成功的回合
    for r in runs.values():
        for k in range(len(r["subset"])):
            if all(r[a]["outcomes"][k] == "success" for a in ARMS):
                for a in ARMS:
                    steps[a].append(r[a]["steps"][k])
    st = {a: np.array(x, float) for a, x in steps.items()}
    n = len(st[BC])
    out["n_common"] = n
    out["mean_steps"] = {a: float(x.mean()) for a, x in st.items()}
    gap = st[BC] - st[ST]
    out["gap"] = {"value": float(gap.mean()), "ci": boot(gap)}
    half = 0.5 * float(gap.mean())
    out["parts"] = {}
    for k, (a, b, name) in PARTS.items():
        x = st[a] - st[b]
        lo, hi = boot(x)
        out["parts"][k] = {"a": a, "b": b, "name": name, "value": float(x.mean()), "ci": [lo, hi],
                           "main": bool(float(x.mean()) >= half and lo > 0)}
    both = st[BC] - st[TT]
    lo, hi = boot(both)
    out["ghost_plus_state"] = {"value": float(both.mean()), "ci": [lo, hi], "main": bool(float(both.mean()) >= half and lo > 0)}
    out["audit"] = {a: [r[a].get("audit") for r in runs.values()] for a in (BC, ST)}
    p = out["parts"]
    if not ok:
        reading = "核对没过：回放与 R4 确认段不是逐回合相同；先找原因，这次读数作废"
    elif out["gap"]["ci"][0] <= 0:
        reading = "多走的步数在这批回合上分辨不出（区间含 0）：报告用户再定"
    elif p["ghost"]["main"]:
        reading = "重复或没有真盘的跟踪是主因：修复 R6 改跟踪的取舍规则，只用自己的观测，在新回合 `dirchk-r4-eval` 上确认"
    elif p["state"]["main"]:
        reading = "跟踪的位置与速度不准是主因：修复 R6 改跟踪状态的估计（或规划对预测误差的余量），在新回合上确认"
    elif p["rest"]["main"]:
        reading = "差在跟踪以外（检测覆盖、跟踪区域、动力学或位姿）：报告用户再定"
    elif out["ghost_plus_state"]["main"]:
        reading = "单项都不到一半，跟踪取舍加状态合起来才到：两项都修，先做取舍，在新回合上确认"
    else:
        reading = "单项和跟踪两项合起来都不到一半：报告用户再定"
    out["reading"] = reading
    print("核对（回放对 R4 确认段，不同的回合数）：" + "，".join(f"{k} {v}" for k, v in out["check"].items()))
    for a, x in res.items():
        print(f"  {a}：成功 {x['success']} 撞上 {x['collision']} 超时 {x['timeout']}")
    print(f"四臂都成功的回合 {n} 个；平均步数 " + "，".join(f"{a} {v:.1f}" for a, v in out["mean_steps"].items()))
    print(f"多走 {BC} − {ST} = {out['gap']['value']:+.2f} [{out['gap']['ci'][0]:+.2f}, {out['gap']['ci'][1]:+.2f}]，一半 {half:.2f}")
    for k, x in p.items():
        print(f"  {x['name']} {x['a']} − {x['b']} = {x['value']:+.2f} [{x['ci'][0]:+.2f}, {x['ci'][1]:+.2f}]" + ("　← 主因" if x["main"] else ""))
    g = out["ghost_plus_state"]
    print(f"  跟踪两项合起来 {BC} − {TT} = {g['value']:+.2f} [{g['ci'][0]:+.2f}, {g['ci'][1]:+.2f}]")
    for a, x in out["audit"].items():
        print(f"  每步跟踪核对 {a}：" + "；".join(", ".join(f"{k} {v:.2f}" for k, v in y.items()) for y in x if y))
    print("读法 →", reading)
    if args.out:
        args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
