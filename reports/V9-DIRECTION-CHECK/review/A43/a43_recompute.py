"""B-I2R2 的独立判定。不 import judge_b2、judge_b、r*_read。

区间按回合整簇重抽样：4000 次，每个统计量各开一个种子 0 的新发生器。
点估计用 mean(a) − mean(b)，与 judge_b2.diff 相同。数字由本脚本生成，
再与单独进程里的 judge_b2 逐位比较。
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[4]
PY = ROOT / ".venv" / "bin" / "python"
JUDGE = ROOT / "reports/V9-DIRECTION-CHECK/B-I2R2/judge_b2.py"
DEV = ROOT / "reports/V9-DIRECTION-CHECK/B-I2R2/dev/results.json"
VERDICT = ROOT / "reports/V9-DIRECTION-CHECK/B-I2R2/dev/verdict.json"

N_BOOT, BOOT_SEED = 4000, 0
MAIN = "full_gc_bc_at30_lk180_w15"
DET = "full_bc_at30_lk180_w15"
SH, PR = MAIN + "_shift", MAIN + "_prior"
ST, STW = "struct90m", "struct90m_lk180_w15"
ARMS = ("oracle", ST, STW, "full", "full_gc", DET, MAIN, SH, PR)
EXPECT = {"b2-final": (300, 3), "b2-dev": (100, 3)}
REPORT_DIFFS = (
    ("main_minus_full", MAIN, "full"),
    ("gc_minus_full", "full_gc", "full"),
    ("det_minus_full", DET, "full"),
    ("learned_minus_prior", MAIN, PR),
    ("struct_minus_main", ST, MAIN),
    ("structw_minus_main", STW, MAIN),
    ("structw_minus_struct", STW, ST),
)


def succ_matrix(runs, arm):
    return np.array([[o == "success" for o in r[arm]["outcomes"]] for r in runs], float)


def paired(runs, a, b):
    w = l = 0
    for r in runs:
        for x, y in zip(r[a]["outcomes"], r[b]["outcomes"], strict=True):
            w += x == "success" and y != "success"
            l += x != "success" and y == "success"
    return w, l


def boot(stat, mats, n_ep):
    rng = np.random.default_rng(BOOT_SEED)
    vals = []
    for _ in range(N_BOOT):
        idx = rng.integers(0, n_ep, n_ep)
        vals.append(stat({k: m[:, idx] for k, m in mats.items()}))
    lo, hi = np.percentile(vals, [2.5, 97.5])
    return float(lo), float(hi)


def diff(runs, mats, n_ep, a, b):
    w, l = paired(runs, a, b)
    return {"a": a, "b": b, "value": float(mats[a].mean() - mats[b].mean()),
            "ci": boot(lambda m: m[a].mean() - m[b].mean(), mats, n_ep), "paired": [w, l]}


def judge(res: dict, expect: str) -> dict:
    runs = sorted(res["runs"], key=lambda r: r["seed"])
    if res["args"]["episodes_from"] != expect:
        raise RuntimeError(f"结果来自 {res['args']['episodes_from']}，不是 {expect}")
    n_want, s_want = EXPECT[expect]
    if [r["seed"] for r in runs] != list(range(s_want)):
        raise RuntimeError("种子不是 0、1、2")
    for a in ARMS:
        if any(a not in r for r in runs):
            raise RuntimeError(f"缺臂 {a}")
        if any(len(r[a]["outcomes"]) != n_want for r in runs):
            raise RuntimeError(f"{a} 不是每个种子 {n_want} 个回合")
    mats = {a: succ_matrix(runs, a) for a in ARMS}
    if any(m.shape != (s_want, n_want) for m in mats.values()):
        raise RuntimeError(f"各臂要 {s_want} 个种子 × {n_want} 个回合")
    n_ep = n_want
    s = {a: float(m.mean()) for a, m in mats.items()}
    rate = {a: {k: float(np.mean([r[a][k] for r in runs])) for k in ("success", "collision", "timeout")} for a in ARMS}
    ve = {a: float(np.mean([r[a]["near_vel_err_median"] for r in runs])) for a in ("full", "full_gc", DET, MAIN)}
    v = {"expect": expect, "n_seeds": len(runs), "n_episodes": n_ep, "success": s, "outcomes": rate, "vel_err": ve,
         "repro_t11d2_full_first20": [r.get("repro_t11d2_full_first20") for r in runs], "gates": {}, "report": {}}
    g = v["gates"]
    g["G1_ratio_struct"] = {"value": s[MAIN] / s[ST], "ci": boot(lambda m: m[MAIN].mean() / m[ST].mean(), mats, n_ep), "threshold": 0.85}
    g["G1_ratio_struct"]["pass"] = bool(g["G1_ratio_struct"]["value"] >= 0.85)
    g["G2_ratio_shift"] = {"value": s[SH] / s[MAIN], "ci": boot(lambda m: m[SH].mean() / m[MAIN].mean(), mats, n_ep), "threshold": 0.95}
    g["G2_ratio_shift"]["pass"] = bool(g["G2_ratio_shift"]["value"] >= 0.95)
    g["G3_detection_same_planner"] = diff(runs, mats, n_ep, MAIN, DET) | {"threshold": 0.05}
    g["G4_vel_ratio_same_planner"] = {"value": ve[MAIN] / ve[DET], "threshold": 0.75}
    g["G4_vel_ratio_same_planner"]["pass"] = bool(g["G4_vel_ratio_same_planner"]["value"] <= 0.75)
    g["G5_repairs"] = diff(runs, mats, n_ep, MAIN, "full_gc") | {"threshold": 0.05}
    for k in ("G3_detection_same_planner", "G5_repairs"):
        g[k]["pass"] = bool(g[k]["value"] >= 0.05 and g[k]["ci"][0] > 0)
    v["pass"] = all(x["pass"] for x in g.values())
    rp = v["report"]
    for key, a, b in REPORT_DIFFS:
        rp[key] = diff(runs, mats, n_ep, a, b)
        rp[key]["collision_delta"] = rate[a]["collision"] - rate[b]["collision"]
        rp[key]["timeout_delta"] = rate[a]["timeout"] - rate[b]["timeout"]
    rp["main_over_oracle"] = s[MAIN] / s["oracle"]
    rp["struct_over_oracle"] = s[ST] / s["oracle"]
    rp["main_over_structw"] = s[MAIN] / s[STW]
    rp["look_frac"] = {a: float(np.mean([r[a].get("look_frac", float("nan")) for r in runs])) for a in (DET, MAIN, SH, PR, STW)}
    rp["lag_frac"] = {a: float(np.mean([r[a].get("lag_frac", float("nan")) for r in runs])) for a in (DET, MAIN, SH, PR, STW)}
    return v


def _walk(a, b, path, bad):
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        if len(a) != len(b):
            bad.append(f"{path}: len {len(a)} vs {len(b)}")
        else:
            for i, (x, y) in enumerate(zip(a, b)):
                _walk(x, y, f"{path}[{i}]", bad)
        return
    if isinstance(a, dict):
        if set(a) != set(b):
            bad.append(f"{path}: keys {sorted(set(a) ^ set(b))}")
        for k in a.keys() & b.keys():
            _walk(a[k], b[k], f"{path}.{k}", bad)
    elif isinstance(a, list):
        if len(a) != len(b):
            bad.append(f"{path}: len {len(a)} vs {len(b)}")
        else:
            for i, (x, y) in enumerate(zip(a, b)):
                _walk(x, y, f"{path}[{i}]", bad)
    elif isinstance(a, float):
        if a != b:
            bad.append(f"{path}: {a!r} != {b!r}")
    elif a != b:
        bad.append(f"{path}: {a!r} != {b!r}")


def official(res, expect):
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / "results.json"
        out = Path(d) / "verdict.json"
        src.write_text(json.dumps(res))
        p = subprocess.run([str(PY), str(JUDGE), "--results", str(src), "--expect", expect, "--out", str(out)],
                           cwd=ROOT, capture_output=True, text=True)
        if p.returncode != 0:
            raise RuntimeError(p.stderr or p.stdout)
        return json.loads(out.read_text())


def pack(expect, n, seeds, outcomes, collision, timeout, vel, look=0.2, lag=0.1):
    """outcomes[arm][seed] 是 'success' / 'collision' 列表。"""
    runs = []
    for s in seeds:
        row = {"seed": s, "repro_t11d2_full_first20": True if s == 0 else None}
        for a in ARMS:
            oc = outcomes[a][s]
            row[a] = {"outcomes": oc,
                      "success": oc.count("success") / len(oc),
                      "collision": collision[a][s], "timeout": timeout[a][s],
                      "near_vel_err_median": vel[a][s],
                      "look_frac": look, "lag_frac": lag}
        runs.append(row)
    return {"runs": runs, "args": {"episodes_from": expect}}


def fill(n, pattern):
    """pattern(seed, ep) -> outcome。三个种子。"""
    return {a: [[pattern(a, s, i) for i in range(n)] for s in range(3)] for a in ARMS}


def base_pattern(arm, seed, i):
    return "success"


def scenario_flat():
    """全部成功。G1=1，G2=1，G3=0（下界 0，不过），G4 另设，G5=0。"""
    n = EXPECT["b2-dev"][0]
    oc = fill(n, lambda a, s, i: "success")
    col = {a: [0.0, 0.0, 0.0] for a in ARMS}
    to = {a: [0.0, 0.0, 0.0] for a in ARMS}
    vel = {a: [1.0, 1.0, 1.0] for a in ARMS}
    vel[MAIN] = [0.75, 0.75, 0.75]
    return pack("b2-dev", n, [0, 1, 2], oc, col, to, vel)


def scenario_exact():
    """G1 恰好 0.85，G4 恰好 0.75；G3、G5 的点估计恰好 0.05，差异摊在 15 个回合上。"""
    n = 100
    cells = [(s, i) for s in range(3) for i in range(n)]  # 300
    m_fail = set(cells[255:])            # M 成功 255/300 = 0.85；失败都在种子 2 的后段
    def bit(arm, seed, i):
        key = (seed, i)
        if arm == ST:
            return "success"
        if arm == MAIN:
            return "collision" if key in m_fail else "success"
        if arm == SH:
            return "collision" if key in m_fail else "success"  # 与 M 相同，G2 = 1；G2 另测
        if arm == DET:
            # M 已有 45 个失败。D 在这 45 个上同样失败，再在种子 0 的前 15 个回合失败。
            # 这些回合上 M 成功，所以 M − D = 15/300 = 0.05。
            return "collision" if key in m_fail or (seed == 0 and i < 15) else "success"
        if arm == "full_gc":
            return "collision" if key in m_fail or (seed == 1 and i < 15) else "success"
        return "success"
    oc = fill(n, bit)
    col = {a: [0.1, 0.2, 0.0] for a in ARMS}
    to = {a: [0.0, 0.0, 0.05] for a in ARMS}
    vel = {a: [1.0, 1.0, 1.0] for a in ARMS}
    vel[MAIN] = [0.75, 0.75, 0.75]
    vel[DET] = [1.0, 1.0, 1.0]
    return pack("b2-dev", n, [0, 1, 2], oc, col, to, vel)


def scenario_g2_exact():
    n = 100
    cells = [(s, i) for s in range(3) for i in range(n)]
    sh_fail = set(cells[285:])  # 15 failures, 0.95 if M is all success

    def bit(arm, seed, i):
        if arm == SH:
            return "collision" if (seed, i) in sh_fail else "success"
        return "success"
    oc = fill(n, bit)
    col = {a: [0.0, 0.0, 0.0] for a in ARMS}
    to = {a: [0.0, 0.0, 0.0] for a in ARMS}
    vel = {a: [1.0, 1.0, 1.0] for a in ARMS}
    vel[MAIN] = [0.5, 0.5, 0.5]
    return pack("b2-dev", n, [0, 1, 2], oc, col, to, vel)


def scenario_just_miss():
    """G1 用 254/300 < 0.85；G4 用比 0.75 高 1 ulp；G3 点估计 14/300 < 0.05。"""
    n = 100
    cells = [(s, i) for s in range(3) for i in range(n)]
    m_fail = set(cells[254:])

    def bit(arm, seed, i):
        key = (seed, i)
        if arm == MAIN:
            return "collision" if key in m_fail else "success"
        if arm == DET:
            # 与 M 同样的 46 个失败，再加种子 0 的前 14 个回合。M − D = 14/300 < 0.05。
            return "collision" if key in m_fail or (seed == 0 and i < 14) else "success"
        if arm == "full_gc":
            return "success"
        return "success"
    oc = fill(n, bit)
    col = {a: [0.0, 0.0, 0.0] for a in ARMS}
    to = {a: [0.0, 0.0, 0.0] for a in ARMS}
    hi = float(np.nextafter(0.75, 2.0))
    vel = {a: [1.0, 1.0, 1.0] for a in ARMS}
    vel[MAIN] = [hi, hi, hi]
    vel[DET] = [1.0, 1.0, 1.0]
    return pack("b2-dev", n, [0, 1, 2], oc, col, to, vel)


def scenario_ci_zero():
    """种子 0：回合 0–57 是 M 胜，58–99 是 D 胜。净胜 16 格，点估计过 0.05；反向回合把区间下界拉到 0 或以下。"""
    n = 100
    def bit(arm, seed, i):
        if seed != 0:
            return "success"
        if arm == DET and i < 58:
            return "collision"
        if arm == MAIN and i >= 58:
            return "collision"
        return "success"
    oc = fill(n, bit)
    col = {a: [0.0] * 3 for a in ARMS}
    to = {a: [0.0] * 3 for a in ARMS}
    vel = {a: [1.0] * 3 for a in ARMS}
    vel[MAIN] = [0.5] * 3
    return pack("b2-dev", n, [0, 1, 2], oc, col, to, vel)


def compare(name, res, expect):
    mine = judge(res, expect)
    theirs = official(res, expect)
    bad = []
    _walk(mine, theirs, name, bad)
    print(f"[{name}] gates " + ", ".join(
        f"{k}={g['value']:.6g}{' pass' if g['pass'] else ' FAIL'}" for k, g in mine["gates"].items()))
    if bad:
        print(f"[{name}] MISMATCH {len(bad)}")
        for line in bad[:12]:
            print("  ", line)
    else:
        print(f"[{name}] bit-identical")
    return bad


def expect_error(name, res, expect, text):
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / "results.json"
        out = Path(d) / "verdict.json"
        src.write_text(json.dumps(res))
        p = subprocess.run([str(PY), str(JUDGE), "--results", str(src), "--expect", expect, "--out", str(out)],
                           cwd=ROOT, capture_output=True, text=True)
    ok = p.returncode != 0 and text in (p.stderr + p.stdout)
    # independent must raise the same text
    try:
        judge(res, expect)
        ind = False
    except RuntimeError as e:
        ind = text in str(e)
    print(f"[guard {name}] official_rc={p.returncode} official_has={text in (p.stderr + p.stdout)} independent={ind}")
    return ok and ind


def main() -> int:
    bad = []
    bad += compare("flat", scenario_flat(), "b2-dev")
    exact = scenario_exact()
    bad += compare("exact-g1-g3-g4-g5", exact, "b2-dev")
    g2 = scenario_g2_exact()
    bad += compare("exact-g2", g2, "b2-dev")
    miss = scenario_just_miss()
    bad += compare("just-miss", miss, "b2-dev")
    ci0 = scenario_ci_zero()
    bad += compare("g3-ci-not-above-0", ci0, "b2-dev")

    mine = judge(exact, "b2-dev")
    g = mine["gates"]
    checks = [
        ("G1 == 0.85", g["G1_ratio_struct"]["value"] == 0.85 and g["G1_ratio_struct"]["pass"]),
        ("G4 == 0.75", g["G4_vel_ratio_same_planner"]["value"] == 0.75 and g["G4_vel_ratio_same_planner"]["pass"]),
        ("G3 15/300 lands under 0.05 and fails",
         g["G3_detection_same_planner"]["value"] < 0.05 and not g["G3_detection_same_planner"]["pass"]
         and g["G3_detection_same_planner"]["ci"][0] > 0),
        ("G5 15/300 lands under 0.05 and fails",
         g["G5_repairs"]["value"] < 0.05 and not g["G5_repairs"]["pass"]
         and g["G5_repairs"]["ci"][0] > 0),
    ]
    mine2 = judge(g2, "b2-dev")
    checks.append(("G2 == 0.95", mine2["gates"]["G2_ratio_shift"]["value"] == 0.95 and mine2["gates"]["G2_ratio_shift"]["pass"]))
    mine3 = judge(miss, "b2-dev")
    checks.append(("G1 just under fails", mine3["gates"]["G1_ratio_struct"]["value"] < 0.85 and not mine3["gates"]["G1_ratio_struct"]["pass"]))
    checks.append(("G4 just over fails", mine3["gates"]["G4_vel_ratio_same_planner"]["value"] > 0.75 and not mine3["gates"]["G4_vel_ratio_same_planner"]["pass"]))
    checks.append(("G3 just under fails", mine3["gates"]["G3_detection_same_planner"]["value"] < 0.05 and not mine3["gates"]["G3_detection_same_planner"]["pass"]))
    mine4 = judge(ci0, "b2-dev")
    # 比 15 格多 1 格：点估计越过 0.05，差异仍集中在种子 0 的开头，下界应 > 0。
    plus = json.loads(json.dumps(exact))
    for s in range(3):
        for i in range(16):
            plus["runs"][s][DET]["outcomes"][i] = "collision" if s == 0 else "success"
            plus["runs"][s]["full_gc"]["outcomes"][i] = "collision" if s == 1 else "success"
    # exact 已经让 D / full_gc 在 M 的 45 个失败上失败。上面只改了前 16 个回合，种子 0/1。
    # M 的失败在种子 2 的后段，不被这 16 个回合盖住。
    mine5 = judge(plus, "b2-dev")
    checks.append(("G3 16-cell point passes and lower>0",
                   mine5["gates"]["G3_detection_same_planner"]["value"] >= 0.05
                   and mine5["gates"]["G3_detection_same_planner"]["ci"][0] > 0
                   and mine5["gates"]["G3_detection_same_planner"]["pass"]))
    checks.append(("G5 16-cell point passes and lower>0",
                   mine5["gates"]["G5_repairs"]["value"] >= 0.05
                   and mine5["gates"]["G5_repairs"]["ci"][0] > 0
                   and mine5["gates"]["G5_repairs"]["pass"]))
    print(f"[repr plus G3] value={mine5['gates']['G3_detection_same_planner']['value']!r} "
          f"ci={tuple(mine5['gates']['G3_detection_same_planner']['ci'])!r} "
          f"pass={mine5['gates']['G3_detection_same_planner']['pass']}")
    checks.append(("G3 point over 0.05 but lower<=0 fails",
                   mine4["gates"]["G3_detection_same_planner"]["value"] >= 0.05
                   and mine4["gates"]["G3_detection_same_planner"]["ci"][0] <= 0
                   and not mine4["gates"]["G3_detection_same_planner"]["pass"]))
    for label, obj in (("exact", mine), ("ci0", mine4)):
        for key in ("G3_detection_same_planner", "G5_repairs"):
            x = obj["gates"][key]
            print(f"[repr {label} {key}] value={x['value']!r} ci={tuple(x['ci'])!r} pass={x['pass']}")
    for name, ok in checks:
        print(f"[threshold {name}] {'ok' if ok else 'FAIL'}")
        if not ok:
            bad.append(name)

    # 防呆：缺臂、回合数、种子、episodes_from
    good = scenario_flat()
    missing = json.loads(json.dumps(good))
    del missing["runs"][0]["oracle"]
    short = json.loads(json.dumps(good))
    short["runs"][0]["full"]["outcomes"] = short["runs"][0]["full"]["outcomes"][:-1]
    seeds = json.loads(json.dumps(good))
    seeds["runs"][2]["seed"] = 3
    wrong = json.loads(json.dumps(good))
    wrong["args"]["episodes_from"] = "b2-final"
    if not expect_error("缺臂", missing, "b2-dev", "缺臂 oracle"):
        bad.append("缺臂")
    if not expect_error("回合数", short, "b2-dev", "不是每个种子 100 个回合"):
        bad.append("回合数")
    if not expect_error("种子", seeds, "b2-dev", "种子不是 0、1、2"):
        bad.append("种子")
    if not expect_error("episodes_from", wrong, "b2-dev", "不是 b2-dev"):
        bad.append("episodes_from")

    dev = json.loads(DEV.read_text())
    dev_mine = judge(dev, "b2-dev")
    dev_off = official(dev, "b2-dev")
    dev_bad = []
    _walk(dev_mine, dev_off, "dev", dev_bad)
    print(f"[dev] {'bit-identical' if not dev_bad else 'MISMATCH ' + str(len(dev_bad))}")
    for line in dev_bad[:8]:
        print("  ", line)
    published = json.loads(VERDICT.read_text())
    pub_bad = []
    _walk(dev_mine, published, "dev-vs-published", pub_bad)
    print(f"[dev vs published verdict.json] {'bit-identical' if not pub_bad else 'MISMATCH ' + str(len(pub_bad))}")
    for line in pub_bad[:8]:
        print("  ", line)
    bad += dev_bad + pub_bad

    out = Path(__file__).resolve().parent / "recompute_summary.json"
    summary = {
        "dev_pass": dev_mine["pass"],
        "dev_gates": {k: {"value": g["value"], "ci": g.get("ci"), "pass": g["pass"], "paired": g.get("paired")}
                      for k, g in dev_mine["gates"].items()},
        "mismatches": bad,
    }
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    print("wrote", out)
    return 0 if not bad else 1


if __name__ == "__main__":
    # Avoid judging dev three times: patch main's last block by computing once in a wrapper.
    raise SystemExit(main())
