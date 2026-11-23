"""修复 R1（方向验证板「修复 R1 细化」）的读数：从 t11e2 的 results.json 出发，按开跑前写定的读法拆
struct90m − full_gc 的差距。区间按回合整簇重抽样（三个种子的同一回合一起抽），4000 次，随机种子 0。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/r1_read.py --results reports/V9-DIRECTION-CHECK/T10/r1-gap/results.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

N_BOOT, BOOT_SEED = 4000, 0
SUBS = {"pose": "full_gc_tp", "det": "full_detstruct", "dyn": "full_gc_ms", "map": "full_gc_km"}
ALL = "full_detstruct_tp_ms_km_r7"


def mats(runs, arms):
    return {a: np.array([[o == "success" for o in r[a]["outcomes"]] for r in runs], float) for a in arms}


def diff_ci(m, a, b, n):
    rng = np.random.default_rng(BOOT_SEED)
    v = []
    for _ in range(N_BOOT):
        i = rng.integers(0, n, n)
        v.append(m[a][:, i].mean() - m[b][:, i].mean())
    lo, hi = np.percentile(v, [2.5, 97.5])
    return float(lo), float(hi)


def paired(m, a, b):
    return int(((m[a] == 1) & (m[b] == 0)).sum()), int(((m[a] == 0) & (m[b] == 1)).sum())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    runs = json.loads(args.results.read_text())["runs"]
    arms = ["struct90m", "full_gc", *SUBS.values(), ALL]
    m = mats(runs, arms)
    n = m["full_gc"].shape[1]
    s = {a: float(x.mean()) for a, x in m.items()}
    out = {"n_seeds": len(runs), "n_episodes": n, "success": s, "fail": {}, "shares": {}}
    for a in arms:
        out["fail"][a] = {k: float(np.mean([r[a][k] for r in runs])) for k in ("collision", "timeout")}
        if "blocked_per_ep" in runs[0][a]:
            out["fail"][a]["blocked_per_ep"] = float(np.mean([r[a]["blocked_per_ep"] for r in runs]))
    gap = s["struct90m"] - s["full_gc"]
    out["gap"] = {"value": gap, "ci": diff_ci(m, "struct90m", "full_gc", n), "paired": paired(m, "struct90m", "full_gc")}
    for k, a in SUBS.items():
        v = s[a] - s["full_gc"]
        ci = diff_ci(m, a, "full_gc", n)
        out["shares"][k] = {"arm": a, "value": v, "ci": ci, "paired": paired(m, a, "full_gc"),
                            "bottleneck": bool(v >= 0.5 * gap and ci[0] > 0)}
    res = s["struct90m"] - s[ALL]
    out["all"] = {"value": s[ALL] - s["full_gc"], "ci": diff_ci(m, ALL, "full_gc", n), "paired": paired(m, ALL, "full_gc"),
                  "struct_minus_all": res, "struct_minus_all_ci": diff_ci(m, "struct90m", ALL, n), "complete": bool(abs(res) <= 0.03)}
    bn = [k for k, x in out["shares"].items() if x["bottleneck"]]
    if gap < 0.03 and out["gap"]["ci"][0] <= 0:
        reading = "总差距在这批回合上复现不出（< 0.03 且区间含 0），报告用户再定"
    elif not out["all"]["complete"]:
        reading = "五项全换补不回 struct90m（差 > 0.03），差别没有列全，先找漏掉的那一处"
    elif bn:
        reading = "瓶颈：" + "、".join(bn) + "，下一步修这一项"
    else:
        reading = "没有一项到总差距的一半，但五项全换补得回来：是几项叠加，下一步做两两组合"
    out["reading"] = reading
    print(f"成功率：" + "，".join(f"{a} {x:.3f}" for a, x in s.items()))
    print(f"总差距 struct90m − full_gc = {gap:+.3f} [{out['gap']['ci'][0]:+.3f}, {out['gap']['ci'][1]:+.3f}]，配对 {out['gap']['paired']}")
    for k, x in out["shares"].items():
        print(f"  {k}（{x['arm']}）：{x['value']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]，配对 {x['paired']}"
              + ("　← 瓶颈" if x["bottleneck"] else ""))
    a = out["all"]
    print(f"  五项全换：{a['value']:+.3f} [{a['ci'][0]:+.3f}, {a['ci'][1]:+.3f}]；struct90m − 五项全换 = {a['struct_minus_all']:+.3f}"
          f" [{a['struct_minus_all_ci'][0]:+.3f}, {a['struct_minus_all_ci'][1]:+.3f}] → {'列全' if a['complete'] else '没列全'}")
    for k, x in out["fail"].items():
        print(f"  {k}：撞上 {x['collision']:.3f} 超时 {x['timeout']:.3f}" + (f" 被挡 {x['blocked_per_ep']:.2f}/回合" if "blocked_per_ep" in x else ""))
    print("读法 →", reading)
    if args.out:
        args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
