"""阶段 C3 登记段（C3R）的判定：从 t11e2 的 results.json 出发，按预登记的四条门判定。只读文件，不跑模型。

门（三个种子、全部 final 回合合起来；M = full_gc_bc_at30_lk180_w15，MC = M_c180，MCV = M_c180_vpn）：
  G1 有效：oracle 成功数 / 总格数 ≥ 0.90；
  G2 K3：H(MC) − H(M) ≥ 0.10。H = 3 米内真盘步里、被已确认且年龄 ≥ 3 步的跟踪覆盖着的占比，三个种子的步数合起来算；
  G3 不伤成功率：(MC 成功数 − M 成功数) / 总格数 ≥ −0.02；
  G4 去结构化柱子：MCV 成功数 / MC 成功数 ≥ 0.95，且比值的 95% 区间下界 ≥ 0.90（用户 2026-11-28 定）。

点估计一律按整数计数用有理数（fractions.Fraction）算，恰好在门槛上按「≥」判过，不受浮点减法影响（同 B-I2R2 复核 A43 备注 1）。
区间：按回合整簇重抽样，三个种子跑的是同一批回合，同一回合在不同种子之间不独立。每次有放回地抽同样多的回合，
在抽中的回合 × 三个种子上重算统计量；4000 次，每个统计量各用一个新的随机数发生器（种子 0），95% 百分位区间。
只有 G4 的下界进门；其余区间、配对胜负只报告。配对胜负：同一种子、同一回合上，A 成功而 B 不成功算 A 胜。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/C3R/judge_c3.py --results <results.json> --expect c3-final --out <verdict.json>
--expect c3-explore 只用来在探索结果上试判定脚本（100 个回合），不算证据。
"""
from __future__ import annotations

import argparse
from fractions import Fraction
import json
from pathlib import Path

import numpy as np

N_BOOT, BOOT_SEED = 4000, 0
DC = Path(__file__).resolve().parents[1]
M = "full_gc_bc_at30_lk180_w15"
MC, MV, MCV = M + "_c180", M + "_vpn", M + "_c180_vpn"
REF90, REF180 = "struct90m_lk180_w15", "struct180m_lk180_w15"
ARMS = ("oracle", REF90, REF180, M, MC, MV, MCV)
TRACKED = ARMS[1:]                                          # 有跟踪器的臂（oracle 没有）
READOUT = {"gdir": "t11g-c1", "gcdir": "t11c1b-c1-confirm", "vdir": "t11e1b", "v4dir": "None", "pdir": "a3b", "bdir": "t11c1b-c1"}
EXPECT = {"c3-final": 300, "c3-explore": 100}                # 回合数；种子都是 0、1、2
T_VALID, T_K3, T_HARM, T_PIL, T_PIL_LO = Fraction(9, 10), Fraction(1, 10), Fraction(-2, 100), Fraction(95, 100), 0.90


def succ_matrix(runs, arm):
    """[种子, 回合] 的 0/1 成功矩阵。"""
    return np.array([[o == "success" for o in r[arm]["outcomes"]] for r in runs], float)


def h_matrix(runs, arm):
    """[种子, 回合, (3 米内真盘步, 其中被年龄 ≥ 3 步的跟踪覆盖的)]。"""
    return np.array([r[arm]["h_ep"] for r in runs], float)


def paired(runs, a, b):
    w = l = 0
    for r in runs:
        for x, y in zip(r[a]["outcomes"], r[b]["outcomes"], strict=True):
            w += x == "success" and y != "success"
            l += x != "success" and y == "success"
    return [w, l]


def boot(stat, mats, n_ep):
    rng = np.random.default_rng(BOOT_SEED)
    vals = []
    for _ in range(N_BOOT):
        idx = rng.integers(0, n_ep, n_ep)
        vals.append(stat({k: m[:, idx] for k, m in mats.items()}))
    lo, hi = np.percentile(vals, [2.5, 97.5])
    return [float(lo), float(hi)]


def h_of(m):
    return m[..., 1].sum() / max(m[..., 0].sum(), 1.0)


