"""修复 R1-c（方向验证板「修复 R1-c 细化」）的读数：五项全换之后离 struct90m 还差的 0.022，拆成规划器与执行噪声两项。
四个 _eq 臂与 R1 的 struct90m 用同一条主随机数流（[种子, 回合, 12]），执行噪声另用 [种子, 回合, 15]。
区间按回合整簇重抽样（三个种子的同一回合一起抽），4000 次，随机种子 0。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/r1c_read.py --r1 reports/V9-DIRECTION-CHECK/T10/r1-gap/results.json \
        --r1c reports/V9-DIRECTION-CHECK/T10/r1c-rest/results.json --out reports/V9-DIRECTION-CHECK/T10/r1c-rest/reading.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

N_BOOT, BOOT_SEED = 4000, 0
A5 = "full_detstruct_tp_ms_km_r7"                         # R1 的五项全换臂
E0 = A5 + "_pl_nn_eq"                                      # 两项也换：应与 struct90m 逐回合相同
E1 = A5 + "_nn_eq"                                         # 规划器换回 t11a.plan
E2 = A5 + "_pl_eq"                                         # 执行噪声加回
E3 = A5 + "_eq"                                            # 两项都换回；与 A5 只差随机数流
ITEMS = {"planner": E1, "noise": E2, "both": E3}


def load(path, arms):
    runs = {r["seed"]: r for r in json.loads(Path(path).read_text())["runs"]}
    return runs, {a: np.array([[o == "success" for o in runs[s][a]["outcomes"]] for s in sorted(runs)], float) for a in arms}


def boot(f, m, n):
    rng = np.random.default_rng(BOOT_SEED)
    v = []
    for _ in range(N_BOOT):
        i = rng.integers(0, n, n)
        v.append(f({k: x[:, i] for k, x in m.items()}))
    lo, hi = np.percentile(v, [2.5, 97.5])
    return float(lo), float(hi)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--r1", type=Path, required=True)
    ap.add_argument("--r1c", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    r1, m1 = load(args.r1, ["struct90m", A5])
    r2, m2 = load(args.r1c, [E0, E1, E2, E3])
    if sorted(r1) != sorted(r2):
        raise RuntimeError("R1 与 R1-c 的种子不同")
    m = m1 | m2
    n = m["struct90m"].shape[1]
    if any(x.shape != m["struct90m"].shape for x in m.values()):
        raise RuntimeError("回合数不一致")
    same = {s: r2[s][E0]["outcomes"] == r1[s]["struct90m"]["outcomes"] for s in sorted(r1)}
    s = {a: float(x.mean()) for a, x in m.items()}
    resid = s["struct90m"] - s[A5]
    half = 0.5 * resid
    out = {"e0_equals_struct90m": same, "residual": resid, "half": half, "success": s, "items": {}, "fail": {}}
    for a in m:
        src = r1 if a in m1 else r2
        out["fail"][a] = {k: float(np.mean([src[q][a][k] for q in sorted(src)])) for k in ("collision", "timeout")}
    for k, a in ITEMS.items():
        v = s[E0] - s[a]
        ci = boot(lambda q, a=a: q[E0].mean() - q[a].mean(), m, n)
        w = int(((m[E0] == 1) & (m[a] == 0)).sum()); l_ = int(((m[E0] == 0) & (m[a] == 1)).sum())
        out["items"][k] = {"arm": a, "value": v, "ci": ci, "paired": [w, l_], "explains": bool(v >= half and ci[0] > 0)}
    out["e3_minus_a5"] = {"value": s[E3] - s[A5], "ci": boot(lambda q: q[E3].mean() - q[A5].mean(), m, n)}
    if not all(same.values()):
        reading = "两项也换的臂与 struct90m 不是逐回合相同：还有别处不同，先找，这次读数作废"
    else:
        hit = [k for k in ("planner", "noise") if out["items"][k]["explains"]]
        names = {"planner": "规划器（到达容差 0.15 对 0.4）", "noise": "执行噪声"}
        if hit:
            reading = "剩下的差距主要来自：" + "、".join(names[k] for k in hit)
        elif out["items"]["both"]["explains"]:
            reading = "单项都不到剩余的一半，两项合起来才到：叠加"
        else:
            reading = "两项合起来也不到剩余的一半：差别已列全，剩下的在这一档分辨不出，报告用户再定"
    out["reading"] = reading
    print("E0 与 struct90m 逐回合相同：" + "，".join(f"种子 {q} {'是' if v else '否'}" for q, v in same.items()))
    print(f"struct90m {s['struct90m']:.3f}，五项全换 {s[A5]:.3f}，剩余 {resid:+.3f}，一半 {half:.3f}")
    for k, x in out["items"].items():
        print(f"  {k}（E0 − {x['arm']}）：{x['value']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]，配对 {x['paired'][0]} 比 {x['paired'][1]}"
              + ("　← 解释剩余" if x["explains"] else ""))
    e = out["e3_minus_a5"]
    print(f"  E3 − 五项全换（只差随机数流）：{e['value']:+.3f} [{e['ci'][0]:+.3f}, {e['ci'][1]:+.3f}]")
    for a, x in out["fail"].items():
        print(f"  {a}：成功 {s[a]:.3f} 撞上 {x['collision']:.3f} 超时 {x['timeout']:.3f}")
    print("读法 →", reading)
    if args.out:
        args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
