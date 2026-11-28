"""A46 独立复算。不 import judge_c3、c3_read、c3_recheck、c1f_read、boundary_check。

自己按整数计数做有理数点估计，按回合整簇重抽样（4000 次，每个统计量新开
numpy.random.default_rng(0)）。官方判定另起子进程跑，用来逐位比，不把它的函数引进来。
"""
from __future__ import annotations

import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[4]
PY = ROOT / ".venv" / "bin" / "python"
JUDGE = ROOT / "reports" / "V9-DIRECTION-CHECK" / "C3R" / "judge_c3.py"
DC = ROOT / "reports" / "V9-DIRECTION-CHECK"
HERE = Path(__file__).resolve().parent
EV = HERE / "evidence"
SYN = EV / "synth"

N_BOOT, BOOT_SEED = 4000, 0
M = "full_gc_bc_at30_lk180_w15"
MC, MV, MCV = M + "_c180", M + "_vpn", M + "_c180_vpn"
REF90, REF180 = "struct90m_lk180_w15", "struct180m_lk180_w15"
ARMS = ("oracle", REF90, REF180, M, MC, MV, MCV)
TRACKED = ARMS[1:]
READOUT = {"gdir": "t11g-c1", "gcdir": "t11c1b-c1-confirm", "vdir": "t11e1b",
           "v4dir": "None", "pdir": "a3b", "bdir": "t11c1b-c1"}
T_VALID, T_K3, T_HARM = Fraction(9, 10), Fraction(1, 10), Fraction(-2, 100)
T_PIL, T_PIL_LO = Fraction(95, 100), 0.90
DIFFS = (("mcv_minus_mc", MCV, MC), ("mv_minus_m", MV, M), ("mcv_minus_m", MCV, M),
         ("ref180_minus_ref90", REF180, REF90), ("mc_minus_ref180", MC, REF180),
         ("m_minus_ref90", M, REF90))


def _sha_maps():
    b = json.loads((DC / "T5" / "t11c1b-c1" / "results.json").read_text())
    p = json.loads((DC / "T5" / "a3b" / "results.json").read_text())
    return ({r["seed"]: r["bnet_sha256"] for r in b["runs"]},
            {r["seed"]: r["pnet_sha256"] for r in p["runs"]})


BSHA, PSHA = _sha_maps()


def boot(stat, mats, n_ep, n_boot=N_BOOT):
    rng = np.random.default_rng(BOOT_SEED)
    vals = []
    for _ in range(n_boot):
        idx = rng.integers(0, n_ep, n_ep)
        vals.append(stat({k: m[:, idx] for k, m in mats.items()}))
    lo, hi = np.percentile(vals, [2.5, 97.5])
    return [float(lo), float(hi)]


def h_of(m):
    return m[..., 1].sum() / max(m[..., 0].sum(), 1.0)


def paired(runs, a, b):
    w = l = 0
    for r in runs:
        for x, y in zip(r[a]["outcomes"], r[b]["outcomes"], strict=True):
            w += x == "success" and y != "success"
            l += x != "success" and y == "success"
    return [w, l]


def judge_indep(res, expect):
    """与预登记四条门同一口径的独立判定。expect 只决定回合数：final 300，explore 100。"""
    n_ep = 300 if expect == "c3-final" else 100
    runs = sorted(res["runs"], key=lambda r: r["seed"])
    S = {x: np.array([[o == "success" for o in r[x]["outcomes"]] for r in runs], float) for x in ARMS}
    Hm = {x: np.array([r[x]["h_ep"] for r in runs], float) for x in TRACKED}
    N = 3 * n_ep
    cnt = {x: int(S[x].sum()) for x in ARMS}
    hq = {x: Fraction(int(Hm[x][..., 1].sum()), max(int(Hm[x][..., 0].sum()), 1)) for x in TRACKED}

    def dsucc(a, b):
        return {"value": float(Fraction(cnt[a] - cnt[b], N)),
                "ci": boot(lambda m: m[a].mean() - m[b].mean(), S, n_ep),
                "paired": paired(runs, a, b)}

    k3 = hq[MC] - hq[M]
    harm = Fraction(cnt[MC] - cnt[M], N)
    ratio = Fraction(cnt[MCV], max(cnt[MC], 1))
    ci4 = boot(lambda m: m[MCV].mean() / max(m[MC].mean(), 1e-12), S, n_ep)
    g1 = Fraction(cnt["oracle"], N)
    gates = {
        "G1_valid": {"value": float(g1), "pass": bool(g1 >= T_VALID)},
        "G2_k3_cover": {"value": float(k3), "H_MC": float(hq[MC]), "H_M": float(hq[M]),
                        "pass": bool(k3 >= T_K3),
                        "ci": boot(lambda m: h_of(m[MC]) - h_of(m[M]), {MC: Hm[MC], M: Hm[M]}, n_ep)},
        "G3_no_harm": {**dsucc(MC, M), "pass": bool(harm >= T_HARM)},
        "G4_pillars": {"value": float(ratio), "ci": ci4, "paired": paired(runs, MCV, MC),
                       "pass": bool(ratio >= T_PIL and ci4[0] >= T_PIL_LO)},
    }
    report = {}
    for key, a, b in DIFFS:
        report[key] = dsucc(a, b)
    report["H"] = {x: {"value": float(hq[x]),
                       "ci": boot(lambda m, x=x: h_of(m[x]), {x: Hm[x]}, n_ep)} for x in TRACKED}
    report["H_ref180_minus_ref90"] = {
        "value": float(hq[REF180] - hq[REF90]),
        "ci": boot(lambda m: h_of(m[REF180]) - h_of(m[REF90]), {REF180: Hm[REF180], REF90: Hm[REF90]}, n_ep)}
    report["over_oracle"] = {x: cnt[x] / max(cnt["oracle"], 1) for x in ARMS[1:]}
    report["mc_over_ref180"] = cnt[MC] / max(cnt[REF180], 1)
    return {"gates": gates, "report": report, "counts": cnt}