def check_inputs(res, expect):
    a, runs = res["args"], sorted(res["runs"], key=lambda r: r["seed"])
    n_want = EXPECT[expect]
    bad = []
    if a.get("episodes_from") != expect or str(a.get("n_disks")) != "6":
        bad.append(f"要 {expect}、6 个盘")
    if set(str(a.get("arms")).split(",")) != set(ARMS):
        bad.append("臂要是 " + ",".join(ARMS))
    if any(str(a.get(k)) != v for k, v in READOUT.items()):
        bad.append("读出目录不对")
    if [r["seed"] for r in runs] != [0, 1, 2]:
        bad.append("种子要是 0、1、2")
    if any(x not in r or len(r[x]["outcomes"]) != n_want for r in runs for x in ARMS):
        bad.append(f"每个种子每个臂要 {n_want} 个回合")
    if any(len(r[x].get("h_ep", [])) != n_want for r in runs for x in TRACKED if x in r):
        bad.append("缺逐回合的 H 计数")
    if expect == "c3-final" and str(a.get("freeze")) in ("None", ""):
        bad.append("final 要带 --freeze")
    breg = {r["seed"]: r["bnet_sha256"] for r in json.loads((DC / "T5" / "t11c1b-c1" / "results.json").read_text())["runs"]}
    preg = {r["seed"]: r["pnet_sha256"] for r in json.loads((DC / "T5" / "a3b" / "results.json").read_text())["runs"]}
    if any(r.get("bnet_sha256") != breg[r["seed"]] or r.get("pnet_sha256") != preg[r["seed"]] for r in runs):
        bad.append("连通块网络或柱子网络不是登记的")
    if bad:
        raise RuntimeError("；".join(bad))
    return runs, n_want


