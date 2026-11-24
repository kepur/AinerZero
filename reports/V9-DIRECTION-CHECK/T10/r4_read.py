"""修复 R4 确认段（方向验证板「修复 R4 细化」）的读数：新回合 `dirchk-r3-eval` 上，被挡检测加 R2 容差（full_gc_bc_at30）对 full_gc。
成立：回合整簇区间下界 > 0，且超时比 full_gc 多不超过 0.01。区间按回合整簇重抽样（三个种子的同一回合一起抽），4000 次，随机种子 0。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T10/r4_read.py --results reports/V9-DIRECTION-CHECK/T10/r4-confirm/results.json \
        --bd full_gc_bc_at30 --out reports/V9-DIRECTION-CHECK/T10/r4-confirm/reading.json
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import numpy as np

N_BOOT, BOOT_SEED = 4000, 0
BASE, AT, BK, REF = "full_gc", "full_gc_at30", "full_gc_bk_at30", "struct90m"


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
    ap.add_argument("--results", type=Path, required=True)
    ap.add_argument("--bd", required=True, help="主臂名：full_gc_bc_at30（冒烟 2 过了的余隙先验版）")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    if not re.fullmatch(r"full_gc_(bc|bd\d+)_at30", args.bd):
        raise RuntimeError("主臂名不对")
    d = json.loads(args.results.read_text())
    if d["args"]["episodes_from"] != "r3":
        raise RuntimeError("不是确认段的回合")
    BD = args.bd
    arms = (BD, BASE, AT, BK, REF)
    runs = sorted(d["runs"], key=lambda r: r["seed"])
    m = {a: np.array([[o == "success" for o in r[a]["outcomes"]] for r in runs], float) for a in arms}
    n = m[BASE].shape[1]
    if any(x.shape != m[BASE].shape for x in m.values()):
        raise RuntimeError("回合数不一致")
    s = {a: float(x.mean()) for a, x in m.items()}
    fail = {a: {k: float(np.mean([r[a][k] for r in runs])) for k in ("collision", "timeout")} for a in arms}

    def diff(a, b):
        w = int(((m[a] == 1) & (m[b] == 0)).sum()); l_ = int(((m[a] == 0) & (m[b] == 1)).sum())
        return {"a": a, "b": b, "value": s[a] - s[b], "ci": boot(lambda q: q[a].mean() - q[b].mean(), m, n), "paired": [w, l_],
                "timeout_delta": fail[a]["timeout"] - fail[b]["timeout"]}

    chk = {}                                                  # 核对：_bk 只在被挡那一步起作用
    for r in runs:
        u = [i for i, e in enumerate(r[BK]["ep_end"]) if e[3] == 0]
        chk[r["seed"]] = {"n_unblocked": len(u), "mismatch": [i for i in u if r[BK]["outcomes"][i] != r[AT]["outcomes"][i]]}
    ok_chk = not any(x["mismatch"] for x in chk.values())
    main_ = diff(BD, BASE)
    ok = bool(main_["ci"][0] > 0 and main_["timeout_delta"] <= 0.01)
    out = {"n_seeds": len(runs), "n_episodes": n, "success": s, "fail": fail, "check_bk_unblocked": chk, "main": main_,
           "pass": ok and ok_chk,
           "report": {"bd_vs_at30": diff(BD, AT), "bk_vs_at30": diff(BK, AT), "bk_vs_base": diff(BK, BASE),
                      "at30_vs_base": diff(AT, BASE), "gap": diff(REF, BASE), "ref_vs_bd": diff(REF, BD)},
           "per_seed": {a: [float(x) for x in m[a].mean(1)] for a in arms},
           "ratio_struct": {a: s[a] / s[REF] for a in (BD, BASE, AT, BK)},
           "bd": [r[BD].get("bd") for r in runs], "blocked_per_move": {a: [r[a].get("blocked_per_move") for r in runs] for a in (BASE, BD)},
           "pose_cal": {a: [r[a].get("pose_cal") for r in runs] for a in (BASE, AT, BD, BK)}}
    rb, ra = out["report"]["bd_vs_at30"]["value"], out["report"]["bk_vs_at30"]["value"]
    out["bd_share_of_ideal"] = rb / ra if ra > 0 else None
    eb = np.array([[e[3] for e in r[BASE]["ep_end"]] for r in runs])
    out["by_blocks"] = {lab: {"n": int(sel.sum()), **{a: (float(m[a][sel].mean()) if sel.any() else None) for a in arms}}
                        for lab, sel in (("0", eb == 0), ("1+", eb >= 1))}
    bk_ok = out["report"]["bk_vs_base"]["ci"][0] > 0
    if not ok_chk:
        reading = "核对没过：full_gc_bk_at30 没被挡的回合与 full_gc_at30 结局不同；先找原因，这次读数作废"
    elif ok:
        reading = "成立：被挡检测加容差在新回合上拿回了"
    elif bk_ok:
        reading = "不成立，但理想碰触感知在这批回合上成立：检测不够，改检测再确认"
    else:
        reading = "不成立，理想碰触感知在这批回合上也不成立：被挡的份额在新回合上没复现，报告用户再定"
    out["reading"] = reading
    fmt = lambda x: f"{x['value']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}]，配对 {x['paired'][0]} 比 {x['paired'][1]}，超时 {x['timeout_delta']:+.3f}"  # noqa: E731
    print("核对（full_gc_bk_at30 没被挡的回合对 full_gc_at30）：" + "，".join(
        f"种子 {q} {x['n_unblocked']} 个、不同 {len(x['mismatch'])}" for q, x in chk.items()))
    print(f"主读数 {BD} − {BASE}：{fmt(main_)}")
    for k, x in out["report"].items():
        print(f"  （只报告）{x['a']} − {x['b']}：{fmt(x)}")
    if out["bd_share_of_ideal"] is not None:
        print(f"  检测拿回理想碰触感知的 {out['bd_share_of_ideal']:.2f}")
    for lab, x in out["by_blocks"].items():
        if x["n"]:
            print(f"  full_gc 被挡 {lab} 次的回合（{x['n']}）：" + "，".join(f"{a} {x[a]:.3f}" for a in arms))
    print("各种子：" + "；".join(f"{a} " + " / ".join(f"{x:.3f}" for x in out["per_seed"][a]) for a in arms))
    for a in arms:
        print(f"  {a}：成功 {s[a]:.3f} 撞上 {fail[a]['collision']:.3f} 超时 {fail[a]['timeout']:.3f}")
    print("判定 →", reading)
    if args.out:
        args.out.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
