#!/usr/bin/env python3
"""A47 非作者独立复算：从 C3R final/results.json 自己数四条门和只报告项。

不 import judge_c3、final_recheck、c3_read、c3_recheck、boundary_check、c1f_read、t11e2。
只读 JSON 与文本。冻结核对通过子进程调用 c3_freeze.py check（该命令会导入 t11e2 算哈希，不生成回合）。
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import re
import subprocess
from fractions import Fraction
from pathlib import Path

import numpy as np

ROOT = Path("/Users/mac/AinerWorkFlow/AinerZero")
C3R = ROOT / "reports/V9-DIRECTION-CHECK/C3R"
FINAL = C3R / "final"
HERE = Path(__file__).resolve().parent
EVID = HERE / "evidence"
PY = ROOT / ".venv/bin/python"

EXPECT_SHA = "7bba59e0845e0ffa09e4cb3b737914bb3b49ea82a5905575350991b30f91b8a0"
RESULT_SHA = {
    "verdict.json": "486cdc2135c89da22c2fafabf12eea0a506a4aa1d4ced1f9f5d21b7fea926329",
    "log.txt": "a39a2e4ae681f07ec09b545319831a01e1c274f2b8a963e580838b1fb194b13d",
    "judge.txt": "83b58cf59365b0f69c4dd87d250de735eefef7a841e1bcde227e681240315afe",
    "final-lid.txt": "5d9323a7e3d29c79de6f337d1dbefe2aeae0fb4264069f4a22639ae2a61ea9f7",
}
FREEZE_COMMIT = "7890991c"
REVIEW_COMMIT = "1caeac51"
N_BOOT = 4000
N_EP_WANT = 300
N_CELL = 900
M = "full_gc_bc_at30_lk180_w15"
MC, MV, MCV = M + "_c180", M + "_vpn", M + "_c180_vpn"
R90, R180 = "struct90m_lk180_w15", "struct180m_lk180_w15"
ARMS = ("oracle", R90, R180, M, MC, MV, MCV)
TRACKED = ARMS[1:]
T_VALID, T_K3, T_HARM = Fraction(9, 10), Fraction(1, 10), Fraction(-2, 100)
T_PIL, T_PIL_LO = Fraction(95, 100), 0.90


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fmt3(x: float, sign: bool = False) -> str:
    return f"{x:+.3f}" if sign else f"{x:.3f}"


def nearest_rank(vals, n):
    """自己的百分位：最近秩，下端 ceil(0.025*n)-1，上端 ceil(0.975*n)-1。"""
    s = sorted(vals)
    lo = s[math.ceil(0.025 * n) - 1]
    hi = s[math.ceil(0.975 * n) - 1]
    return lo, hi


def author_pct(vals, n):
    """作者复算的百分位：升序后下标 int(0.025*n) 与 int(0.975*n)-1。"""
    s = sorted(vals)
    return s[int(0.025 * n)], s[int(0.975 * n) - 1]


def main() -> int:
    EVID.mkdir(parents=True, exist_ok=True)
    print("NUMPY_VERSION", np.__version__)
    src = Path(__file__).read_text(encoding="utf-8")
    import_lines = [ln.strip() for ln in src.splitlines() if ln.startswith("import ") or ln.startswith("from ")]
    print("IMPORT_LINES", import_lines)
    banned = ("judge_c3", "final_recheck", "c3_read", "c3_recheck", "boundary_check", "c1f_read", "t11e2")
    print("IMPORT_BANNED", any(b in ln for ln in import_lines for b in banned))

    res_path = FINAL / "results.json"
    digest = sha256(res_path)
    print("SHA256_RESULTS", digest)
    print("SHA256_MATCH", digest == EXPECT_SHA)
    for name, exp in RESULT_SHA.items():
        path = (C3R / name) if name == "final-lid.txt" else (FINAL / name)
        got = sha256(path)
        print(f"SHA256_{name}", got)
        print(f"SHA256_{name}_MATCH", got == exp)

    res = json.loads(res_path.read_text(encoding="utf-8"))
    ver = json.loads((FINAL / "verdict.json").read_text(encoding="utf-8"))
    a = res["args"]
    runs = sorted(res["runs"], key=lambda r: r["seed"])
    print("ARGS_episodes_from", a.get("episodes_from"))
    print("ARGS_n_disks", a.get("n_disks"))
    print("ARGS_seeds", a.get("seeds"))
    print("ARGS_episodes", a.get("episodes"))
    print("ARGS_freeze", a.get("freeze"))
    print("ARGS_gdir", a.get("gdir"))
    print("ARGS_gcdir", a.get("gcdir"))
    print("ARGS_vdir", a.get("vdir"))
    print("ARGS_pdir", a.get("pdir"))
    print("ARGS_bdir", a.get("bdir"))
    print("ARGS_v4dir", a.get("v4dir"))
    print("ARGS_samples", a.get("samples"))
    print("ARGS_steps", a.get("steps"))
    print("ARGS_n_train_self", a.get("n_train_self"))
    print("ARGS_n_cal", a.get("n_cal"))
    print("ARGS_arms", a.get("arms"))
    want = {
        "episodes_from": "c3-final",
        "n_disks": 6,
        "seeds": "0,1,2",
        "episodes": 300,
        "freeze": "reports/V9-DIRECTION-CHECK/C3R/FREEZE.json",
        "gdir": "t11g-c1",
        "gcdir": "t11c1b-c1-confirm",
        "vdir": "t11e1b",
        "pdir": "a3b",
        "bdir": "t11c1b-c1",
        "samples": 20000,
        "steps": 1500,
        "n_train_self": 400,
        "n_cal": 20,
    }
    arms_ok = set(str(a.get("arms")).split(",")) == set(ARMS)
    args_type_ok = all(a.get(k) == v for k, v in want.items()) and arms_ok
    args_value_ok = all(str(a.get(k)) == str(v) for k, v in want.items()) and arms_ok
    print("ARGS_STRICT_TYPE_MATCH", args_type_ok)
    print("ARGS_VALUE_MATCH", args_value_ok)
    print("ARGS_JSON_TYPES", {k: type(a.get(k)).__name__ for k in want})
    print("SEEDS", [r["seed"] for r in runs])
    print("SEEDS_MATCH", [r["seed"] for r in runs] == [0, 1, 2])

    breg = {r["seed"]: r["bnet_sha256"] for r in json.loads((ROOT / "reports/V9-DIRECTION-CHECK/T5/t11c1b-c1/results.json").read_text())["runs"]}
    preg = {r["seed"]: r["pnet_sha256"] for r in json.loads((ROOT / "reports/V9-DIRECTION-CHECK/T5/a3b/results.json").read_text())["runs"]}
    for r in runs:
        print(f"BNET_s{r['seed']}", r.get("bnet_sha256"))
        print(f"BNET_REG_s{r['seed']}", breg[r["seed"]])
        print(f"PNET_s{r['seed']}", r.get("pnet_sha256"))
        print(f"PNET_REG_s{r['seed']}", preg[r["seed"]])
        print(f"NET_MATCH_s{r['seed']}", r.get("bnet_sha256") == breg[r["seed"]] and r.get("pnet_sha256") == preg[r["seed"]])
    print("NET_MATCH", all(r.get("bnet_sha256") == breg[r["seed"]] and r.get("pnet_sha256") == preg[r["seed"]] for r in runs))

    lens = {x: [len(r[x]["outcomes"]) for r in runs] for x in ARMS}
    print("ARM_LEN", {k: v for k, v in lens.items()})
    print("ARM_LEN_300", all(v == [300, 300, 300] for v in lens.values()))

    S = {}
    counts = {}
    outcomes = {}
    for x in ARMS:
        mat = np.array([[1.0 if o == "success" else 0.0 for o in r[x]["outcomes"]] for r in runs], dtype=np.float64)
        S[x] = mat
        counts[x] = int(mat.sum())
        oc = [o for r in runs for o in r[x]["outcomes"]]
        outcomes[x] = oc
        labels = sorted(set(oc))
        print(f"COUNT_{x}", counts[x])
        print(f"COLL_{x}", oc.count("collision"))
        print(f"TIMEOUT_{x}", oc.count("timeout"))
        print(f"LABELS_{x}", labels)
        print(f"SUM3_{x}", oc.count("success") + oc.count("collision") + oc.count("timeout"))
        stored = [r[x]["success"] for r in runs]
        got_rates = [sum(o == "success" for o in r[x]["outcomes"]) / N_EP_WANT for r in runs]
        print(f"STORED_RATE_MATCH_{x}", stored == got_rates or all(abs(u - v) < 1e-12 for u, v in zip(stored, got_rates)))

    Hm = {}
    hq = {}
    h_num = {}
    h_den = {}
    for x in TRACKED:
        he = np.array([r[x]["h_ep"] for r in runs], dtype=np.float64)
        Hm[x] = he
        num = int(he[..., 1].sum())
        den = int(he[..., 0].sum())
        h_num[x], h_den[x] = num, den
        near = sum(r[x]["near_n"] for r in runs)
        aged = sum(r[x]["trk_aged_n"] for r in runs)
        hq[x] = Fraction(num, den)
        # h_ep 第 0 列是 3 米内真盘步，第 1 列是年龄 ≥ 3 的覆盖步
        print(f"H_SUM_{x}", "cover", num, "near", den)
        print(f"H_NEAR_AGED_{x}", "near_n", near, "trk_aged_n", aged)
        print(f"H_EP_SUM_MATCH_{x}", den == near and num == aged)
        print(f"H_VALUE_{x}", float(hq[x]))
        alt = sum(r[x]["cover3"] * (1.0 - r[x]["by_age"]["0-2"]["frac"]) * r[x]["near_n"] for r in runs) / den
        print(f"H_ALT_{x}", alt)
        print(f"H_ALT_4DP_{x}", f"{alt:.4f}", f"{float(hq[x]):.4f}", f"{alt:.4f}" == f"{float(hq[x]):.4f}")
        print(f"MIN_NEAR_EP_{x}", int(he[..., 0].min()))

    print("H_EP_SUM_MATCH", all(
        h_den[x] == sum(r[x]["near_n"] for r in runs) and h_num[x] == sum(r[x]["trk_aged_n"] for r in runs)
        for x in TRACKED))

    g1 = Fraction(counts["oracle"], N_CELL)
    g2 = hq[MC] - hq[M]
    g3 = Fraction(counts[MC] - counts[M], N_CELL)
    g4 = Fraction(counts[MCV], counts[MC])
    print("G1_FRACTION", f"{g1.numerator}/{g1.denominator}", float(g1))
    print("G2_FRACTION", f"{g2.numerator}/{g2.denominator}", float(g2))
    print("G2_H_MC", float(hq[MC]), "G2_H_M", float(hq[M]))
    print("G3_FRACTION", f"{g3.numerator}/{g3.denominator}", float(g3), "DIFF_COUNT", counts[MC] - counts[M])
    print("G4_FRACTION", f"{g4.numerator}/{g4.denominator}", float(g4))
    print("G1_PASS", g1 >= T_VALID)
    print("G2_PASS_POINT", g2 >= T_K3)
    print("G3_PASS_POINT", g3 >= T_HARM)
    print("G4_PASS_POINT", g4 >= T_PIL)

    def dmean(p, q, idx):
        return float(S[p][:, idx].mean() - S[q][:, idx].mean())

    def h_of(arm, idx):
        m = Hm[arm][:, idx]
        return float(m[..., 1].sum() / max(m[..., 0].sum(), 1.0))

    def ratio_mean(idx):
        return float(S[MCV][:, idx].mean() / max(S[MC][:, idx].mean(), 1e-12))

    def boot(stat):
        rng = np.random.default_rng(0)
        vals = np.empty(N_BOOT, dtype=np.float64)
        for i in range(N_BOOT):
            idx = rng.integers(0, N_EP_WANT, N_EP_WANT)
            vals[i] = stat(idx)
        lo, hi = np.percentile(vals, [2.5, 97.5])
        return [float(lo), float(hi)]

    ci_g2 = boot(lambda idx: h_of(MC, idx) - h_of(M, idx))
    ci_g3 = boot(lambda idx: dmean(MC, M, idx))
    ci_g4 = boot(ratio_mean)
    print("CI_G2", ci_g2)
    print("CI_G3", ci_g3)
    print("CI_G4", ci_g4)
    print("G4_PASS", bool(g4 >= T_PIL and ci_g4[0] >= T_PIL_LO))
    print("G4_CI_LO_MINUS_0.90", ci_g4[0] - 0.90)

    diffs = {
        "mcv_minus_mc": (MCV, MC),
        "mv_minus_m": (MV, M),
        "mcv_minus_m": (MCV, M),
        "ref180_minus_ref90": (R180, R90),
        "mc_minus_ref180": (MC, R180),
        "m_minus_ref90": (M, R90),
    }
    ci_diff = {k: boot(lambda idx, p=p, q=q: dmean(p, q, idx)) for k, (p, q) in diffs.items()}
    ci_h = {x: boot(lambda idx, x=x: h_of(x, idx)) for x in TRACKED}
    ci_hdiff = boot(lambda idx: h_of(R180, idx) - h_of(R90, idx))
    for k, (lo, hi) in ci_diff.items():
        p, q = diffs[k]
        print(f"CI_{k}", lo, hi, "VALUE", float(Fraction(counts[p] - counts[q], N_CELL)))
    for x in TRACKED:
        print(f"CI_H_{x}", ci_h[x], "VALUE", float(hq[x]))
    print("CI_H_REF", ci_hdiff, "VALUE", float(hq[R180] - hq[R90]))

    def paired(p, q):
        w = l = 0
        for r in runs:
            for x, y in zip(r[p]["outcomes"], r[q]["outcomes"], strict=True):
                w += x == "success" and y != "success"
                l += x != "success" and y == "success"
        return [w, l]

    pair_g3 = paired(MC, M)
    pair_g4 = paired(MCV, MC)
    print("PAIRED_G3", pair_g3)
    print("PAIRED_G4", pair_g4)
    pairs = {k: paired(p, q) for k, (p, q) in diffs.items()}
    for k, pl in pairs.items():
        print(f"PAIRED_{k}", pl)

    # 与 verdict.json 逐位
    vg = ver["gates"]
    bit_items = []

    def same_float(got, exp, name):
        ok = got == exp
        bit_items.append(ok)
        print(f"BIT_{name}", ok, "got", got, "exp", exp, "abs", abs(got - exp) if isinstance(got, float) else None)

    same_float(float(g1), vg["G1_valid"]["value"], "G1")
    same_float(float(g2), vg["G2_k3_cover"]["value"], "G2")
    same_float(float(hq[MC]), vg["G2_k3_cover"]["H_MC"], "H_MC")
    same_float(float(hq[M]), vg["G2_k3_cover"]["H_M"], "H_M")
    same_float(ci_g2[0], vg["G2_k3_cover"]["ci"][0], "G2_LO")
    same_float(ci_g2[1], vg["G2_k3_cover"]["ci"][1], "G2_HI")
    same_float(float(g3), vg["G3_no_harm"]["value"], "G3")
    same_float(ci_g3[0], vg["G3_no_harm"]["ci"][0], "G3_LO")
    same_float(ci_g3[1], vg["G3_no_harm"]["ci"][1], "G3_HI")
    same_float(float(g4), vg["G4_pillars"]["value"], "G4")
    same_float(ci_g4[0], vg["G4_pillars"]["ci"][0], "G4_LO")
    same_float(ci_g4[1], vg["G4_pillars"]["ci"][1], "G4_HI")
    print("BIT_PAIRED_G3", pair_g3 == vg["G3_no_harm"]["paired"])
    print("BIT_PAIRED_G4", pair_g4 == vg["G4_pillars"]["paired"])
    bit_items.append(pair_g3 == vg["G3_no_harm"]["paired"])
    bit_items.append(pair_g4 == vg["G4_pillars"]["paired"])
    print("BIT_PASS_G1", (g1 >= T_VALID) == vg["G1_valid"]["pass"])
    print("BIT_PASS_G2", (g2 >= T_K3) == vg["G2_k3_cover"]["pass"])
    print("BIT_PASS_G3", (g3 >= T_HARM) == vg["G3_no_harm"]["pass"])
    g4_pass = bool(g4 >= T_PIL and ci_g4[0] >= T_PIL_LO)
    print("BIT_PASS_G4", g4_pass == vg["G4_pillars"]["pass"])
    print("PASS_ALL", all([g1 >= T_VALID, g2 >= T_K3, g3 >= T_HARM, g4_pass]))
    print("PASS_MATCH", [g1 >= T_VALID, g2 >= T_K3, g3 >= T_HARM, g4_pass] == [vg[k]["pass"] for k in ("G1_valid", "G2_k3_cover", "G3_no_harm", "G4_pillars")])
    print("VERDICT_PASS", ver["pass"])
    rp = ver["report"]
    for k, (p, q) in diffs.items():
        exp = rp[k]
        got_v = float(Fraction(counts[p] - counts[q], N_CELL))
        same_float(got_v, exp["value"], f"{k}_value")
        same_float(ci_diff[k][0], exp["ci"][0], f"{k}_lo")
        same_float(ci_diff[k][1], exp["ci"][1], f"{k}_hi")
        okp = pairs[k] == exp["paired"]
        bit_items.append(okp)
        print(f"BIT_PAIRED_{k}", okp, pairs[k], exp["paired"])
    for x in TRACKED:
        same_float(float(hq[x]), rp["H"][x]["value"], f"H_{x}")
        same_float(ci_h[x][0], rp["H"][x]["ci"][0], f"H_{x}_lo")
        same_float(ci_h[x][1], rp["H"][x]["ci"][1], f"H_{x}_hi")
    same_float(float(hq[R180] - hq[R90]), rp["H_ref180_minus_ref90"]["value"], "Hdiff")
    same_float(ci_hdiff[0], rp["H_ref180_minus_ref90"]["ci"][0], "Hdiff_lo")
    same_float(ci_hdiff[1], rp["H_ref180_minus_ref90"]["ci"][1], "Hdiff_hi")
    for x in ARMS[1:]:
        got = counts[x] / max(counts["oracle"], 1)
        same_float(got, rp["over_oracle"][x], f"over_{x}")
    same_float(counts[MC] / max(counts[R180], 1), rp["mc_over_ref180"], "mc_over_ref180")
    print("COUNTS_MATCH", counts == {k: int(v) for k, v in ver["counts"].items()})

    arm_bit = True
    for x in ARMS:
        oc = outcomes[x]
        z = ver["report"]["arms"][x]
        checks = [
            ("success", counts[x], z["success"]),
            ("collision", oc.count("collision"), z["collision"]),
            ("timeout", oc.count("timeout"), z["timeout"]),
        ]
        if x != "oracle":
            vel = float(np.mean([r[x]["near_vel_err_median"] for r in runs]))
            unt = int(sum(1 for r in runs for t in r[x]["coll_hit_tracked"] if t is False))
            checks.append(("near_vel_err", vel, z["near_vel_err"]))
            checks.append(("coll_untracked", unt, z["coll_untracked"]))
            ks = sorted({k for r in runs for k in r[x]["by_age"]})
            by = {k: float(np.mean([r[x]["by_age"][k]["median"] for r in runs if k in r[x]["by_age"] and r[x]["by_age"][k]["median"] is not None])) for k in ks}
            okb = by == z.get("by_age_median")
            arm_bit = arm_bit and okb
            print(f"BIT_BY_AGE_{x}", okb)
            if not okb:
                print(f"BY_AGE_GOT_{x}", by)
                print(f"BY_AGE_EXP_{x}", z.get("by_age_median"))
        for key in ("pose_err_mean", "pose_fix_per_ep", "look_frac", "lag_frac"):
            if all(key in r[x] for r in runs):
                got = float(np.mean([r[x][key] for r in runs]))
                checks.append((key, got, z[key]))
        for key in ("seam", "map", "bd", "det_err"):
            if all(key in r[x] for r in runs):
                got = [r[x][key] for r in runs]
                ok = got == z[key]
                arm_bit = arm_bit and ok
                print(f"BIT_RAW_{key}_{x}", ok)
        for name, got, exp in checks:
            ok = got == exp
            arm_bit = arm_bit and ok
            if not ok:
                print(f"BIT_ARM_FAIL_{x}_{name}", got, exp)
        print(f"ARM_OK_{x}", all(got == exp for _, got, exp in checks))
    print("ARM_BIT_EXACT", arm_bit)
    bit_items.append(arm_bit)
    bit_items.append(counts == {k: int(v) for k, v in ver["counts"].items()})
    print("VERDICT_BIT_EXACT", all(bit_items))
    print("VERDICT_DIFF_N", sum(1 for x in bit_items if not x))

    # 自己的发生器：random.Random(20261130)，4000 次，各统计量共用一条流，最近秩百分位
    rng_own = random.Random(20261130)
    own_idx = [[rng_own.randrange(N_EP_WANT) for _ in range(N_EP_WANT)] for _ in range(N_BOOT)]

    def own_ci(fn):
        return nearest_rank([fn(idx) for idx in own_idx], N_BOOT)

    def sum_diff(p, q, idx):
        return sum(S[p][s, i] - S[q][s, i] for s in range(3) for i in idx) / N_CELL

    def sum_h(arm, idx):
        num = sum(Hm[arm][s, i, 1] for s in range(3) for i in idx)
        den = sum(Hm[arm][s, i, 0] for s in range(3) for i in idx)
        return num / den

    def sum_ratio(idx):
        num = sum(S[MCV][s, i] for s in range(3) for i in idx)
        den = sum(S[MC][s, i] for s in range(3) for i in idx)
        return num / den

    own = {
        "G2": own_ci(lambda idx: sum_h(MC, idx) - sum_h(M, idx)),
        "G3": own_ci(lambda idx: sum_diff(MC, M, idx)),
        "G4": own_ci(sum_ratio),
        "Hdiff": own_ci(lambda idx: sum_h(R180, idx) - sum_h(R90, idx)),
    }
    for k, (p, q) in diffs.items():
        own[k] = own_ci(lambda idx, p=p, q=q: sum_diff(p, q, idx))
    verdict_ci = {
        "G2": vg["G2_k3_cover"]["ci"],
        "G3": vg["G3_no_harm"]["ci"],
        "G4": vg["G4_pillars"]["ci"],
        "Hdiff": rp["H_ref180_minus_ref90"]["ci"],
    }
    for k in diffs:
        verdict_ci[k] = rp[k]["ci"]
    own_abs = []
    for k, (lo, hi) in own.items():
        elo, ehi = verdict_ci[k]
        print(f"OWN_{k}", lo, hi, "minus", lo - elo, hi - ehi)
        own_abs.append(abs(lo - elo))
        own_abs.append(abs(hi - ehi))
    print("OWN_MAX_ABS_ENDPOINT_DIFF", max(own_abs))
    print("OWN_METHOD", "random.Random(20261130) shared 4000 nearest-rank ceil")

    # 作者复算的发生器：random.Random(20261129)，10000 次，十个区间
    B = 10000
    rng_au = random.Random(20261129)
    au_idx = [[rng_au.randrange(N_EP_WANT) for _ in range(N_EP_WANT)] for _ in range(B)]

    def au_ci(fn):
        return author_pct([fn(idx) for idx in au_idx], B)

    author = {
        "G2": au_ci(lambda idx: sum_h(MC, idx) - sum_h(M, idx)),
        "G3": au_ci(lambda idx: sum_diff(MC, M, idx)),
        "G4": au_ci(sum_ratio),
    }
    for k, (p, q) in diffs.items():
        author[k] = au_ci(lambda idx, p=p, q=q: sum_diff(p, q, idx))
    author["Hdiff"] = au_ci(lambda idx: sum_h(R180, idx) - sum_h(R90, idx))
    assert len(author) == 10
    au_abs = []
    for k, (lo, hi) in author.items():
        elo, ehi = verdict_ci[k]
        dlo, dhi = abs(lo - elo), abs(hi - ehi)
        au_abs.append(dlo)
        au_abs.append(dhi)
        print(f"AUTHOR_{k}", lo, hi, "abs", dlo, dhi)
    print("AUTHOR_N_INTERVALS", len(author))
    print("AUTHOR_MAX_ABS_ENDPOINT_DIFF", max(au_abs))
    print("AUTHOR_MAX_IS_ONE_OVER_900", abs(max(au_abs) - (1 / 900)) < 1e-12)
    print("ONE_SUCCESS_OVER_900", 1 / 900)
    print("AUTHOR_MAX_ROUNDED_4DP", f"{max(au_abs):.4f}")

    # 余量
    def fails_after(cur, still_ok):
        return still_ok, still_ok + 1

    g1_still = counts["oracle"] - 810
    print("MARGIN_G1_still", g1_still, "fail_if_fewer", g1_still + 1, "at_810", Fraction(810, 900) >= T_VALID, "at_809", Fraction(809, 900) >= T_VALID)

    def g2_ok(k):
        return Fraction(k, h_den[MC]) - hq[M] >= T_K3

    lo_b, hi_b = 0, h_num[MC]
    ans = None
    while lo_b <= hi_b:
        mid = (lo_b + hi_b) // 2
        if g2_ok(mid):
            ans = mid
            hi_b = mid - 1
        else:
            lo_b = mid + 1
    g2_still = h_num[MC] - ans
    print("MARGIN_G2_min_cover", ans, "have", h_num[MC], "near", h_den[MC])
    print("MARGIN_G2_still", g2_still, "fail_if_fewer_cover", g2_still + 1)
    print("MARGIN_G2_at_min", g2_ok(ans), "MARGIN_G2_below", g2_ok(ans - 1))

    room = counts[MC] - counts[M] + 18
    print("MARGIN_G3_still", room, "fail_if_fewer", room + 1)
    print("MARGIN_G3_at", Fraction(counts[MC] - room - counts[M], N_CELL) >= T_HARM)
    print("MARGIN_G3_below", Fraction(counts[MC] - (room + 1) - counts[M], N_CELL) >= T_HARM)

    # 最小 k：k/882 >= 95/100
    kmin = None
    for k in range(counts[MC] + 1):
        if Fraction(k, counts[MC]) >= T_PIL:
            kmin = k
            break
    extra = counts[MCV] - kmin
    print("MARGIN_G4_min_success", kmin, "have", counts[MCV], "extra", extra)
    print("MARGIN_G4_still", extra, "fail_if_fewer", extra + 1)
    print("MARGIN_G4_837", Fraction(837, counts[MC]) >= T_PIL, float(Fraction(837, counts[MC])))
    print("MARGIN_G4_838", Fraction(838, counts[MC]) >= T_PIL, float(Fraction(838, counts[MC])))
    print("G4_AUTHOR_EXTRA6_MATCH", extra == 6)
    print("G4_REL_LOSS", f"{(counts[MC] - counts[MCV]) / counts[MC]:.6f}", f"{100 * (counts[MC] - counts[MCV]) / counts[MC]:.1f}%")
    print("G4_0.95_times_882", 0.95 * 882)

    # 各臂明细与 RESULT 三位表
    def mean_key(arm, key):
        return float(np.mean([r[arm][key] for r in runs]))

    def untracked(arm):
        return int(sum(1 for r in runs for t in r[arm]["coll_hit_tracked"] if t is False))

    print("RESULT_G1", f"oracle {counts['oracle']} / 900 = {float(g1):.3f}")
    print("RESULT_G2", f"H(MC) − H(M) = {float(hq[MC]):.3f} − {float(hq[M]):.3f} = {float(g2):+.3f} [{ci_g2[0]:+.3f}, {ci_g2[1]:+.3f}]")
    print("RESULT_G3", f"MC − M = ({counts[MC]} − {counts[M]}) / 900 = {float(g3):+.3f} [{ci_g3[0]:+.3f}, {ci_g3[1]:+.3f}]，配对 {pair_g3[0]} 比 {pair_g3[1]}")
    print("RESULT_G4", f"MCV / MC = {counts[MCV]} / {counts[MC]} = {float(g4):.3f} [{ci_g4[0]:.3f}, {ci_g4[1]:.3f}]，配对 {pair_g4[0]} 比 {pair_g4[1]}")

    order_names = (
        ("oracle", "oracle"),
        (R90, "struct90m_lk180_w15"),
        (R180, "struct180m_lk180_w15"),
        (M, "M"),
        (MC, "MC"),
        (MV, "M_vpn"),
        (MCV, "MCV"),
    )
    for arm, label in order_names:
        oc = outcomes[arm]
        succ = f"{counts[arm]} = {counts[arm] / N_CELL:.3f}"
        coll = oc.count("collision")
        tout = oc.count("timeout")
        if arm == "oracle":
            print(f"ARM_ROW_{label}", succ, coll, tout, "—", "—", "—", "—")
        else:
            htxt = f"{float(hq[arm]):.3f}"
            unt = "—" if arm == "oracle" else untracked(arm)
            vel = f"{mean_key(arm, 'near_vel_err_median'):.3f}"
            pose = f"{mean_key(arm, 'pose_err_mean'):.3f}" if all("pose_err_mean" in r[arm] for r in runs) else "—"
            print(f"ARM_ROW_{label}", succ, coll, tout, htxt, unt, vel, pose)

    seed_dm = [int(S[MC][s].sum() - S[M][s].sum()) for s in range(3)]
    seed_mc = [int(S[MC][s].sum()) for s in range(3)]
    seed_m = [int(S[M][s].sum()) for s in range(3)]
    seed_mcv = [int(S[MCV][s].sum()) for s in range(3)]
    seed_ratio = [seed_mcv[s] / seed_mc[s] for s in range(3)]
    for s in range(3):
        print(f"SEED{s}_COUNTS", "M", seed_m[s], "MC", seed_mc[s], "MCV", seed_mcv[s],
              "ratio", f"{seed_mcv[s]}/{seed_mc[s]}", f"{seed_ratio[s]:.10f}", "3dp", f"{seed_ratio[s]:.3f}")
    seed_h = []
    for s in range(3):
        hmc = Hm[MC][s, :, 1].sum() / Hm[MC][s, :, 0].sum()
        hm = Hm[M][s, :, 1].sum() / Hm[M][s, :, 0].sum()
        seed_h.append(float(hmc - hm))
    print("SEED_MC_MINUS_M", seed_dm, "TEXT", "、".join(f"{d:+d}" for d in seed_dm))
    print("SEED_MCV_OVER_MC", [f"{x:.3f}" for x in seed_ratio], "TEXT", "、".join(f"{x:.3f}" for x in seed_ratio))
    print("SEED_H_DIFF", [f"{x:+.3f}" for x in seed_h], "TEXT", "、".join(f"{x:+.3f}" for x in seed_h))
    ratio_3dp = "、".join(f"{x:.3f}" for x in seed_ratio)
    print("SEED_RATIO_3DP", ratio_3dp)
    print("RESULT_SAYS_SEED_RATIO", "0.956、0.980、0.936")
    print("SEED_DIFF_TEXT_MATCH", "、".join(f"{d:+d}" for d in seed_dm) == "+17、+16、+21")
    print("SEED_H_TEXT_MATCH", "、".join(f"{x:+.3f}" for x in seed_h) == "+0.224、+0.225、+0.217")
    print("SEED_RATIO_RESULT_MATCH", ratio_3dp == "0.956、0.980、0.936")
    print("SEED1_RATIO_EXACT", f"{seed_mcv[1]}/{seed_mc[1]}", f"{seed_ratio[1]:.10f}", "3dp", f"{seed_ratio[1]:.3f}", "result_wrote", "0.980")

    def wmean(arm, err_key, n_key):
        num = sum(r[arm][err_key] * r[arm][n_key] for r in runs)
        den = sum(r[arm][n_key] for r in runs)
        return num / den, den

    def map_mean(arm, key):
        return float(np.mean([r[arm]["map"][key] for r in runs]))

    def blk_w(arm):
        num = sum(r[arm]["bd"]["blk_detect05"] * r[arm]["bd"]["n_blk_tested"] for r in runs)
        den = sum(r[arm]["bd"]["n_blk_tested"] for r in runs)
        return num / den, den

    print("POSE_MC", f"{mean_key(MC, 'pose_err_mean'):.3f}", "POSE_MCV", f"{mean_key(MCV, 'pose_err_mean'):.3f}")
    print("MAP_MISSING_MC", f"{map_mean(MC, 'missing_per_ep'):.6f}", f"{map_mean(MC, 'missing_per_ep'):.2f}")
    print("MAP_MISSING_MCV", f"{map_mean(MCV, 'missing_per_ep'):.6f}", f"{map_mean(MCV, 'missing_per_ep'):.2f}")
    print("MAP_PHANTOM_MC", f"{map_mean(MC, 'phantom_per_ep'):.6f}", f"{map_mean(MC, 'phantom_per_ep'):.2f}")
    print("MAP_PHANTOM_MCV", f"{map_mean(MCV, 'phantom_per_ep'):.6f}", f"{map_mean(MCV, 'phantom_per_ep'):.2f}")
    print("MAP_CENTER_MC", f"{map_mean(MC, 'center_err_median'):.6f}", f"{map_mean(MC, 'center_err_median'):.3f}")
    print("MAP_CENTER_MCV", f"{map_mean(MCV, 'center_err_median'):.6f}", f"{map_mean(MCV, 'center_err_median'):.3f}")
    bmc, nbmc = blk_w(MC)
    bmcv, nbmcv = blk_w(MCV)
    print("BLK_WEIGHTED_MC", bmc, f"{bmc:.2f}", "n", nbmc)
    print("BLK_WEIGHTED_MCV", bmcv, f"{bmcv:.2f}", "n", nbmcv)
    print("BLK_UNWEIGHTED_MC", float(np.mean([r[MC]["bd"]["blk_detect05"] for r in runs])))
    print("BLK_UNWEIGHTED_MCV", float(np.mean([r[MCV]["bd"]["blk_detect05"] for r in runs])))
    print("BLK_TEXT_MATCH", f"{bmc:.2f}" == "0.73" and f"{bmcv:.2f}" == "0.52")

    for arm, label in ((MC, "MC"), (MCV, "MCV")):
        merge = sum(r[arm]["seam"]["n_merge"] for r in runs) / sum(r[arm]["seam"]["steps"] for r in runs)
        seam = sum(r[arm]["seam"]["err3_seam"] * r[arm]["seam"]["n3_seam"] for r in runs) / sum(r[arm]["seam"]["n3_seam"] for r in runs)
        rest = sum(r[arm]["seam"]["err3_rest"] * r[arm]["seam"]["n3_rest"] for r in runs) / sum(r[arm]["seam"]["n3_rest"] for r in runs)
        print(f"SEAM_MERGE_{label}", merge, f"{merge:.3f}")
        print(f"SEAM_ERR_{label}", f"{seam:.6f}", f"{seam:.4f}", "REST", f"{rest:.6f}", f"{rest:.4f}")
        print(f"SEAM_N_{label}", sum(r[arm]["seam"]["n3_seam"] for r in runs), sum(r[arm]["seam"]["n3_rest"] for r in runs))
    print("SEAM_MERGE_TEXT", "0.133", "0.119")
    print("LOOK", " ".join(f"{mean_key(arm, 'look_frac'):.3f}" for arm in (M, MC, MCV, R90, R180)))
    print("LAG", " ".join(f"{mean_key(arm, 'lag_frac'):.3f}" for arm in (M, MC, MCV, R90, R180)))
    print("LOOK_TEXT_MATCH", " ".join(f"{mean_key(arm, 'look_frac'):.3f}" for arm in (M, MC, MCV, R90, R180)) == "0.181 0.101 0.091 0.146 0.078")
    print("LAG_TEXT_MATCH", " ".join(f"{mean_key(arm, 'lag_frac'):.3f}" for arm in (M, MC, MCV, R90, R180)) == "0.207 0.137 0.129 0.165 0.108")

    # 只报告三位，对照 RESULT
    def cell(p, q, key):
        v = float(Fraction(counts[p] - counts[q], N_CELL))
        lo, hi = ci_diff[key]
        pl = pairs[key]
        return f"{v:+.3f} [{lo:+.3f}, {hi:+.3f}]", f"{pl[0]} 比 {pl[1]}"

    c_mcv_mc, p_mcv_mc = cell(MCV, MC, "mcv_minus_mc")
    c_mv_m, p_mv_m = cell(MV, M, "mv_minus_m")
    c_mcv_m, p_mcv_m = cell(MCV, M, "mcv_minus_m")
    c_ref, p_ref = cell(R180, R90, "ref180_minus_ref90")
    c_mc180, p_mc180 = cell(MC, R180, "mc_minus_ref180")
    c_m90, p_m90 = cell(M, R90, "m_minus_ref90")
    print("CELL_mcv_mc", c_mcv_mc, p_mcv_mc)
    print("CELL_mv_m", c_mv_m, p_mv_m)
    print("CELL_mcv_m", c_mcv_m, p_mcv_m)
    print("CELL_ref", c_ref, p_ref)
    print("CELL_mc_ref", c_mc180, p_mc180)
    print("CELL_m_ref", c_m90, p_m90)
    print("CELL_Hdiff", f"{float(hq[R180] - hq[R90]):+.3f} [{ci_hdiff[0]:+.3f}, {ci_hdiff[1]:+.3f}]")
    print("CELL_mc_over_ref", f"{counts[MC] / counts[R180]:.3f}")
    print("CELL_over_oracle", " ".join(f"{counts[x] / counts['oracle']:.3f}" for x in (R90, R180, M, MC, MV, MCV)))
    print("COLL_MC_MCV", outcomes[MC].count("collision"), outcomes[MCV].count("collision"))
    print("TOUT_MC_MCV", outcomes[MC].count("timeout"), outcomes[MCV].count("timeout"))
    print("UNT_MC_MCV", untracked(MC), untracked(MCV))
    print("UNT_M", untracked(M))
    gain = float(g3)
    cost = float(Fraction(counts[MCV] - counts[MC], N_CELL))
    resid = float(Fraction(counts[MCV] - counts[M], N_CELL))
    print("GAIN_PLUS_COST", gain, cost, gain + cost, resid)
    print("SENTENCE_ARITHMETIC_HOLDS", abs((gain + cost) - resid) < 1e-12)
    print("MCV_M_CI_CROSSES_0", ci_diff["mcv_minus_m"][0] < 0 < ci_diff["mcv_minus_m"][1])
    print("MC_REF_CI_CROSSES_0", ci_diff["mc_minus_ref180"][0] < 0 < ci_diff["mc_minus_ref180"][1])
    print("M_REF_CI_CROSSES_0", ci_diff["m_minus_ref90"][0] < 0 < ci_diff["m_minus_ref90"][1])
    print("MCV_MC_CI_CROSSES_0", ci_diff["mcv_minus_mc"][0] < 0 < ci_diff["mcv_minus_mc"][1])
    print("SIGNED_POINT_FINAL_LARGER_THAN_EXPLORE", (-0.042) > (-0.030))
    print("COST_MAGNITUDE_LARGER", abs(-0.042) > abs(-0.030))

    # 小检查 reading.json
    reading = json.loads((ROOT / "reports/V9-DIRECTION-CHECK/C3/c3/reading.json").read_text())
    Hread = reading["H"]
    dkey = "full_gc_bc_at30_lk180_w15_c180 − full_gc_bc_at30_lk180_w15"
    d4 = "full_gc_bc_at30_lk180_w15_c180_vpn − full_gc_bc_at30_lk180_w15_c180"
    dv = "full_gc_bc_at30_lk180_w15_vpn − full_gc_bc_at30_lk180_w15"
    dref = "full_gc_bc_at30_lk180_w15_c180 − struct180m_lk180_w15"
    g2s = Hread[MC] - Hread[M]
    print("SMALL_G1", f"{reading['arms']['oracle']['success']:.3f}")
    print("SMALL_G2", f"{g2s:+.3f}", "raw", g2s)
    print("SMALL_G3", f"{reading['diffs'][dkey]['value']:+.3f}",
          f"[{reading['diffs'][dkey]['ci'][0]:+.3f}, {reading['diffs'][dkey]['ci'][1]:+.3f}]",
          f"{reading['diffs'][dkey]['paired'][0]} 比 {reading['diffs'][dkey]['paired'][1]}")
    print("SMALL_G4_POINT", f"{reading['ratio_c4']:.3f}", "raw", reading["ratio_c4"])
    print("SMALL_G4_CI_IN_READING", "0.929" in json.dumps(reading))
    print("SMALL_MCV_MC", f"{reading['diffs'][d4]['value']:+.3f}",
          f"[{reading['diffs'][d4]['ci'][0]:+.3f}, {reading['diffs'][d4]['ci'][1]:+.3f}]",
          f"{reading['diffs'][d4]['paired'][0]} 比 {reading['diffs'][d4]['paired'][1]}")
    print("SMALL_MV_M", f"{reading['diffs'][dv]['value']:+.3f}")
    print("SMALL_MC_REF", f"{reading['diffs'][dref]['value']:+.3f}")
    print("SMALL_CI_CROSSES_0", reading["diffs"][d4]["ci"][0] < 0 < reading["diffs"][d4]["ci"][1])

    # 账本、盖子、冻结、复现、日志速率
    ledger = (C3R / "ledger.txt").read_text(encoding="utf-8").splitlines()
    print("LEDGER_N", len(ledger))
    for i, ln in enumerate(ledger, 1):
        print(f"LEDGER_{i}", ln)
    print("LEDGER_10714", any("10714s" in ln for ln in ledger))
    print("LEDGER_18000", any("18000s" in ln for ln in ledger))
    print("LEDGER_EXIT0", any("exit=0" in ln for ln in ledger))
    # 墙钟
    from datetime import datetime
    t0 = datetime.fromisoformat("2026-11-28T22:18:18+00:00")
    t1 = datetime.fromisoformat("2026-11-29T01:16:52+00:00")
    print("WALL_SECONDS", int((t1 - t0).total_seconds()))

    lid = (C3R / "final-lid.txt").read_text(encoding="utf-8").splitlines()
    bad_lid = [ln for ln in lid if "lid=No" not in ln or "AC Power" not in ln]
    print("LID_N", len(lid))
    print("LID_BAD", len(bad_lid))
    print("LID_ALL_OPEN_AC", len(lid) == 179 and not bad_lid)
    print("LID_HEAD", lid[0])
    print("LID_TAIL", lid[-1])

    stdout = (C3R / "run_c3r.stdout").read_text(encoding="utf-8").splitlines()
    print("STDOUT_FREEZE_COUNT", sum(1 for ln in stdout if ln.strip() == "冻结一致"))
    log = (FINAL / "log.txt").read_text(encoding="utf-8").splitlines()
    print("LOG_LINE1", log[0])
    print("LOG_REPRO_LINE", log[3])
    print("LOG_DONE", log[-1])
    print("FREEZE_THREE", sum(1 for ln in stdout if ln.strip() == "冻结一致") == 2 and log[0] == "[冻结] 一致" and any(ln.strip() == "冻结一致" for ln in ledger))
    repro = [r.get("repro_t11d2_full_first20") for r in runs]
    print("REPRO", repro)
    print("REPRO_MATCH_VERDICT", repro == ver.get("repro_t11d2_full_first20"))
    print("REPRO_SEED0_TRUE", repro[0] is True and repro[1] is None and repro[2] is None)

    pat = re.compile(r"^\[s(\d) ([^\]]+)\] 成功 ([0-9.]+) 撞上 ([0-9.]+) 超时 ([0-9.]+)")
    log_ok = True
    n_log = 0
    for ln in log:
        mobj = pat.match(ln)
        if not mobj:
            continue
        n_log += 1
        seed = int(mobj.group(1))
        arm = mobj.group(2)
        rs = runs[seed][arm]
        exp_s = f"{rs['success']:.2f}"
        exp_c = f"{rs['collision']:.2f}"
        exp_t = f"{rs['timeout']:.2f}"
        ok = (mobj.group(3), mobj.group(4), mobj.group(5)) == (exp_s, exp_c, exp_t)
        log_ok = log_ok and ok
        if not ok:
            print("LOG_RATE_MISMATCH", ln, exp_s, exp_c, exp_t)
    print("LOG_ARM_ROWS", n_log)
    print("LOG_ARM_RATES_MATCH", log_ok and n_log == 21)

    fr = json.loads((C3R / "FREEZE.json").read_text())
    print("FREEZE_AT", fr["frozen_at"])
    print("FREEZE_SHA", fr["code"]["combined_sha256"])
    print("FREEZE_N_FILES", len(fr["code"]["files"]))
    print("FREEZE_N_ART", len(fr["artifacts"]))
    print("FREEZE_CAP", fr["budget"]["cap_total_sec"])
    print("FREEZE_ID_MATCH", fr["code"]["combined_sha256"].startswith("290bbebf") and len(fr["code"]["files"]) == 55 and len(fr["artifacts"]) == 27 and fr["budget"]["cap_total_sec"] == 18000)

    diff_paths = [
        "reports/V9-DIRECTION-CHECK/C3R/FREEZE.json",
        "reports/V9-DIRECTION-CHECK/C3R/PREREG.md",
        "reports/V9-DIRECTION-CHECK/C3R/judge_c3.py",
        "reports/V9-DIRECTION-CHECK/C3R/run_c3r.sh",
        "reports/V9-DIRECTION-CHECK/T10/t11e2.py",
    ]
    gd = subprocess.run(["git", "diff", FREEZE_COMMIT, REVIEW_COMMIT, "--", *diff_paths], cwd=ROOT, capture_output=True, text=True)
    (EVID / "git_diff.txt").write_text(gd.stdout + gd.stderr, encoding="utf-8")
    print("GITDIFF_EXIT", gd.returncode)
    print("GITDIFF_STDOUT_LEN", len(gd.stdout))
    print("GITDIFF_EMPTY", gd.returncode == 0 and gd.stdout == "")

    ck = subprocess.run([str(PY), str(C3R / "c3_freeze.py"), "check", "--freeze", str(C3R / "FREEZE.json")], cwd=ROOT, capture_output=True, text=True)
    (EVID / "freeze_check.txt").write_text(ck.stdout + ck.stderr, encoding="utf-8")
    print("FREEZE_CHECK_EXIT", ck.returncode)
    print("FREEZE_CHECK_STDOUT", ck.stdout.strip())
    print("FREEZE_CHECK_OK", ck.returncode == 0 and ck.stdout.strip() == "冻结一致")

    # 措辞扫描用的原句是否只在否定里出现，由引文文件承担；这里只打印扫描计数
    result_txt = (C3R / "RESULT.md").read_text(encoding="utf-8")
    board = (ROOT / "reports/V9-DIRECTION-CHECK/BOARD.md").read_text(encoding="utf-8").splitlines()
    board_sec = "\n".join(board[4366:4390])
    print("RESULT_HAS_G4_MARGIN", "G4 余量很小" in result_txt and "只多 6 个" in result_txt)
    print("BOARD_HAS_G4_MARGIN", "余量很小" in board_sec and "838" in board_sec)
    print("RESULT_DENIES_REALITY", "不说明相机配置现实" in result_txt and "也不说明架构被证明正确" in result_txt)
    print("BOARD_DENIES_REALITY", "不说相机配置现实" in board_sec and "也不说架构被证明正确" in board_sec)
    print("RESULT_EXPLORE_NOT_EVIDENCE", "小检查是探索，不算证据" in result_txt)
    print("RESULT_REPORT_ONLY_HEAD", "只报告的各项（不设门）" in result_txt)
    print("PHRASE_DIANZHI_GENGDA", "final 的点值更大" in result_txt)

    summary = {
        "sha256_match": digest == EXPECT_SHA,
        "verdict_bit_exact": all(bit_items),
        "verdict_diff_n": sum(1 for x in bit_items if not x),
        "pass_all": all([g1 >= T_VALID, g2 >= T_K3, g3 >= T_HARM, g4_pass]),
        "g4_extra_success": extra,
        "own_max_abs_endpoint_diff": max(own_abs),
        "author_method_max_abs_endpoint_diff": max(au_abs),
        "freeze_check_ok": ck.returncode == 0 and ck.stdout.strip() == "冻结一致",
        "gitdiff_empty": gd.returncode == 0 and gd.stdout == "",
        "counts": counts,
        "g4_ci": ci_g4,
    }
    (HERE / "recompute_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print("SUMMARY_WRITTEN", str(HERE / "recompute_summary.json"))
    print("GIT_COMMITS", FREEZE_COMMIT, REVIEW_COMMIT)
    print("PERCENTILE_LO_HI", 2.5, 97.5)
    print("OWN_PERCENTILE_INDEX", 0.025, 0.975)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
