#!/usr/bin/env python3
"""A39 独立复算。不 import judge_b，也不 import b_freeze。

从 dev/results.json 重算四条门（点估计、配对、按回合整簇重抽样）。
另做 G3 放宽的把握模拟、T11g-3 种子 0 核对、预登记 §5 数字检索。
"""
from __future__ import annotations

import ast
import json
import math
import re
from pathlib import Path

import numpy as np

ROOT = Path("/Users/mac/AinerWorkFlow/AinerZero")
DC = ROOT / "reports" / "V9-DIRECTION-CHECK"
DEV = DC / "B-I2R" / "dev" / "results.json"
VERDICT = DC / "B-I2R" / "dev" / "verdict.json"
HERE = Path(__file__).resolve().parent
N_BOOT, BOOT_SEED = 4000, 0
MAIN = "full_gc"


def succ_matrix(runs, arm):
    return np.array([[1.0 if o == "success" else 0.0 for o in r[arm]["outcomes"]] for r in runs])


def paired(runs, a, b):
    w = l = 0
    for r in runs:
        for x, y in zip(r[a]["outcomes"], r[b]["outcomes"]):
            if x == "success" and y != "success":
                w += 1
            elif x != "success" and y == "success":
                l += 1
    return w, l


def boot_ci(stat, mats, n_ep, n_boot=N_BOOT, seed=BOOT_SEED):
    rng = np.random.default_rng(seed)
    vals = np.empty(n_boot)
    for i in range(n_boot):
        idx = rng.integers(0, n_ep, n_ep)
        vals[i] = stat({k: m[:, idx] for k, m in mats.items()})
    lo, hi = np.percentile(vals, [2.5, 97.5])
    return float(lo), float(hi), vals


def judge_like(res, main):
    runs = res["runs"]
    shift, prior = main + "_shift", main + "_prior"
    arms = [a for a in ("struct90m", "full", main, shift, prior, "oracle") if a in runs[0]]
    mats = {a: succ_matrix(runs, a) for a in arms}
    n_ep = mats[main].shape[1]
    if any(m.shape != mats[main].shape for m in mats.values()):
        raise RuntimeError("各臂回合数不一致")
    success = {a: float(m.mean()) for a, m in mats.items()}
    vel = {a: float(np.mean([r[a]["near_vel_err_median"] for r in runs])) for a in ("full", main)}
    g1 = success[main] / success["struct90m"]
    g1_ci = boot_ci(lambda m: m[main].mean() / m["struct90m"].mean(), mats, n_ep)[:2]
    g2 = success[shift] / success[main]
    g2_ci = boot_ci(lambda m: m[shift].mean() / m[main].mean(), mats, n_ep)[:2]
    w, l = paired(runs, main, "full")
    g3 = success[main] - success["full"]
    g3_ci = boot_ci(lambda m: m[main].mean() - m["full"].mean(), mats, n_ep)[:2]
    g4 = vel[main] / vel["full"]
    gates = {
        "G1_ratio_struct": {"value": g1, "ci": g1_ci, "pass": bool(g1 >= 0.85), "threshold": 0.85},
        "G2_ratio_shift": {"value": g2, "ci": g2_ci, "pass": bool(g2 >= 0.95), "threshold": 0.95},
        "G3_gain_vs_full": {
            "value": g3, "ci": g3_ci, "paired": [w, l],
            "pass": bool(g3 >= 0.05 and g3_ci[0] > 0), "threshold": 0.05,
        },
        "G4_vel_ratio": {"value": g4, "pass": bool(g4 <= 0.75), "threshold": 0.75},
    }
    return {"n_seeds": len(runs), "n_episodes": int(n_ep), "success": success, "vel_err": vel, "gates": gates}