def outcomes(k, seed, n_ep):
    flat = np.zeros(3 * n_ep, bool)
    flat[:k] = True
    return ["success" if x else "collision" for x in flat.reshape(3, n_ep)[seed]]


def h_ep_spread(aged, seed, n_ep, near=10):
    flat = np.zeros(3 * n_ep * near, int)
    flat[:aged] = 1
    per = flat.reshape(3, n_ep, near)[seed].sum(1)
    return [[near, int(x)] for x in per]


def make_results(counts, aged=None, n_ep=300, layout=None, expect="c3-final"):
    aged = aged or {}
    args = {"episodes_from": expect, "n_disks": "6", "arms": ",".join(ARMS), "freeze": "x.json"}
    args.update(READOUT)
    runs = []
    for s in range(3):
        r = {"seed": s, "bnet_sha256": BSHA[s], "pnet_sha256": PSHA[s]}
        for x in ARMS:
            o = (layout or outcomes)(counts.get(x, 800), s, n_ep) if layout else outcomes(counts.get(x, 800), s, n_ep)
            z = {"outcomes": o, "near_vel_err_median": 0.1, "coll_hit_tracked": [None] * n_ep, "by_age": {}}
            if x != "oracle":
                he = h_ep_spread(aged.get(x, 4000), s, n_ep)
                z.update({"h_ep": he, "near_n": sum(p[0] for p in he), "trk_aged_n": sum(p[1] for p in he)})
            r[x] = z
        runs.append(r)
    return {"args": args, "runs": runs}


