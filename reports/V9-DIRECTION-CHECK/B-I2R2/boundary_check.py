"""judge_b2 在门槛上的判法（复核 A43 备注 1 的修正）：纯 CPU、合成数据，不生成回合。

两边都有失败、成功数恰好差 45/900 时，mean(a) − mean(b) 的浮点减法约有一半落到 0.05 下面。改成按成功数算后：
  - 恰好在门槛上的都判过；
  - 少一个成功都判不过；
  - G1、G2 的比值同理；
  - G4 是连续值，不变。
用法（仓库根目录）：.venv/bin/python reports/V9-DIRECTION-CHECK/B-I2R2/boundary_check.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import judge_b2 as J  # noqa: E402

N_EP, SEEDS = 300, 3


def outcomes(k: int, seed: int) -> list[str]:
    """把 k 个成功按格序铺进 3 × 300：第 seed 个种子拿第 seed*300 起的那一段。"""
    flat = np.zeros(SEEDS * N_EP, bool)
    flat[:k] = True
    flat = flat.reshape(SEEDS, N_EP)[seed]
    return ["success" if x else "collision" for x in flat]


def results(counts: dict[str, int], ve: dict[str, float] | None = None) -> dict:
    ve = ve or {}
    runs = []
    for s in range(SEEDS):
        r = {"seed": s}
        for a in J.ARMS:
            o = outcomes(counts.get(a, 800), s)
            r[a] = {"outcomes": o, "success": o.count("success") / N_EP, "collision": o.count("collision") / N_EP,
                    "timeout": 0.0, "near_vel_err_median": ve.get(a, 0.2)}
        runs.append(r)
    return {"args": {"episodes_from": "b2-final"}, "runs": runs}


def main() -> int:
    bad = []
    n = 0
    J.N_BOOT = 100              # 只为加快枚举：门槛判法看点估计；G3、G5 的下界在这些情况下都远大于 0。最后一项用回 4000 次

    for cb in range(0, 856):                          # 两边都有失败（ca < 900）的全部情况，外加 ca = 900
        ca = cb + 45
        v = J.judge(results({J.MAIN: ca, J.DET: cb, "full_gc": cb}), "b2-final")
        n += 1
        for k in ("G3_detection_same_planner", "G5_repairs"):
            if v["gates"][k]["value"] < 0.05:
                bad.append((k, ca, cb, v["gates"][k]["value"]))
        if cb % 97 == 0:                               # 少一个成功就不到门槛
            w = J.judge(results({J.MAIN: ca - 1, J.DET: cb, "full_gc": cb}), "b2-final")
            for k in ("G3_detection_same_planner", "G5_repairs"):
                if w["gates"][k]["value"] >= 0.05 or w["gates"][k]["pass"]:
                    bad.append((k, "少一个", ca - 1, cb, w["gates"][k]["value"]))
    print(f"G3/G5：差恰好 45/900 的 {n} 种情况，点估计低于 0.05 的 {len(bad)} 种")
    m = 0
    for cs in range(1, 901):                          # G1：M/struct90m 恰好 0.85；G2：M_shift/M 恰好 0.95
        for key, th, num, den in (("G1_ratio_struct", 0.85, J.MAIN, J.ST), ("G2_ratio_shift", 0.95, J.SH, J.MAIN)):
            c = th * cs
            if abs(c - round(c)) > 1e-9 or round(c) > 900:
                continue
            c = int(round(c))
            cnt = {num: c, den: cs}
            if key == "G2_ratio_shift":
                cnt[J.ST] = 1
            v = J.judge(results(cnt), "b2-final")
            m += 1
            if not v["gates"][key]["pass"]:
                bad.append((key, c, cs, v["gates"][key]["value"]))
            if c > 0:
                cnt[num] = c - 1
                w = J.judge(results(cnt), "b2-final")
                if w["gates"][key]["pass"]:
                    bad.append((key, "少一个", c - 1, cs, w["gates"][key]["value"]))
    print(f"G1/G2：比值恰好在门槛上的 {m} 种情况，连同少一个成功的对照")
    v = J.judge(results({}, {J.MAIN: 0.75, J.DET: 1.0}), "b2-final")
    if not v["gates"]["G4_vel_ratio_same_planner"]["pass"]:
        bad.append(("G4", "0.75"))
    v = J.judge(results({}, {J.MAIN: float(np.nextafter(0.75, 1)), J.DET: 1.0}), "b2-final")
    if v["gates"]["G4_vel_ratio_same_planner"]["pass"]:
        bad.append(("G4", "0.75 + 1 ulp"))
    J.N_BOOT = 4000
    v = J.judge(results({J.MAIN: 800, J.DET: 800, "full_gc": 800}), "b2-final")
    if v["gates"]["G3_detection_same_planner"]["value"] != 0.0 or v["gates"]["G3_detection_same_planner"]["ci"][0] != 0.0:
        bad.append(("G3", "成功数相同时点估计与下界不是 0"))
    print("违规：", bad[:10] if bad else "无")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