def flags(arm):
    return {
        "vel": "_v" in arm.replace("_vp", ""),
        "use4": "_v4" in arm,
        "tp": arm.endswith("_tp"),
        "kf": "_kf" in arm,
        "kfp": "_kfp" in arm,
        "s90": "_s90" in arm,
        "vp": ("_vp" in arm) or ("_kf" in arm),
        "gmode": "_g" in arm,
        "gcl": "_gc" in arm,
        "shift": arm.endswith("_shift"),
        "prior": arm.endswith("_prior"),
    }


def gain_ci(path, a, b):
    res = json.loads(Path(path).read_text())
    runs = res["runs"]
    mats = {a: succ_matrix(runs, a), b: succ_matrix(runs, b)}
    n_ep = mats[a].shape[1]
    value = float(mats[a].mean() - mats[b].mean())
    ci = boot_ci(lambda m: m[a].mean() - m[b].mean(), mats, n_ep)[:2]
    w, l = paired(runs, a, b)
    shift = a + "_shift"
    extra = {}
    if shift in runs[0]:
        mats[shift] = succ_matrix(runs, shift)
        extra["shift_ratio"] = float(mats[shift].mean() / mats[a].mean())
        extra["shift_ci"] = boot_ci(lambda m: m[shift].mean() / m[a].mean(), mats, n_ep)[:2]
    return {"value": value, "ci": ci, "paired": [w, l], "n_episodes": int(n_ep), **extra}


def arm_rate(path, arm):
    res = json.loads(Path(path).read_text())
    mats = succ_matrix(res["runs"], arm)
    per = [float(np.mean([o == "success" for o in r[arm]["outcomes"]])) for r in res["runs"]]
    return {"mean": float(mats.mean()), "per_seed": per, "n": int(mats.shape[1]), "seeds": len(res["runs"])}


def power_from_dev(mats):
    """把 dev 的回合整簇重抽到 300，再把「两边都失败」按固定概率改成主臂成功，使期望增益约 +0.08。

    full 的结果不动。这样保留 dev 里主臂与 full 的正相关，只把主臂的边际成功率抬高。
    """
    full = mats["full"]
    main = mats["full_gc"]
    base = float(main.mean() - full.mean())
    p_neither = float(((full < 0.5) & (main < 0.5)).mean())
    target = 0.08
    lift = target - base
    q = lift / p_neither
    rng = np.random.default_rng(0)
    n_sim, n_ep, n_src = 2000, 300, full.shape[1]
    ep_idx = rng.integers(0, n_src, size=(n_sim, n_ep))
    full_s = np.moveaxis(full[:, ep_idx], 0, 1)
    main_s = np.moveaxis(main[:, ep_idx], 0, 1)
    neither = (full_s < 0.5) & (main_s < 0.5)
    flip = (rng.random(full_s.shape) < q) & neither
    main_s = np.where(flip, 1.0, main_s)
    gain = main_s.mean(axis=(1, 2)) - full_s.mean(axis=(1, 2))
    win = ((main_s > 0.5) & (full_s < 0.5)).sum(axis=(1, 2))
    loss = ((main_s < 0.5) & (full_s > 0.5)).sum(axis=(1, 2))
    ratio = win / np.maximum(loss, 1)
    # 区间下界：前 300 个模拟各做 1000 次回合簇重抽样
    n_ci, n_boot = 300, 1000
    lo = np.empty(n_ci)
    for i in range(n_ci):
        bidx = rng.integers(0, n_ep, size=(n_boot, n_ep))
        mb = main_s[i][:, bidx]
        fb = full_s[i][:, bidx]
        diffs = mb.mean(axis=(0, 2)) - fb.mean(axis=(0, 2))
        lo[i] = np.percentile(diffs, 2.5)
    # 正态外推：用 dev 这次 4000 次区间的半宽，按回合数从 100 收到 300
    return {
        "assumption": "dev 回合有放回抽到 300；两边都失败的试次以概率 q 改成主臂成功；full 不变",
        "base_gain": base,
        "p_neither": p_neither,
        "q_flip_neither": q,
        "mean_gain": float(gain.mean()),
        "mean_ratio": float(np.mean(ratio)),
        "median_ratio": float(np.median(ratio)),
        "p_ratio_ge_2": float(np.mean(win >= 2 * loss)),
        "p_point_ge_0.05": float(np.mean(gain >= 0.05)),
        "p_ci_lo_gt_0": float(np.mean(lo > 0)),
        "n_sim": n_sim,
        "n_ci": n_ci,
        "n_boot_inner": n_boot,
    }