def clumped(k, seed, n_ep=300):
    o = ["success"] * n_ep
    lose = 900 - k
    for i in range(lose // 3):
        o[i] = "collision"
    if seed < lose % 3:
        o[lose // 3] = "collision"
    return o


def fill_h_from_totals(res):
    """探索结果没有逐回合 H。按合计摊到各回合，和边界核对用的是同一种补齐，只为能跑判定。"""
    out = json.loads(json.dumps(res))
    for r in out["runs"]:
        for x in TRACKED:
            z = r[x]
            k = len(z["outcomes"])
            near = [z["near_n"] // k + (1 if i < z["near_n"] % k else 0) for i in range(k)]
            aged = [z["trk_aged_n"] // k + (1 if i < z["trk_aged_n"] % k else 0) for i in range(k)]
            z["h_ep"] = [[a, min(b, a)] for a, b in zip(near, aged)]
    return out


def run_official(res, expect, out_path):
    src = out_path.with_suffix(".in.json")
    src.write_text(json.dumps(res))
    proc = subprocess.run([str(PY), str(JUDGE), "--results", str(src), "--expect", expect, "--out", str(out_path)],
                          cwd=ROOT, capture_output=True, text=True)
    return proc.returncode, proc.stdout, proc.stderr, (json.loads(out_path.read_text()) if proc.returncode == 0 and out_path.is_file() else None)


def cmp_num(a, b, path, bad, tol=0.0):
    if isinstance(a, bool) or isinstance(b, bool):
        if bool(a) != bool(b):
            bad.append((path, a, b))
        return
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if abs(float(a) - float(b)) > tol:
            bad.append((path, a, b))
        return
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            bad.append((path, a, b))
            return
        for i, (x, y) in enumerate(zip(a, b)):
            cmp_num(x, y, f"{path}[{i}]", bad, tol)
        return
    if isinstance(a, dict) and isinstance(b, dict):
        for k in a:
            if k not in b:
                bad.append((path + "." + k, a[k], "MISSING"))
            else:
                cmp_num(a[k], b[k], path + "." + k, bad, tol)


def slice_official(v):
    g = v["gates"]
    rp = v["report"]
    return {
        "gates": {k: {"value": g[k]["value"], "pass": g[k]["pass"],
                      **({"ci": g[k]["ci"]} if "ci" in g[k] else {}),
                      **({"paired": g[k]["paired"]} if "paired" in g[k] else {}),
                      **({"H_MC": g[k]["H_MC"], "H_M": g[k]["H_M"]} if "H_MC" in g[k] else {})}
                  for k in g},
        "report": {k: ({"value": rp[k]["value"], "ci": rp[k]["ci"], "paired": rp[k]["paired"]}
                       if isinstance(rp[k], dict) and "paired" in rp[k] else rp[k])
                   for k in ("mcv_minus_mc", "mv_minus_m", "mcv_minus_m", "ref180_minus_ref90",
                             "mc_minus_ref180", "m_minus_ref90", "H", "H_ref180_minus_ref90",
                             "over_oracle", "mc_over_ref180")},
    }


def check_case(name, res, expect, expect_pass=None):
    mine = judge_indep(res, expect)
    code, stdout, stderr, official = run_official(res, expect, SYN / f"{name}.verdict.json")
    bad = []
    if code != 0 or official is None:
        return {"name": name, "official_rc": code, "stderr": stderr[-400:], "bad": ["official failed"]}
    off = slice_official(official)
    cmp_num(mine["gates"], off["gates"], "gates", bad)
    cmp_num(mine["report"], off["report"], "report", bad)
    row = {"name": name, "bad": bad, "official_rc": code,
           "pass": {k: off["gates"][k]["pass"] for k in off["gates"]},
           "g4": {k: off["gates"]["G4_pillars"][k] for k in ("value", "ci", "pass")}}
    if expect_pass is not None:
        for k, want in expect_pass.items():
            if off["gates"][k]["pass"] != want:
                bad.append((k, off["gates"][k]["pass"], want))
    (SYN / f"{name}.summary.json").write_text(json.dumps({"indep_gates": mine["gates"], "bad": bad}, default=str))
    return row


def fool(name, res, expect):
    code, stdout, stderr, official = run_official(res, expect, SYN / f"fool_{name}.verdict.json")
    text = stderr + stdout
    kind = "RuntimeError" if "RuntimeError" in text else ("KeyError" if "KeyError" in text else "other")
    return {"name": name, "rc": code, "caught": code != 0, "kind": kind,
            "tail": text.strip().splitlines()[-1] if text.strip() else ""}


def main():
    SYN.mkdir(parents=True, exist_ok=True)
    rows = []
    # 门槛：恰好过 / 少一格不过
    rows.append(check_case("g1_at", make_results({"oracle": 810}), "c3-final", {"G1_valid": True}))
    rows.append(check_case("g1_below", make_results({"oracle": 809}), "c3-final", {"G1_valid": False}))
    rows.append(check_case("g2_at", make_results({}, {M: 0, MC: 900}), "c3-final", {"G2_k3_cover": True}))
    rows.append(check_case("g2_below", make_results({}, {M: 0, MC: 899}), "c3-final", {"G2_k3_cover": False}))
    # 浮点减法会落到 0.0999… 的那一档；有理数仍是恰好 0.10
    rows.append(check_case("g2_float_edge", make_results({}, {M: 4000, MC: 4900}), "c3-final", {"G2_k3_cover": True}))
    rows.append(check_case("g3_at", make_results({M: 100, MC: 82, MCV: 82}), "c3-final", {"G3_no_harm": True}))
    rows.append(check_case("g3_below", make_results({M: 100, MC: 81, MCV: 81}), "c3-final", {"G3_no_harm": False}))
    rows.append(check_case("g4_at", make_results({M: 860, MC: 860, MCV: 817}), "c3-final", {"G4_pillars": True}))
    rows.append(check_case("g4_below", make_results({M: 860, MC: 860, MCV: 816}), "c3-final", {"G4_pillars": False}))
    # 点值过、下界不过：失败挤在同一批回合上
    rr = make_results({M: 600, MC: 600, MCV: 576})
    for s, r in enumerate(rr["runs"]):
        r[MCV]["outcomes"] = clumped(576, s)
        r[MC]["outcomes"] = outcomes(600, s, 300)
        r[M]["outcomes"] = outcomes(600, s, 300)
    rows.append(check_case("g4_point_pass_lo_fail", rr, "c3-final", {"G4_pillars": False}))

    # 探索结果：补齐 h_ep 后与官方脚本、reading.json 比
    expl = json.loads((DC / "C3" / "c3" / "results.json").read_text())
    filled = fill_h_from_totals(expl)
    ex_row = check_case("explore", filled, "c3-explore")
    rows.append(ex_row)
    reading = json.loads((DC / "C3" / "c3" / "reading.json").read_text())
    off = json.loads((SYN / "explore.verdict.json").read_text())
    g = off["gates"]
    d = reading["diffs"]
    key3 = f"{MC} − {M}"
    key4 = f"{MCV} − {MC}"
    read_cmp = []
    pairs = [
        ("G1", g["G1_valid"]["value"], reading["arms"]["oracle"]["success"]),
        ("G2", g["G2_k3_cover"]["value"], reading["H"][MC] - reading["H"][M]),
        ("G3", g["G3_no_harm"]["value"], d[key3]["value"]),
        ("G3lo", g["G3_no_harm"]["ci"][0], d[key3]["ci"][0]),
        ("G3hi", g["G3_no_harm"]["ci"][1], d[key3]["ci"][1]),
        ("G4", g["G4_pillars"]["value"], reading["ratio_c4"]),
        ("MCV-MC", off["report"]["mcv_minus_mc"]["value"], d[key4]["value"]),
        ("MCV-MClo", off["report"]["mcv_minus_mc"]["ci"][0], d[key4]["ci"][0]),
        ("paired_g3", g["G3_no_harm"]["paired"], d[key3]["paired"]),
    ]
    read_bad = []
    for name, a, b in pairs:
        if isinstance(a, list):
            ok = list(a) == list(b)
        else:
            ok = abs(float(a) - float(b)) <= 1e-9
        read_cmp.append({"name": name, "judge": a, "reading": b, "ok": ok})
        if not ok:
            read_bad.append(name)

    # 防呆：缺臂、回合数、种子、h_ep、哈希、freeze、盘数、分区
    base = make_results({"oracle": 900})
    fools = []
    bad_arm = json.loads(json.dumps(base))
    bad_arm["args"]["arms"] = "oracle"
    fools.append(fool("arms", bad_arm, "c3-final"))
    bad_n = json.loads(json.dumps(base))
    for r in bad_n["runs"]:
        r["oracle"]["outcomes"] = r["oracle"]["outcomes"][:-1]
    fools.append(fool("n_ep", bad_n, "c3-final"))
    bad_seed = json.loads(json.dumps(base))
    bad_seed["runs"][2]["seed"] = 9
    fools.append(fool("seed", bad_seed, "c3-final"))
    bad_h = json.loads(json.dumps(base))
    del bad_h["runs"][0][M]["h_ep"]
    fools.append(fool("h_ep", bad_h, "c3-final"))
    bad_sha = json.loads(json.dumps(base))
    bad_sha["runs"][0]["bnet_sha256"] = "0" * 64
    fools.append(fool("bnet", bad_sha, "c3-final"))
    bad_fr = json.loads(json.dumps(base))
    bad_fr["args"]["freeze"] = "None"
    fools.append(fool("freeze", bad_fr, "c3-final"))
    bad_disk = json.loads(json.dumps(base))
    bad_disk["args"]["n_disks"] = "12"
    fools.append(fool("disks", bad_disk, "c3-final"))
    bad_from = json.loads(json.dumps(base))
    bad_from["args"]["episodes_from"] = "b2-final"
    fools.append(fool("from", bad_from, "c3-final"))
    # explore 规模用 final 的 expect 应被拒
    fools.append(fool("expect_mismatch", filled, "c3-final"))

    summary = {
        "cases": [{k: r[k] for k in ("name", "bad", "pass", "g4") if k in r} for r in rows],
        "n_case_mismatch": sum(len(r["bad"]) for r in rows),
        "reading_cmp": read_cmp,
        "reading_bad": read_bad,
        "fools": fools,
        "fools_caught": sum(1 for f in fools if f["caught"]),
        "g2_float_note": {
            "rational": str(Fraction(4900, 9000) - Fraction(4000, 9000)),
            "float_sub": (4900 / 9000) - (4000 / 9000),
        },
        "g4_clump": rows[-2]["g4"] if len(rows) >= 2 else None,
    }
    # g4 clump is the case before explore; find by name
    for r in rows:
        if r["name"] == "g4_point_pass_lo_fail":
            summary["g4_point_pass_lo_fail"] = r["g4"]
            summary["g4_lo_below_090"] = r["g4"]["value"] >= 0.95 and r["g4"]["ci"][0] < 0.90 and r["g4"]["pass"] is False
    (EV / "recompute_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1, default=str))
    print(json.dumps(summary, ensure_ascii=False, indent=1, default=str))
    ok = summary["n_case_mismatch"] == 0 and not read_bad and summary["fools_caught"] == len(fools) and summary.get("g4_lo_below_090")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