def judge(res: dict, expect: str) -> dict:
    runs, n_ep = check_inputs(res, expect)
    S = {x: succ_matrix(runs, x) for x in ARMS}
    Hm = {x: h_matrix(runs, x) for x in TRACKED}
    N = 3 * n_ep
    cnt = {x: int(S[x].sum()) for x in ARMS}
    hq = {x: Fraction(int(Hm[x][..., 1].sum()), max(int(Hm[x][..., 0].sum()), 1)) for x in TRACKED}
    for x in TRACKED:                                     # 逐回合计数要与臂的合计一致
        if (int(Hm[x][..., 0].sum()), int(Hm[x][..., 1].sum())) != (sum(r[x]["near_n"] for r in runs), sum(r[x]["trk_aged_n"] for r in runs)):
            raise RuntimeError(f"{x} 的逐回合 H 计数与合计不一致")

    def dsucc(a, b):
        return {"a": a, "b": b, "value": float(Fraction(cnt[a] - cnt[b], N)), "ci": boot(lambda m: m[a].mean() - m[b].mean(), S, n_ep),
                "paired": paired(runs, a, b)}
    g = {}
    g["G1_valid"] = {"value": float(Fraction(cnt["oracle"], N)), "threshold": float(T_VALID), "pass": Fraction(cnt["oracle"], N) >= T_VALID}
    k3 = hq[MC] - hq[M]
    g["G2_k3_cover"] = {"value": float(k3), "H_MC": float(hq[MC]), "H_M": float(hq[M]), "threshold": float(T_K3), "pass": k3 >= T_K3,
                        "ci": boot(lambda m: h_of(m[MC]) - h_of(m[M]), {MC: Hm[MC], M: Hm[M]}, n_ep)}
    harm = Fraction(cnt[MC] - cnt[M], N)
    g["G3_no_harm"] = dsucc(MC, M) | {"threshold": float(T_HARM), "pass": harm >= T_HARM}
    ratio = Fraction(cnt[MCV], max(cnt[MC], 1))
    ci4 = boot(lambda m: m[MCV].mean() / max(m[MC].mean(), 1e-12), S, n_ep)
    g["G4_pillars"] = {"value": float(ratio), "ci": ci4, "paired": paired(runs, MCV, MC), "threshold": float(T_PIL),
                       "threshold_ci_lo": T_PIL_LO, "pass": ratio >= T_PIL and ci4[0] >= T_PIL_LO}
    for x in g.values():
        x["pass"] = bool(x["pass"])
    v = {"expect": expect, "n_seeds": 3, "n_episodes": n_ep, "counts": cnt, "success": {x: cnt[x] / N for x in ARMS},
         "gates": g, "pass": all(x["pass"] for x in g.values()), "report": {},
         "repro_t11d2_full_first20": [r.get("repro_t11d2_full_first20") for r in runs]}
    rp = v["report"]
    for key, a, b in (("mcv_minus_mc", MCV, MC), ("mv_minus_m", MV, M), ("mcv_minus_m", MCV, M),
                      ("ref180_minus_ref90", REF180, REF90), ("mc_minus_ref180", MC, REF180), ("m_minus_ref90", M, REF90)):
        rp[key] = dsucc(a, b)
    rp["H"] = {x: {"value": float(hq[x]), "ci": boot(lambda m, x=x: h_of(m[x]), {x: Hm[x]}, n_ep)} for x in TRACKED}
    rp["H_ref180_minus_ref90"] = {"value": float(hq[REF180] - hq[REF90]),
                                  "ci": boot(lambda m: h_of(m[REF180]) - h_of(m[REF90]), {REF180: Hm[REF180], REF90: Hm[REF90]}, n_ep)}
    rp["over_oracle"] = {x: cnt[x] / max(cnt["oracle"], 1) for x in ARMS[1:]}
    rp["mc_over_ref180"] = cnt[MC] / max(cnt[REF180], 1)
    arm = {}
    for x in ARMS:
        oc = [o for r in runs for o in r[x]["outcomes"]]
        z = {"success": cnt[x], "collision": oc.count("collision"), "timeout": oc.count("timeout")}
        if x != "oracle":
            z["near_vel_err"] = float(np.mean([r[x]["near_vel_err_median"] for r in runs]))
            z["coll_untracked"] = int(sum(1 for r in runs for t in r[x]["coll_hit_tracked"] if t is False))
            ks = sorted({k for r in runs for k in r[x]["by_age"]})
            z["by_age_median"] = {k: float(np.mean([r[x]["by_age"][k]["median"] for r in runs if k in r[x]["by_age"]
                                                    and r[x]["by_age"][k]["median"] is not None])) for k in ks}
        for k in ("pose_err_mean", "pose_fix_per_ep", "look_frac", "lag_frac"):
            if all(k in r[x] for r in runs):
                z[k] = float(np.mean([r[x][k] for r in runs]))
        for k in ("seam", "map", "bd", "det_err"):
            if all(k in r[x] for r in runs):
                z[k] = [r[x][k] for r in runs]
        arm[x] = z
    rp["arms"] = arm
    return v


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", type=Path, required=True)
    ap.add_argument("--expect", choices=tuple(EXPECT), required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    v = judge(json.loads(args.results.read_text()), args.expect)
    args.out.write_text(json.dumps(v, ensure_ascii=False, indent=1))
    g = v["gates"]
    print(f"阶段 C3 登记段判定（{args.expect}，{v['n_episodes']} 个回合 × 3 个种子）")
    print(f"G1 有效 oracle {g['G1_valid']['value']:.3f} ≥ 0.90 → {'过' if g['G1_valid']['pass'] else '不过'}")
    x = g["G2_k3_cover"]
    print(f"G2 K3 H {x['H_MC']:.3f} − {x['H_M']:.3f} = {x['value']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}] ≥ +0.10 → {'过' if x['pass'] else '不过'}")
    x = g["G3_no_harm"]
    print(f"G3 不伤 {x['value']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}] 配对 {x['paired'][0]} 比 {x['paired'][1]} ≥ −0.02 → {'过' if x['pass'] else '不过'}")
    x = g["G4_pillars"]
    print(f"G4 柱子 {x['value']:.3f} [{x['ci'][0]:.3f}, {x['ci'][1]:.3f}] 配对 {x['paired'][0]} 比 {x['paired'][1]}；比值 ≥ 0.95 且下界 ≥ 0.90 → {'过' if x['pass'] else '不过'}")
    for k, x in v["report"].items():
        if isinstance(x, dict) and "paired" in x:
            print(f"[只报告] {k}: {x['value']:+.3f} [{x['ci'][0]:+.3f}, {x['ci'][1]:+.3f}] 配对 {x['paired'][0]} 比 {x['paired'][1]}")
    print("[只报告] H", {a: round(z["value"], 3) for a, z in v["report"]["H"].items()})
    print("成功数", v["counts"])
    print("复现（种子 0 抄写的 full 循环）", v["repro_t11d2_full_first20"])
    print("→", "四条都过" if v["pass"] else "有门不过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