def normal_power(g3_ci, n_from, n_to, mean):
    half = (g3_ci[1] - g3_ci[0]) / 2
    se = (half / 1.96) / math.sqrt(n_to / n_from)
    half_to = half / math.sqrt(n_to / n_from)

    def phi(z):
        return 0.5 * (1.0 + math.erf(z / math.sqrt(2)))

    return {
        "dev_halfwidth": half,
        "se_at_300": se,
        "halfwidth_at_300": half_to,
        "p_point_ge_0.05": phi((mean - 0.05) / se),
        "p_ci_lo_gt_0": phi((mean - half_to) / se),
    }


def repro_seed0():
    new = json.loads((DC / "B-I2R" / "repro-t11g3" / "results.json").read_text())
    old = json.loads((DC / "T10" / "t11g3" / "results.json").read_text())
    nr = next(r for r in new["runs"] if r["seed"] == 0)
    ol = next(r for r in old["runs"] if r["seed"] == 0)
    out = {"new_seeds": [r["seed"] for r in new["runs"]], "arms_in_new": [k for k in nr if k.startswith("full") or k in ("oracle", "struct90m")]}
    for arm in ("full_gc", "full", "struct90m", "oracle"):
        if arm not in nr or arm not in ol:
            out[arm] = "缺臂"
            continue
        same = nr[arm]["outcomes"] == ol[arm]["outcomes"]
        nv = nr[arm].get("near_vel_err_median")
        ov = ol[arm].get("near_vel_err_median")
        out[arm] = {
            "outcomes_equal": same,
            "n": len(nr[arm]["outcomes"]),
            "new_median": nv,
            "old_median": ov,
            "median_abs_diff": None if nv is None or ov is None else abs(nv - ov),
            "median_equal_6dp": None if nv is None or ov is None else round(nv, 6) == round(ov, 6),
        }
    return out


def resolve_module(name):
    if name.startswith("ainerzero."):
        base = ROOT / "src" / Path(*name.split("."))
        for cand in (base.with_suffix(".py"), base / "__init__.py"):
            if cand.exists():
                return cand
        return None
    top = name.split(".")[0]
    for folder in (DC / "T10", DC / "T5", DC / "T4", DC / "B-I2R"):
        cand = folder / f"{top}.py"
        if cand.exists():
            return cand
    return None


def imported_names(path):
    tree = ast.parse(path.read_text())
    module_level, function_level = [], []

    def walk(node, inside_fn):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                walk(child, True)
                continue
            if isinstance(child, ast.Import):
                for alias in child.names:
                    (function_level if inside_fn else module_level).append((alias.name, child.lineno))
            elif isinstance(child, ast.ImportFrom) and child.module:
                (function_level if inside_fn else module_level).append((child.module, child.lineno))
            else:
                walk(child, inside_fn)

    walk(tree, False)
    return module_level, function_level


