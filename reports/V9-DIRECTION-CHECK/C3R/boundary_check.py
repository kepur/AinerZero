"""judge_c3 的核对：纯 CPU、合成数据与探索结果，不生成回合。

1. 门槛上的判法：四条门都按整数计数用有理数判。
   - G1 恰好 810 / 900 过，809 不过；
   - G2 H 恰好差 0.10 过，少一步不过（浮点减法在这里会落到 0.0999…）；
   - G3 恰好 −18 / 900 过，−19 不过；
   - G4 恰好 0.95 倍过，少一个不过。
2. G4 的区间下界确实进门：比值 ≥ 0.95，但下界 < 0.90 时判不过。
3. 在 C3 小检查的探索结果上（逐回合 H 计数按合计补齐，只为跑通代码），G1、G3、G4 的点值和区间与 C3/c3_read.py 一致。
用法（仓库根目录）：.venv/bin/python reports/V9-DIRECTION-CHECK/C3R/boundary_check.py
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import judge_c3 as J  # noqa: E402

N_EP, SEEDS = 300, 3
EXPL = json.loads((HERE.parent / "C3" / "c3" / "results.json").read_text())
EXPL_READ = json.loads((HERE.parent / "C3" / "c3" / "reading.json").read_text())


def outcomes(k: int, seed: int, n_ep: int = N_EP) -> list[str]:
    """把 k 个成功按格序铺进 3 × n_ep：第 seed 个种子拿第 seed*n_ep 起的那一段。"""
    flat = np.zeros(SEEDS * n_ep, bool)
    flat[:k] = True
    return ["success" if x else "collision" for x in flat.reshape(SEEDS, n_ep)[seed]]


def h_ep(aged: int, seed: int, near: int = 10) -> list[list[int]]:
    """每回合 near 步；aged 个被覆盖的步按格序铺开。"""
    flat = np.zeros(SEEDS * N_EP * near, int)
    flat[:aged] = 1
    per = flat.reshape(SEEDS, N_EP, near)[seed].sum(1)
    return [[near, int(x)] for x in per]


def results(counts: dict, aged: dict | None = None, layout=None) -> dict:
    aged = aged or {}
    a = {"episodes_from": "c3-final", "n_disks": "6", "arms": ",".join(J.ARMS), "freeze": "x.json"} | J.READOUT
    runs = []
    for s in range(SEEDS):
        er = next(r for r in EXPL["runs"] if r["seed"] == s)
        r = {"seed": s, "bnet_sha256": er["bnet_sha256"], "pnet_sha256": er["pnet_sha256"]}
        for x in J.ARMS:
            o = (layout or outcomes)(counts.get(x, 800), s)
            z = {"outcomes": o, "near_vel_err_median": 0.1, "coll_hit_tracked": [None] * N_EP, "by_age": {}}
            if x != "oracle":
                he = h_ep(aged.get(x, 4000), s)
                z |= {"h_ep": he, "near_n": sum(p[0] for p in he), "trk_aged_n": sum(p[1] for p in he)}
            r[x] = z
        runs.append(r)
    return {"args": a, "runs": runs}


def main() -> int:
    bad, n = [], 0
    J.N_BOOT = 200                    # 只为加快枚举：门槛判法看点估计；第 2 项与最后一项用回 4000 次
    if not J.judge(results({"oracle": 810}), "c3-final")["gates"]["G1_valid"]["pass"]:   # G1
        bad.append(("G1 恰好", 810))
    n += 1
    if J.judge(results({"oracle": 809}), "c3-final")["gates"]["G1_valid"]["pass"]:
        bad.append(("G1 少一个", 809))
    n += 1
    for base in (0, 1234, 4000, 8100):  # G2：H_MC − H_M 恰好 0.10（9000 步里差 900 步）
        v = J.judge(results({}, {J.M: base, J.MC: base + 900}), "c3-final"); n += 1
        w = J.judge(results({}, {J.M: base, J.MC: base + 899}), "c3-final"); n += 1
        if not v["gates"]["G2_k3_cover"]["pass"] or w["gates"]["G2_k3_cover"]["pass"]:
            bad.append(("G2", base, v["gates"]["G2_k3_cover"]["value"], w["gates"]["G2_k3_cover"]["value"]))
        if (base + 900) / 9000 - base / 9000 < 0.1:
            print(f"  （G2 浮点减法 {base + 900}/9000 − {base}/9000 = {(base + 900) / 9000 - base / 9000!r}，按有理数判过）")
    for cm in list(range(19, 900, 23)) + [899, 900]:   # G3：MC − M 恰好 −18 / 900（cm ≥ 19，少一个时成功数不为负）
        v = J.judge(results({J.M: cm, J.MC: cm - 18, J.MCV: cm - 18}), "c3-final"); n += 1
        w = J.judge(results({J.M: cm, J.MC: cm - 19, J.MCV: cm - 19}), "c3-final"); n += 1
        if not v["gates"]["G3_no_harm"]["pass"] or w["gates"]["G3_no_harm"]["pass"]:
            bad.append(("G3", cm, v["gates"]["G3_no_harm"]["value"], w["gates"]["G3_no_harm"]["value"]))
    for cmc in range(820, 901, 20):   # G4：MCV / MC 恰好 0.95；区间下界远高于 0.90
        cmcv = cmc * 95 // 100
        v = J.judge(results({J.M: cmc, J.MC: cmc, J.MCV: cmcv}), "c3-final"); n += 1
        w = J.judge(results({J.M: cmc, J.MC: cmc, J.MCV: cmcv - 1}), "c3-final"); n += 1
        if not v["gates"]["G4_pillars"]["pass"] or w["gates"]["G4_pillars"]["pass"]:
            bad.append(("G4", cmc, cmcv, v["gates"]["G4_pillars"], w["gates"]["G4_pillars"]["value"]))
    J.N_BOOT = 4000
    # 第 2 项：比值 0.95 以上、但 MCV 的失败全挤在少数回合上，使区间下界 < 0.90
    def clumped(k, seed, n_ep=N_EP):
        o = ["success"] * n_ep
        lose = 900 - k                 # 三个种子在同一批回合上一起失败
        for i in range(lose // 3):
            o[i] = "collision"
        if seed < lose % 3:
            o[lose // 3] = "collision"
        return o
    cmc, cmcv = 600, 576               # 比值 0.96；失败都在同一批 108 个回合上，区间宽
    rr = results({J.M: cmc, J.MC: cmc, J.MCV: cmcv})
    for s, r in enumerate(rr["runs"]):
        r[J.MCV]["outcomes"] = clumped(cmcv, s)
        r[J.MC]["outcomes"] = outcomes(cmc, s)
        r[J.M]["outcomes"] = outcomes(cmc, s)
    v = J.judge(rr, "c3-final"); n += 1
    g4 = v["gates"]["G4_pillars"]
    print(f"  第 2 项：比值 {g4['value']:.3f}，区间 [{g4['ci'][0]:.3f}, {g4['ci'][1]:.3f}] → {'过' if g4['pass'] else '不过'}")
    if not (g4["value"] >= 0.95 and g4["ci"][0] < 0.90 and not g4["pass"]):
        bad.append(("G4 下界", g4))
    # 第 3 项：探索结果
    ex = copy.deepcopy(EXPL)
    for r in ex["runs"]:
        for x in J.TRACKED:
            z = r[x]
            k = len(z["outcomes"])
            near = [z["near_n"] // k + (1 if i < z["near_n"] % k else 0) for i in range(k)]
            aged = [z["trk_aged_n"] // k + (1 if i < z["trk_aged_n"] % k else 0) for i in range(k)]
            z["h_ep"] = [[a_, min(b_, a_)] for a_, b_ in zip(near, aged)]
    v = J.judge(ex, "c3-explore"); n += 1
    d = EXPL_READ["diffs"]
    key3 = f"{J.MC} − {J.M}"
    checks = [("G1", v["gates"]["G1_valid"]["value"], EXPL_READ["arms"]["oracle"]["success"]),
              ("G2", v["gates"]["G2_k3_cover"]["value"], EXPL_READ["H"][J.MC] - EXPL_READ["H"][J.M]),
              ("G3", v["gates"]["G3_no_harm"]["value"], d[key3]["value"]),
              ("G3 区间下", v["gates"]["G3_no_harm"]["ci"][0], d[key3]["ci"][0]),
              ("G3 区间上", v["gates"]["G3_no_harm"]["ci"][1], d[key3]["ci"][1]),
              ("G4", v["gates"]["G4_pillars"]["value"], EXPL_READ["ratio_c4"]),
              ("MCV − MC", v["report"]["mcv_minus_mc"]["value"], d[f"{J.MCV} − {J.MC}"]["value"]),
              ("MCV − MC 区间下", v["report"]["mcv_minus_mc"]["ci"][0], d[f"{J.MCV} − {J.MC}"]["ci"][0])]
    for name, a_, b_ in checks:
        print(f"  探索：{name} judge_c3 {a_:+.4f}，c3_read {b_:+.4f}")
        if abs(a_ - b_) > 1e-9:
            bad.append(("探索不一致", name, a_, b_))
    if [v["gates"][k]["pass"] for k in v["gates"]] != [True] * 4 or v["gates"]["G3_no_harm"]["paired"] != [17, 6]:
        bad.append(("探索判定", {k: x["pass"] for k, x in v["gates"].items()}, v["gates"]["G3_no_harm"]["paired"]))
    g4 = v["gates"]["G4_pillars"]
    print(f"  探索：G4 比值 {g4['value']:.3f} 区间 [{g4['ci'][0]:.3f}, {g4['ci'][1]:.3f}]（100 个回合，只作试跑）")
    print(f"判了 {n} 种情况；{'都对' if not bad else '有错：' + repr(bad)}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