def closure_report(manifest_paths):
    manifest = {str(Path(p)) for p in manifest_paths}
    seen = set()
    missing_module = []
    function_only = []

    def add_module(path):
        rel = str(path.relative_to(ROOT))
        if rel in seen:
            return
        seen.add(rel)
        mods, fns = imported_names(path)
        for name, lineno in mods:
            dest = resolve_module(name)
            if dest is None:
                continue
            add_module(dest)
        for name, lineno in fns:
            dest = resolve_module(name)
            if dest is None:
                continue
            function_only.append({"importer": rel, "module": name, "line": lineno,
                                  "file": str(dest.relative_to(ROOT)),
                                  "in_manifest": str(dest.relative_to(ROOT)) in manifest})

    add_module(DC / "T10" / "t11e2.py")
    # LAZY：student 只在函数里导入，清单生成时会额外导入
    student = ROOT / "src/ainerzero/v9/experiments/s5/student.py"
    add_module(student)
    static = seen
    not_in_manifest = sorted(static - manifest)
    not_in_static = sorted(manifest - static)
    fn_missing = [x for x in function_only if not x["in_manifest"]]
    # 清单里每个文件的函数内导入再扫一遍。import t11e2 不会执行这些函数。
    in_manifest_fn = []
    for rel in sorted(manifest):
        path = ROOT / rel
        if path.suffix != ".py" or not path.exists():
            continue
        _, fns = imported_names(path)
        for name, lineno in fns:
            dest = resolve_module(name)
            if dest is None:
                continue
            dest_rel = str(dest.relative_to(ROOT))
            if dest_rel not in manifest:
                in_manifest_fn.append({"importer": rel, "module": name, "line": lineno, "file": dest_rel})
    return {
        "static_plus_student": len(static),
        "manifest": len(manifest),
        "static_missing_from_manifest": not_in_manifest,
        "manifest_not_reached_by_static_plus_student": not_in_static,
        "function_imports_missing_from_manifest": fn_missing,
        "function_imports_inside_manifest_files_missing": in_manifest_fn,
    }


def grep_section5():
    blob = "\n".join(
        p.read_text() for p in (
            DC / "B-I2R" / "dev" / "log.txt",
            DC / "B-I2R" / "dev" / "verdict.json",
            DC / "B-I2R" / "dev.stdout",
        )
    )
    needles = [
        "1.000", "0.840", "0.84", "0.747", "0.7466666666666667", "0.783", "0.7833333333333333",
        "0.793", "0.7933333333333333", "0.803", "0.8033333333333333",
        "0.933", "0.875", "0.988", "1.013", "0.952", "1.079", "+0.037", "-0.020", "0.093",
        "39 比 28", "0.489", "305s", "306s", "4.3s", "4.2s", "3132s",
        "0.8754863813229572", "0.9883720930232558", "0.9523762094479227", "1.0790754021104394",
        "-0.019999999999999907", "0.09333333333333327", "0.48869222850970107",
    ]
    return {s: (s in blob) for s in needles}


def timings(log_text):
    model = [float(x) for x in re.findall(r"就绪；(\d+)s", log_text)]
    arms = {}
    for arm in ("oracle", "struct90m", "full", "full_gc", "full_gc_shift", "full_gc_prior"):
        arms[arm] = [float(x) for x in re.findall(rf"\[s\d {arm}\].*\((\d+\.?\d*)s\)", log_text)]
    means = {a: float(np.mean(v)) for a, v in arms.items()}
    per_seed_100 = float(np.mean(model) + sum(means.values()))
    per_seed_300 = float(np.mean(model) + 3 * sum(means.values()))
    return {"model_s": model, "arm_means_s": means, "per_seed_100": per_seed_100,
            "per_seed_300": per_seed_300, "three_seeds_300": 3 * per_seed_300}


def main():
    dev = json.loads(DEV.read_text())
    official = json.loads(VERDICT.read_text())
    got = judge_like(dev, MAIN)
    diffs = {}
    for name, gate in got["gates"].items():
        src = official["gates"][name]
        diffs[name] = {
            "value_abs": abs(gate["value"] - src["value"]),
            "value_equal": gate["value"] == src["value"],
            "pass_equal": gate["pass"] == src["pass"],
        }
        if "ci" in gate:
            diffs[name]["ci_abs"] = [abs(gate["ci"][0] - src["ci"][0]), abs(gate["ci"][1] - src["ci"][1])]
        if "paired" in gate:
            diffs[name]["paired_equal"] = gate["paired"] == src["paired"]
    for arm, val in got["success"].items():
        diffs.setdefault("success", {})[arm] = abs(val - official["success"][arm])
    vrow = json.loads((DC / "T5" / "t11e1b" / "results.json").read_text())["runs"]
    heads = sorted({r.get("head") for r in vrow})
    manifest = (HERE / "evidence" / "manifest-files.txt").read_text().splitlines()[1:]
    t11g3 = gain_ci(DC / "T10" / "t11g3" / "results.json", "full_gc", "full")
    t11g2_path = DC / "T10" / "t11g2" / "results.json"
    t11g2 = gain_ci(t11g2_path, "full_g", "full") if t11g2_path.exists() else None
    a2 = arm_rate(DC / "T10" / "a2-gap" / "results.json", "full_gc")
    t11d2 = arm_rate(DC / "T10" / "t11d2" / "results.json", "full")
    mats = {a: succ_matrix(dev["runs"], a) for a in ("full", "full_gc")}
    g3_ci = got["gates"]["G3_gain_vs_full"]["ci"]
    out = {
        "gates": got,
        "diff_vs_verdict": diffs,
        "max_value_abs": max(d["value_abs"] for d in diffs.values() if "value_abs" in d),
        "max_ci_abs": max(x for d in diffs.values() if "ci_abs" in d for x in d["ci_abs"]),
        "arm_flags": {a: flags(a) for a in ("full", "full_gc", "struct90m", "oracle", "full_gc_shift", "full_gc_prior")},
        "t11e1b_head": heads,
        "repro_seed0": repro_seed0(),
        "t11g3_gain": t11g3,
        "t11g2_full_g_vs_full": t11g2,
        "a2_full_gc": a2,
        "t11d2_full": t11d2,
        "a2_minus_t11d2": a2["mean"] - t11d2["mean"],
        "power_resample": power_from_dev(mats),
        "power_normal": normal_power(g3_ci, got["n_episodes"], 300, 0.08),
        "closure": closure_report(manifest),
        "section5_grep": grep_section5(),
        "timings": timings((DC / "B-I2R" / "dev" / "log.txt").read_text()),
        "artifacts_expected_full_gc": [
            f"T5/t11c1b/ckpt/detb-s{s}.safetensors" for s in (0, 1, 2)
        ] + [
            f"T5/t11e1b/ckpt/detv-s{s}.safetensors" for s in (0, 1, 2)
        ] + [
            f"T5/t11g-b/ckpt/detg-s{s}.safetensors" for s in (0, 1, 2)
        ] + [
            "T5/t11c1c/results.json", "T5/t11e1b/results.json", "T5/t11g-b/results.json",
            "T5/t11g3/results.json", "T10/t11d2/results.json",
        ],
    }
    (HERE / "recompute_metrics.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print("value_abs", out["max_value_abs"], "ci_abs", out["max_ci_abs"])
    print("G3", got["gates"]["G3_gain_vs_full"])
    print("power", out["power_resample"]["p_ratio_ge_2"], out["power_resample"]["p_point_ge_0.05"], out["power_resample"]["p_ci_lo_gt_0"], "ratio", out["power_resample"]["mean_ratio"])
    print("normal", out["power_normal"])
    print("t11g3", t11g3)
    print("t11g2", t11g2)
    print("a2-d2", out["a2_minus_t11d2"], a2["mean"], t11d2["mean"])
    print("repro", out["repro_seed0"])
    print("heads", heads)
    print("closure missing", out["closure"]["static_missing_from_manifest"])
    print("manifest extra", out["closure"]["manifest_not_reached_by_static_plus_student"])
    print("fn missing", out["closure"]["function_imports_missing_from_manifest"])
    print("fn inside", out["closure"]["function_imports_inside_manifest_files_missing"])
    print("timings", out["timings"])
    print("grep misses", [k for k, v in out["section5_grep"].items() if not v])


if __name__ == "__main__":
    main()
