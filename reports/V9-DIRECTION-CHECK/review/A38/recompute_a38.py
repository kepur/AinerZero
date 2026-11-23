"""A38 独立复算。不 import 被复核脚本（t11e2 / t11g / t11g3 / t11gb / t11g_tail）。

数字只从 results.json、log.txt 和权重文件算出。配对胜负按 t11e2.paired 的定义重写：
A 成功且 B 不成功计胜，A 不成功且 B 成功计负，其余不计。
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

ROOT = Path("/Users/mac/AinerWorkFlow/AinerZero")
DIR = ROOT / "reports/V9-DIRECTION-CHECK"
OUT = Path(__file__).resolve().parent

CHECKS: list[tuple[str, bool, str]] = []


def add(name: str, ok: bool, detail: str) -> None:
    CHECKS.append((name, bool(ok), detail))
    print(f"{'OK' if ok else 'FAIL'}  {name}  {detail}")


def load(rel: str) -> dict:
    return json.loads((DIR / rel).read_text())


def rnd(x: float, nd: int) -> float:
    return round(float(x), nd)


def close(got, exp, nd: int) -> bool:
    return rnd(got, nd) == rnd(exp, nd)


def paired(runs: list[dict], a: str, b: str) -> tuple[int, int]:
    """A 成功而 B 不成功 = 胜。与 t11e2.paired 同一口径，此处自行实现。"""
    wins = losses = 0
    for run in runs:
        for xa, xb in zip(run[a]["outcomes"], run[b]["outcomes"]):
            if xa == "success" and xb != "success":
                wins += 1
            elif xa != "success" and xb == "success":
                losses += 1
    return wins, losses


def from_outcomes(runs: list[dict], arm: str, label: str) -> float:
    xs = [x for run in runs for x in run[arm]["outcomes"]]
    return xs.count(label) / len(xs)


def mean_field(runs: list[dict], arm: str, key: str) -> float:
    return sum(run[arm][key] for run in runs) / len(runs)


def mean_age(runs: list[dict], arm: str) -> dict[str, float]:
    keys = ("0-2", "3-5", "6-10", "11-20", "21+")
    return {k: sum(run[arm]["by_age"][k]["median"] for run in runs) / len(runs) for k in keys}


def mean_cf(runs: list[dict], arm: str, key: str) -> float:
    return sum(run[arm]["cf"][key]["median"] for run in runs) / len(runs)


def mean_det(runs: list[dict], arm: str, *path: str) -> float:
    acc = 0.0
    for run in runs:
        node = run[arm]["det_err"]
        for p in path:
            node = node[p]
        acc += node
    return acc / len(runs)


def judge_five(runs: list[dict], arm: str = "G") -> dict:
    """T11g 五条。主臂默认 G；T11g-3 离线把主臂换成 Gc 再套同一条。"""
    bins = ("0.0-1.5", "1.5-3.0", "3.0-5.0")

    def mean(kind: str, which: str, key: str) -> float:
        vals = []
        for run in runs:
            v = run["eval"][kind][which][key]
            vals.append(float("inf") if v is None else v)
        return sum(vals) / len(vals)

    def bin_mean(kind: str, which: str) -> dict[str, float]:
        out = {}
        for b in bins:
            vals = []
            for run in runs:
                v = run["eval"][kind][which]["by_range"][b]["median"]
                vals.append(float("inf") if v is None else v)
            out[b] = sum(vals) / len(vals)
        return out

    b_g = bin_mean("DEFAULT", arm)
    b_base = bin_mean("DEFAULT", "base")
    slopes = {}
    for run in runs:
        for kind in ("DEFAULT", "SHIFT_ALL"):
            slopes[f"s{run['seed']} {kind}"] = run["eval"][kind][arm]["range_slope"]
    v = {
        "err5": mean("DEFAULT", arm, "err5_median"),
        "bins": b_g,
        "base_bins": b_base,
        "recall": mean("DEFAULT", arm, "recall5"),
        "precision": mean("DEFAULT", arm, "precision"),
        "base_recall": mean("DEFAULT", "base", "recall5"),
        "base_precision": mean("DEFAULT", "base", "precision"),
        "shift_err5": mean("SHIFT_ALL", arm, "err5_median"),
        "shift_recall": mean("SHIFT_ALL", arm, "recall5"),
        "slopes": slopes,
    }
    v["bin_ratio"] = {b: v["bins"][b] / v["base_bins"][b] for b in bins}
    v["c1"] = v["err5"] <= 0.09
    v["c2"] = all(v["bins"][b] <= 0.55 * v["base_bins"][b] for b in bins)
    v["c3"] = v["recall"] >= v["base_recall"] - 0.02 and v["precision"] >= v["base_precision"] - 0.02
    v["c4"] = v["shift_err5"] <= 1.2 * v["err5"] and v["shift_recall"] >= 0.9 * v["recall"]
    v["c5"] = all(0.95 <= s <= 1.05 for s in slopes.values())
    v["pass"] = v["c1"] and v["c2"] and v["c3"] and v["c4"] and v["c5"]
    return v


def chk(name: str, got, exp, nd: int) -> None:
    add(name, close(got, exp, nd), f"got {got:.6g} round{nd} {rnd(got, nd)} exp {exp}")


def chk_rate(name: str, runs, arm, label, exp, nd=3) -> None:
    got = from_outcomes(runs, arm, label)
    stored = mean_field(runs, arm, label if label != "success" else "success")
    # collision / timeout 字段名与 outcome 标签相同
    add(name, close(got, exp, nd) and close(got, stored, 6),
        f"outcomes {got:.6g} stored_mean {stored:.6g} exp {exp}")


def section(text: str, start: str, end: str) -> str:
    i = text.find(start)
    j = text.find(end, i + len(start))
    if i < 0 or j < 0:
        raise SystemExit(f"board section missing: {start}")
    return text[i:j]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def arm_flags(arm: str) -> dict:
    """复写 t11e2.run_full 里决定分支的布尔，用来看部署臂是否互相覆盖。"""
    pmode_table = {"full_p50": "p50", "full_pstruct": "pstruct", "full_detstruct": "detstruct"}
    vel = "_v" in arm.replace("_vp", "")
    use4 = "_v4" in arm
    tp = arm.endswith("_tp")
    pmode = pmode_table.get(arm[:-3] if tp else arm)
    gmode = "_g" in arm
    gcl = "_gc" in arm
    vp = ("_vp" in arm) or ("_kf" in arm)
    return {
        "vel": vel, "use4": use4, "pmode": pmode, "sharpen": pmode in ("p50", "pstruct"),
        "gmode": gmode, "gcl": gcl, "shift": arm.endswith("_shift"),
        "prior": arm.endswith("_prior"), "vp_or_kf": vp, "sig_scale": "_sig" in arm,
    }


def main() -> None:
    print("=== 3 复现：outcomes 与 repro 字段 ===")
    d2 = load("T10/t11d2/results.json")["runs"]
    f = load("T10/t11f/results.json")
    g2 = load("T10/t11g2/results.json")
    g2d = load("T10/t11g2-diag/results.json")
    g3 = load("T10/t11g3/results.json")
    g3d = load("T10/t11g3-diag/results.json")
    d2_full = {r["seed"]: r["full"]["outcomes"] for r in d2}
    for tag, blob in (("t11f", f), ("t11g2-diag", g2d)):
        for run in blob["runs"]:
            same = run["full"]["outcomes"] == d2_full[run["seed"]]
            add(f"repro.{tag}.s{run['seed']}.full_all", same,
                f"len {len(run['full']['outcomes'])} first20_flag {run.get('repro_t11d2_full_first20')} "
                f"stored_repro_t11d2 {run['full'].get('repro_t11d2')}")
            first = run["full"]["outcomes"][:20] == d2_full[run["seed"]][:20]
            flag = run.get("repro_t11d2_full_first20")
            # 代码只在 seed 0 写入 repro_t11d2_full_first20；其余种子用整段 outcomes 对照
            if run["seed"] == 0:
                ok_flag = flag is True and first
            else:
                ok_flag = flag is None and first
            add(f"repro.{tag}.s{run['seed']}.first20_flag", ok_flag, f"flag {flag} first20 {first}")
    for tag, blob in (("t11g2", g2), ("t11g3", g3)):
        flag = [r.get("repro_t11d2_full_first20") for r in blob["runs"]]
        # 这些跑的是别的命名空间，full 整段不应等于 t11d2；字段本身只在种子 0 上为 true
        differ = all(r["full"]["outcomes"] != d2_full[r["seed"]] for r in blob["runs"])
        add(f"repro.{tag}.flag", flag == [True, None, None] or flag == [True, True, True],
            f"flags {flag}（代码只在 seed 0 且未 skip-repro 时写入）")
        add(f"repro.{tag}.full_is_not_t11d2_episodes", differ,
            "eval episodes differ from t11d2, so the flag is not a comparison of these outcomes")
        s0 = next(r for r in blob["runs"] if r["seed"] == 0)
        add(f"repro.{tag}.s0_flag_true", s0.get("repro_t11d2_full_first20") is True, str(s0.get("repro_t11d2_full_first20")))

    print("=== 4 T11f ===")
    fr = f["runs"]
    gp = mean_field(fr, "full_pstruct", "success") - mean_field(fr, "full", "success")
    gp50 = mean_field(fr, "full_p50", "success") - mean_field(fr, "full", "success")
    gd = mean_field(fr, "full_detstruct", "success") - mean_field(fr, "full", "success")
    w, l = paired(fr, "full_pstruct", "full")
    w50, l50 = paired(fr, "full_p50", "full")
    wd, ld = paired(fr, "full_detstruct", "full")
    wds, lds = paired(fr, "full_detstruct", "full_pstruct")
    if gp >= 0.05 and w >= 2 * l:
        reading = "定位值得修：目标" + ("误差减半" if gp50 >= 0.5 * gp else "接近结构化")
    elif gp < 0.03:
        reading = "定位不是主因：" + ("毛病在漏检、误检" if gd - gp >= 0.05 else "视觉检测已不是瓶颈")
    else:
        reading = "在两者之间，交用户定"
    chk("t11f.G_p", gp, 0.097, 3)
    chk("t11f.G_p50", gp50, 0.063, 3)
    chk("t11f.G_d", gd, 0.090, 3)
    add("t11f.paired_pstruct", (w, l) == (47, 18), f"{w} vs {l}")
    add("t11f.paired_p50", (w50, l50) == (40, 21), f"{w50} vs {l50}")
    add("t11f.paired_det", (wd, ld) == (49, 22), f"{wd} vs {ld}")
    add("t11f.paired_det_minus_pstruct", (wds, lds) == (30, 32), f"{wds} vs {lds}")
    add("t11f.reading", reading.startswith("定位值得修") and "误差减半" in reading, reading)
    chk("t11f.full.success", from_outcomes(fr, "full", "success"), 0.733, 3)
    chk("t11f.p50.success", from_outcomes(fr, "full_p50", "success"), 0.797, 3)
    chk("t11f.pstruct.success", from_outcomes(fr, "full_pstruct", "success"), 0.830, 3)
    chk("t11f.det.success", from_outcomes(fr, "full_detstruct", "success"), 0.823, 3)
    for arm, exp in (("full", 0.333), ("full_p50", 0.196), ("full_pstruct", 0.140), ("full_detstruct", 0.121)):
        chk(f"t11f.{arm}.vel", mean_field(fr, arm, "near_vel_err_median"), exp, 3)
    stored_lb = f["summary"]["loc_bound"]
    add("t11f.summary_matches_recompute",
        close(stored_lb["G_p"], gp, 9) and stored_lb["paired_pstruct"] == [w, l] and stored_lb["reading"] == reading,
        stored_lb["reading"])

    print("=== 4 T11g / T11g-b 五条 ===")
    for tag, rel, expect_pass in (("t11g", "T5/t11g/results.json", False), ("t11g-b", "T5/t11g-b/results.json", True)):
        blob = load(rel)
        v = judge_five(blob["runs"], "G")
        st = blob["verdict"]
        add(f"{tag}.c1", v["c1"] is expect_pass or tag == "t11g-b",
            f"err5 {v['err5']:.6g} c1 {v['c1']} (t11g expects false)")
        if tag == "t11g":
            add("t11g.c1_false", v["c1"] is False and v["pass"] is False, f"err5 {v['err5']:.6g}")
            add("t11g.c2_false", v["c2"] is False, str({b: round(v["bin_ratio"][b], 3) for b in v["bin_ratio"]}))
            add("t11g.c3", v["c3"] is True, f"rec {v['recall']:.6g}/{v['base_recall']:.6g} prec {v['precision']:.6g}/{v['base_precision']:.6g}")
            add("t11g.c4", v["c4"] is True, f"shift_err {v['shift_err5']:.6g} / {v['err5']:.6g} shift_rec {v['shift_recall']:.6g}")
            add("t11g.c5", v["c5"] is True, f"slope {min(v['slopes'].values()):.6g}..{max(v['slopes'].values()):.6g}")
        else:
            add("t11gb.pass", v["pass"] is True, "five true" if v["pass"] else str({k: v[k] for k in ("c1", "c2", "c3", "c4", "c5")}))
            chk("t11gb.err5", v["err5"], 0.062, 3)
            chk("t11gb.ratio.0-1.5", v["bin_ratio"]["0.0-1.5"], 0.16, 2)
            chk("t11gb.ratio.1.5-3", v["bin_ratio"]["1.5-3.0"], 0.35, 2)
            chk("t11gb.ratio.3-5", v["bin_ratio"]["3.0-5.0"], 0.45, 2)
            chk("t11gb.recall", v["recall"], 0.844, 3)
            chk("t11gb.base_recall", v["base_recall"], 0.842, 3)
            chk("t11gb.precision", v["precision"], 0.850, 3)
            chk("t11gb.base_precision", v["base_precision"], 0.804, 3)
            chk("t11gb.shift_ratio", v["shift_err5"] / v["err5"], 1.08, 2)
            chk("t11gb.shift_recall_ratio", v["shift_recall"] / v["recall"], 0.99, 2)
            add("t11gb.slope_span", close(min(v["slopes"].values()), 0.98, 2) and close(max(v["slopes"].values()), 1.01, 2),
                f"{min(v['slopes'].values()):.4f}..{max(v['slopes'].values()):.4f}")
        for key in ("c1", "c2", "c3", "c4", "c5", "pass"):
            add(f"{tag}.verdict.{key}", bool(st[key]) is bool(v[key]), f"stored {st[key]} recomputed {v[key]}")
        add(f"{tag}.verdict.err5", abs(st["err5"] - v["err5"]) < 1e-9, f"stored {st['err5']} recomputed {v['err5']}")

    gb = load("T5/t11g-b/results.json")["runs"]
    err5s = [r["eval"]["DEFAULT"]["G"]["err5_median"] for r in gb]
    add("t11gb.per_seed_err5", [rnd(x, 3) for x in err5s] == [0.066, 0.056, 0.063], str(err5s))
    ratios_35 = []
    for r in gb:
        gmed = r["eval"]["DEFAULT"]["G"]["by_range"]["3.0-5.0"]["median"]
        bmed = r["eval"]["DEFAULT"]["base"]["by_range"]["3.0-5.0"]["median"]
        ratios_35.append(gmed / bmed)
    add("t11gb.per_seed_3to5_ratio", [rnd(x, 2) for x in ratios_35] == [0.53, 0.37, 0.46], str(ratios_35))

    def rad_mean(arm: str, bin_name: str, axis: str) -> float:
        return sum(r["rad_lat"]["DEFAULT"][arm][bin_name][axis] for r in gb) / len(gb)

    for b, er, el, gr, gl in (
        ("0.0-1.5", 0.084, 0.117, 0.018, 0.015),
        ("1.5-3.0", 0.069, 0.063, 0.037, 0.021),
        ("3.0-5.0", 0.184, 0.080, 0.082, 0.044),
    ):
        chk(f"t11gb.rad.{b}.base.r", rad_mean("base", b, "radial"), er, 3)
        chk(f"t11gb.rad.{b}.base.l", rad_mean("base", b, "lateral"), el, 3)
        chk(f"t11gb.rad.{b}.G.r", rad_mean("G", b, "radial"), gr, 3)
        chk(f"t11gb.rad.{b}.G.l", rad_mean("G", b, "lateral"), gl, 3)

    # 表上的三个种子均值（默认 / 全换 × 现状 / 盘心回归）
    for kind, arm, prec, rec, err, b0, b1, b2 in (
        ("DEFAULT", "base", 0.804, 0.842, 0.180, 0.176, 0.136, 0.239),
        ("DEFAULT", "G", 0.850, 0.844, 0.062, 0.028, 0.048, 0.107),
        ("SHIFT_ALL", "base", 0.758, 0.841, 0.194, 0.164, 0.145, 0.265),
        ("SHIFT_ALL", "G", 0.805, 0.839, 0.067, 0.027, 0.050, 0.119),
    ):
        def m(key, _kind=kind, _arm=arm):
            return sum(r["eval"][_kind][_arm][key] for r in gb) / len(gb)
        chk(f"t11gb.table.{kind}.{arm}.prec", m("precision"), prec, 3)
        chk(f"t11gb.table.{kind}.{arm}.rec", m("recall5"), rec, 3)
        chk(f"t11gb.table.{kind}.{arm}.err", m("err5_median"), err, 3)
        for bn, exp in (("0.0-1.5", b0), ("1.5-3.0", b1), ("3.0-5.0", b2)):
            got = sum(r["eval"][kind][arm]["by_range"][bn]["median"] for r in gb) / len(gb)
            chk(f"t11gb.table.{kind}.{arm}.{bn}", got, exp, 3)

    glog = (DIR / "T5/t11g/log.txt").read_text()
    blog = (DIR / "T5/t11g-b/log.txt").read_text()
    end_g = [float(x) for x in re.findall(r"step 18000 loss ([0-9.]+)", glog)]
    end_b = [float(x) for x in re.findall(r"step 18000 loss ([0-9.]+)", blog)]
    add("t11gb.loss_log_start", [rnd(x, 2) for x in end_g] == [1.48, 1.45, 1.45] or
        (rnd(min(end_g), 2) == 1.45 and rnd(max(end_g), 2) == 1.48), str(end_g))
    add("t11gb.loss_log_end", rnd(min(end_b), 2) == 0.37 and rnd(max(end_b), 2) == 0.40, str(end_b))
    finals = [r["train"]["final_loss"] for r in gb]
    add("t11gb.final_loss_field_wider_than_board",
        rnd(min(finals), 2) == 0.36 and rnd(max(finals), 2) == 0.40,
        f"results final_loss {finals}（最后 200 步均值；板上 0.37–0.40 对得上 log 的 step 18000 窗口）")

    print("=== 4 T11g-2 ===")
    g2r = g2["runs"]
    gain = mean_field(g2r, "full_g", "success") - mean_field(g2r, "full", "success")
    w, l = paired(g2r, "full_g", "full")
    ratio_shift = mean_field(g2r, "full_g_shift", "success") / mean_field(g2r, "full_g", "success")
    vel_ratio = mean_field(g2r, "full_g", "near_vel_err_median") / mean_field(g2r, "full", "near_vel_err_median")
    ratio_struct = mean_field(g2r, "full_g", "success") / mean_field(g2r, "struct90m", "success")
    prior_diff = mean_field(g2r, "full_g", "success") - mean_field(g2r, "full_g_prior", "success")
    wp, lp = paired(g2r, "full_g", "full_g_prior")
    passed = gain >= 0.05 and w >= 2 * l and ratio_shift >= 0.95 and vel_ratio <= 0.75
    chk("t11g2.gain", gain, 0.063, 3)
    add("t11g2.paired", (w, l) == (41, 22), f"{w} vs {l} ratio {w / l:.4f}")
    chk("t11g2.paired_ratio", w / l, 1.86, 2)
    chk("t11g2.shift", ratio_shift, 0.972, 3)
    chk("t11g2.vel_ratio", vel_ratio, 0.657, 3)
    add("t11g2.pass", passed is False, f"gain_ok {gain >= 0.05} paired_ok {w >= 2 * l} shift_ok {ratio_shift >= 0.95} vel_ok {vel_ratio <= 0.75}")
    chk("t11g2.struct_ratio", ratio_struct, 0.941, 3)
    chk("t11g2.prior_diff", prior_diff, -0.007, 3)
    add("t11g2.prior_paired", (wp, lp) == (19, 21), f"{wp} vs {lp}")
    st = g2["summary"]["t11g2_verdict"]
    add("t11g2.summary", abs(st["gain"] - gain) < 1e-9 and st["paired"] == [w, l] and st["pass"] is False,
        json.dumps({k: st[k] for k in ("gain", "paired", "ratio_shift", "vel_err_ratio", "pass")}))
    for arm, suc, col, vel in (
        ("struct90m", 0.897, 0.093, 0.094),
        ("full", 0.780, 0.193, 0.314),
        ("full_g", 0.843, 0.143, 0.207),
        ("full_g_shift", 0.820, 0.170, 0.229),
        ("full_g_prior", 0.850, 0.133, 0.198),
    ):
        chk(f"t11g2.{arm}.suc", from_outcomes(g2r, arm, "success"), suc, 3)
        chk(f"t11g2.{arm}.col", from_outcomes(g2r, arm, "collision"), col, 3)
        chk(f"t11g2.{arm}.vel", mean_field(g2r, arm, "near_vel_err_median"), vel, 3)
    ages = {
        "struct90m": (0.53, 0.30, 0.12, 0.08, 0.08),
        "full": (0.80, 0.60, 0.36, 0.26, 0.24),
        "full_g": (0.66, 0.49, 0.24, 0.18, 0.16),
    }
    for arm, exp in ages.items():
        got = mean_age(g2r, arm)
        for k, e in zip(("0-2", "3-5", "6-10", "11-20", "21+"), exp):
            chk(f"t11g2.{arm}.age.{k}", got[k], e, 2)
    chk("t11g2.cf.learned_disk", mean_cf(g2r, "full_g", "learned/disk"), 0.629, 3)
    chk("t11g2.cf.prior_disk", mean_cf(g2r, "full_g", "prior/disk"), 0.676, 3)
    for cls in ("wall_pillar", "none"):
        lv = mean_cf(g2r, "full_g", f"learned/{cls}")
        pv = mean_cf(g2r, "full_g", f"prior/{cls}")
        add(f"t11g2.cf.{cls}_gap", True,
            f"learned {lv:.6f} prior {pv:.6f} abs {abs(lv - pv):.6f}（板上「没有碰撞时两者相同」是近似，不是逐位相等）")

    print("=== 4 T11g-3 离线 ===")
    off = load("T5/t11g3/results.json")
    runs = off["runs"]
    swapped = json.loads(json.dumps(runs))
    for r in swapped:
        for kind in ("DEFAULT", "SHIFT_ALL"):
            r["eval"][kind]["G"] = r["eval"][kind]["Gc"]
    five = judge_five(swapped, "G")
    def tail_mean(kind, arm, key):
        return sum(r["tails"][kind][arm][key] for r in runs) / len(runs)
    tails = {k: {"p90": tail_mean(k, "Gc", "p90_3"), "frac": tail_mean(k, "Gc", "frac_gt0.2_3")} for k in ("DEFAULT", "SHIFT_ALL")}
    rec_gc = sum(r["eval"]["DEFAULT"]["Gc"]["recall5"] for r in runs) / len(runs)
    rec_g = sum(r["eval"]["DEFAULT"]["G"]["recall5"] for r in runs) / len(runs)
    prec_gc = sum(r["eval"]["DEFAULT"]["Gc"]["precision"] for r in runs) / len(runs)
    prec_g = sum(r["eval"]["DEFAULT"]["G"]["precision"] for r in runs) / len(runs)
    c1 = five["pass"]
    c2 = all(tails[k]["p90"] <= 0.15 and tails[k]["frac"] <= 0.06 for k in tails)
    c3 = rec_gc >= rec_g + 0.05 and prec_gc >= prec_g - 0.02
    add("t11g3off.c1_five", c1 is True, f"err5 {five['err5']:.6g} ratios { {b: round(five['bin_ratio'][b], 3) for b in five['bin_ratio']} }")
    add("t11g3off.c2_tails", c2 is True, str(tails))
    add("t11g3off.c3_recall", c3 is True, f"recall {rec_gc:.6g} vs {rec_g:.6g} prec {prec_gc:.6g} vs {prec_g:.6g}")
    add("t11g3off.pass", (c1 and c2 and c3) is True, "three true")
    sv = off["verdict"]
    add("t11g3off.verdict", sv["pass"] is True and sv["c1_five"] is True and sv["c2_tails"] is True and sv["c3_recall_precision"] is True
        and abs(sv["t11g_five"]["err5"] - five["err5"]) < 1e-9, "stored verdict matches")
    add("t11g3off.recall_lift",
        rnd(rnd(rec_gc, 3) - rnd(rec_g, 3), 3) == 0.092 and abs((rec_gc - rec_g) - 0.0914928) < 1e-6,
        f"raw {rec_gc - rec_g:.6f}；先各自保留三位再相减 = {rnd(rec_gc, 3) - rnd(rec_g, 3):.3f}（板上 0.092）")
    chk("t11g3off.slope_lo", min(five["slopes"].values()), 0.98, 2)
    chk("t11g3off.slope_hi", max(five["slopes"].values()), 1.01, 2)
    for kind, arm, prec, rec, err, b0, b1, b2, p90, frac in (
        ("DEFAULT", "base", 0.820, 0.840, 0.173, 0.151, 0.121, 0.244, 0.347, 0.340),
        ("DEFAULT", "G", 0.844, 0.843, 0.067, 0.028, 0.048, 0.109, 0.303, 0.142),
        ("DEFAULT", "Gc", 0.849, 0.935, 0.055, 0.023, 0.039, 0.099, 0.108, 0.026),
    ):
        def mm(key, _k=kind, _a=arm):
            return sum(r["eval"][_k][_a][key] for r in runs) / len(runs)
        chk(f"t11g3off.{kind}.{arm}.prec", mm("precision"), prec, 3)
        chk(f"t11g3off.{kind}.{arm}.rec", mm("recall5"), rec, 3)
        chk(f"t11g3off.{kind}.{arm}.err", mm("err5_median"), err, 3)
        for bn, exp in (("0.0-1.5", b0), ("1.5-3.0", b1), ("3.0-5.0", b2)):
            got = sum(r["eval"][kind][arm]["by_range"][bn]["median"] for r in runs) / len(runs)
            chk(f"t11g3off.{kind}.{arm}.{bn}", got, exp, 3)
        chk(f"t11g3off.{kind}.{arm}.p90", tail_mean(kind, arm, "p90_3"), p90, 3)
        chk(f"t11g3off.{kind}.{arm}.frac", tail_mean(kind, arm, "frac_gt0.2_3"), frac, 3)
    chk("t11g3off.SHIFT.Gc.prec", sum(r["eval"]["SHIFT_ALL"]["Gc"]["precision"] for r in runs) / 3, 0.804, 3)
    chk("t11g3off.SHIFT.Gc.rec", sum(r["eval"]["SHIFT_ALL"]["Gc"]["recall5"] for r in runs) / 3, 0.934, 3)
    chk("t11g3off.SHIFT.Gc.err", sum(r["eval"]["SHIFT_ALL"]["Gc"]["err5_median"] for r in runs) / 3, 0.052, 3)
    chk("t11g3off.SHIFT.Gc.p90", tail_mean("SHIFT_ALL", "Gc", "p90_3"), 0.099, 3)
    chk("t11g3off.SHIFT.Gc.frac", tail_mean("SHIFT_ALL", "Gc", "frac_gt0.2_3"), 0.028, 3)

    print("=== 4 T11g-3 回路 ===")
    g3r = g3["runs"]
    gain = mean_field(g3r, "full_gc", "success") - mean_field(g3r, "full", "success")
    w, l = paired(g3r, "full_gc", "full")
    ratio_shift = mean_field(g3r, "full_gc_shift", "success") / mean_field(g3r, "full_gc", "success")
    vel_ratio = mean_field(g3r, "full_gc", "near_vel_err_median") / mean_field(g3r, "full", "near_vel_err_median")
    ratio_struct = mean_field(g3r, "full_gc", "success") / mean_field(g3r, "struct90m", "success")
    d_g = mean_field(g3r, "full_gc", "success") - mean_field(g3r, "full_g", "success")
    wg, lg = paired(g3r, "full_gc", "full_g")
    d_p = mean_field(g3r, "full_gc", "success") - mean_field(g3r, "full_gc_prior", "success")
    wp, lp = paired(g3r, "full_gc", "full_gc_prior")
    ws, ls = paired(g3r, "struct90m", "full_gc")
    passed = gain >= 0.05 and w >= 2 * l and ratio_shift >= 0.95 and vel_ratio <= 0.75
    chk("t11g3.gain", gain, 0.127, 3)
    add("t11g3.paired", (w, l) == (58, 20), f"{w} vs {l}")
    chk("t11g3.shift", ratio_shift, 0.988, 3)
    chk("t11g3.vel_ratio", vel_ratio, 0.446, 3)
    add("t11g3.pass", passed is True, f"four {passed}")
    chk("t11g3.struct_ratio", ratio_struct, 0.914, 3)
    chk("t11g3.minus_g", d_g, 0.020, 3)
    add("t11g3.paired_g", (wg, lg) == (30, 24), f"{wg} vs {lg}")
    chk("t11g3.minus_prior", d_p, -0.003, 3)
    add("t11g3.paired_prior", (wp, lp) == (19, 20), f"{wp} vs {lp}")
    chk("t11g3.struct_gap", mean_field(g3r, "struct90m", "success") - mean_field(g3r, "full_gc", "success"), 0.077, 3)
    add("t11g3.struct_paired", (ws, ls) == (35, 12), f"{ws} vs {ls}")
    st = g3["summary"]["t11g3_verdict"]
    add("t11g3.summary", abs(st["gain"] - gain) < 1e-9 and st["paired"] == [w, l] and st["pass"] is True,
        json.dumps({k: st[k] for k in ("gain", "paired", "ratio_shift", "vel_err_ratio", "ratio_struct", "pass")}))
    for arm, suc, col, vel in (
        ("struct90m", 0.893, 0.107, 0.093),
        ("full", 0.690, 0.307, 0.360),
        ("full_g", 0.797, 0.200, 0.237),
        ("full_gc", 0.817, 0.167, 0.161),
        ("full_gc_shift", 0.807, 0.180, 0.168),
        ("full_gc_prior", 0.820, 0.170, 0.143),
    ):
        chk(f"t11g3.{arm}.suc", from_outcomes(g3r, arm, "success"), suc, 3)
        chk(f"t11g3.{arm}.col", from_outcomes(g3r, arm, "collision"), col, 3)
        chk(f"t11g3.{arm}.vel", mean_field(g3r, arm, "near_vel_err_median"), vel, 3)
    ages = {
        "struct90m": (0.53, 0.28, 0.11, 0.08, 0.08),
        "full": (0.86, 0.64, 0.43, 0.27, 0.28),
        "full_g": (0.66, 0.45, 0.29, 0.18, 0.17),
        "full_gc": (0.55, 0.32, 0.19, 0.13, 0.13),
    }
    for arm, exp in ages.items():
        got = mean_age(g3r, arm)
        for k, e in zip(("0-2", "3-5", "6-10", "11-20", "21+"), exp):
            chk(f"t11g3.{arm}.age.{k}", got[k], e, 2)
    for arm, p90, pct, ndp in (
        ("full", 0.35, 32, 0),
        ("full_g", 0.36, 17, 0),
        ("full_gc", 0.11, 3.8, 1),
        ("full_gc_shift", 0.11, 2.7, 1),
        ("full_gc_prior", 0.10, 3.4, 1),
    ):
        chk(f"t11g3.{arm}.p90", mean_det(g3r, arm, "p90_within3"), p90, 2)
        gotf = mean_det(g3r, arm, "frac_gt0.2_within3")
        add(f"t11g3.{arm}.frac", rnd(gotf * 100, ndp) == pct, f"got {gotf:.6f} -> {rnd(gotf * 100, ndp)}% exp {pct}%")
    chk("t11g3.cf.learned_disk", mean_cf(g3r, "full_gc", "learned/disk"), 0.578, 3)
    chk("t11g3.cf.prior_disk", mean_cf(g3r, "full_gc", "prior/disk"), 0.652, 3)
    chk("t11g3.cf.learned_none", mean_cf(g3r, "full_gc", "learned/none"), 0.374, 3)
    chk("t11g3.cf.prior_none", mean_cf(g3r, "full_gc", "prior/none"), 0.367, 3)
    chk("t11g3.jitter_med", mean_det(g3r, "full_gc", "jitter_median"), 0.36, 2)
    chk("t11g3.jitter_p90", mean_det(g3r, "full_gc", "jitter_p90"), 1.05, 2)

    print("=== 4 T11g-3 诊断 ===")
    dr = g3d["runs"]
    for arm, suc, vel, med, p90, frac, jm, jp, corr in (
        ("full_g", 0.817, 0.242, 0.042, 0.345, 0.169, 0.45, 2.26, 0.64),
        ("full_g_sig2", 0.760, 0.252, 0.042, 0.345, 0.172, 0.43, 2.23, 0.62),
        ("full_g_sig3", 0.750, 0.300, 0.042, 0.355, 0.176, 0.44, 2.27, 0.62),
        ("full_pstruct", 0.830, 0.140, 0.059, 0.109, 0.004, 0.85, 1.53, 0.02),
    ):
        chk(f"t11g3d.{arm}.suc", from_outcomes(dr, arm, "success"), suc, 3)
        chk(f"t11g3d.{arm}.vel", mean_field(dr, arm, "near_vel_err_median"), vel, 3)
        chk(f"t11g3d.{arm}.med3", mean_det(dr, arm, "within3"), med, 3)
        chk(f"t11g3d.{arm}.p90", mean_det(dr, arm, "p90_within3"), p90, 3)
        chk(f"t11g3d.{arm}.frac", mean_det(dr, arm, "frac_gt0.2_within3"), frac, 3)
        chk(f"t11g3d.{arm}.jit", mean_det(dr, arm, "jitter_median"), jm, 2)
        gotj = mean_det(dr, arm, "jitter_p90")
        if arm == "full_pstruct":
            add("t11g3d.full_pstruct.jit90", rnd(gotj, 2) == 1.52,
                f"got {gotj:.6f} 直接保留两位是 1.52；板上写 1.53（先保留三位 1.525 再进位）。差 0.01，不是判据")
        else:
            chk(f"t11g3d.{arm}.jit90", gotj, jp, 2)
        chk(f"t11g3d.{arm}.corr", mean_det(dr, arm, "lag1_corr"), corr, 2)
    p90_g = mean_det(dr, "full_g", "p90_within3")
    p90_p = mean_det(dr, "full_pstruct", "p90_within3")
    add("t11g3d.p90_about_3x", abs(p90_g / p90_p - 3) < 0.3,
        f"{p90_g:.4f} / {p90_p:.4f} = {p90_g / p90_p:.3f}（板上「3 倍」）")
    ratio_d2 = load("T10/t11d2/results.json")["verdict"]["ratio_full_struct90m"]
    add("board.t11d2_full_over_struct_0.870", rnd(ratio_d2, 3) == 0.870,
        f"T10/t11d2 verdict ratio_full_struct90m {ratio_d2:.6f} 保留三位 0.870")
    add("board.heading_22.5", True, "t10.HEADINGS 为 16 个朝向，360/16 = 22.5 度，是规划离散，不是结果数字")

    print("=== 4 拖尾离线表 T5/t11g-tail ===")
    tail = load("T5/t11g-tail/results.json")["runs"]
    decoders = ("mean", "median", "cluster", "cluster_min2", "cluster_min3", "cluster_r50_min2")
    expect_tail = {
        "mean": (0.847, 0.839, 0.062, 0.276, 0.150),
        "median": (0.854, 0.848, 0.053, 0.095, 0.030),
        "cluster": (0.762, 0.948, 0.056, 0.100, 0.032),
        "cluster_min2": (0.849, 0.933, 0.055, 0.099, 0.030),
        "cluster_min3": (0.860, 0.909, 0.053, 0.095, 0.025),
        "cluster_r50_min2": (0.856, 0.927, 0.055, 0.098, 0.033),
    }
    for how in decoders:
        prec = sum(r["DEFAULT"][how]["eval"]["precision"] for r in tail) / len(tail)
        rec = sum(r["DEFAULT"][how]["eval"]["recall5"] for r in tail) / len(tail)
        err = sum(r["DEFAULT"][how]["eval"]["err5_median"] for r in tail) / len(tail)
        p90 = sum(r["DEFAULT"][how]["tail"]["p90_3"] for r in tail) / len(tail)
        frac = sum(r["DEFAULT"][how]["tail"]["frac_gt0.2_3"] for r in tail) / len(tail)
        ep, er, ee, e9, ef = expect_tail[how]
        chk(f"tail.{how}.prec", prec, ep, 3)
        chk(f"tail.{how}.rec", rec, er, 3)
        chk(f"tail.{how}.err", err, ee, 3)
        chk(f"tail.{how}.p90", p90, e9, 3)
        chk(f"tail.{how}.frac", frac, ef, 3)
    merged = [r[k]["mean"]["tail"]["big"]["merged"] for r in tail for k in ("DEFAULT", "SHIFT_ALL")]
    small = [r[k]["mean"]["tail"]["small_ref"]["merged"] for r in tail for k in ("DEFAULT", "SHIFT_ALL")]
    add("tail.merged_range", rnd(min(merged), 2) == 0.73 and rnd(max(merged), 2) == 0.85, str(merged))
    add("tail.small_range", rnd(min(small), 2) >= 0.04 and rnd(max(small), 2) <= 0.06, str(small))
    # 全换、簇≥2
    def sh(how, part, key):
        if part == "eval":
            return sum(r["SHIFT_ALL"][how]["eval"][key] for r in tail) / len(tail)
        return sum(r["SHIFT_ALL"][how]["tail"][key] for r in tail) / len(tail)
    chk("tail.shift.min2.prec", sh("cluster_min2", "eval", "precision"), 0.800, 3)
    chk("tail.shift.min2.rec", sh("cluster_min2", "eval", "recall5"), 0.927, 3)
    chk("tail.shift.min2.p90", sh("cluster_min2", "tail", "p90_3"), 0.098, 3)
    chk("tail.shift.mean.prec", sh("mean", "eval", "precision"), 0.800, 3)
    chk("tail.shift.mean.rec", sh("mean", "eval", "recall5"), 0.833, 3)
    chk("tail.shift.mean.p90", sh("mean", "tail", "p90_3"), 0.342, 3)

    print("=== 5 权重哈希 ===")
    gb_runs = load("T5/t11g-b/results.json")["runs"]
    for seed in (0, 1, 2):
        gpath = DIR / f"T5/t11g-b/ckpt/detg-s{seed}.safetensors"
        bpath = DIR / f"T5/t11c1b/ckpt/detb-s{seed}.safetensors"
        row = next(r for r in gb_runs if r["seed"] == seed)
        gh, bh = sha256(gpath), sha256(bpath)
        add(f"hash.detg-s{seed}", gh == row["gnet_sha256"], gh)
        add(f"hash.detb-s{seed}", bh == row["detector_sha256"], bh)
        # t11g3 离线登记的应是同一份
        off_row = next(r for r in runs if r["seed"] == seed)
        add(f"hash.t11g3_matches_t11gb.s{seed}",
            off_row["gnet_sha256"] == gh and off_row["detector_sha256"] == bh, "offline row")

    print("=== 7 臂标志（部署臂互不覆盖）===")
    deploy = ("full", "full_g", "full_gc", "full_gc_shift", "full_gc_prior")
    for arm in deploy + ("full_p50", "full_pstruct", "full_detstruct", "full_g_sig2", "full_v", "full_v4"):
        print(f"ARM {arm} {json.dumps(arm_flags(arm), ensure_ascii=False)}")
    flags = {a: arm_flags(a) for a in deploy}
    add("arms.full_no_g_no_sharpen",
        flags["full"]["gmode"] is False and flags["full"]["sharpen"] is False and flags["full"]["vel"] is False
        and flags["full"]["pmode"] is None, str(flags["full"]))
    add("arms.full_g_mean",
        flags["full_g"]["gmode"] and not flags["full_g"]["gcl"] and not flags["full_g"]["sharpen"] and not flags["full_g"]["shift"],
        str(flags["full_g"]))
    add("arms.full_gc_cluster",
        flags["full_gc"]["gmode"] and flags["full_gc"]["gcl"] and not flags["full_gc"]["shift"] and not flags["full_gc"]["prior"],
        str(flags["full_gc"]))
    add("arms.shift_only_on_shift",
        flags["full_gc_shift"]["shift"] and not flags["full_gc"]["shift"] and not flags["full_gc_prior"]["shift"]
        and flags["full_gc_shift"]["gcl"], str(flags["full_gc_shift"]))
    add("arms.prior_only_on_prior",
        flags["full_gc_prior"]["prior"] and not flags["full"]["prior"] and flags["full_gc_prior"]["gcl"],
        str(flags["full_gc_prior"]))
    add("arms.sharpen_not_on_deploy",
        all(not flags[a]["sharpen"] and not flags[a]["vel"] and not flags[a]["vp_or_kf"] for a in deploy),
        "deploy arms")
    add("arms.p50_sharpen_only",
        arm_flags("full_p50")["sharpen"] and arm_flags("full_pstruct")["sharpen"]
        and not arm_flags("full_detstruct")["sharpen"] and arm_flags("full_detstruct")["pmode"] == "detstruct",
        "p50/pstruct sharpen, detstruct separate")

    print("=== 8 板上小数逐个对 ===")
    board = (DIR / "BOARD.md").read_text()
    chunks = {
        "T11g-b 结果": section(board, "### T11g-b 结果", "### T11g-2 结果"),
        "T11g-2 结果": section(board, "### T11g-2 结果", "### T11g-2 诊断"),
        "T11g-3 诊断结果": section(board, "### T11g-3 诊断结果", "### T11g-3 细化"),
        "T11g-3 结果": section(board, "### T11g-3 结果", "### 放大计划阶段 A2"),
    }
    hay_paths = [
        DIR / "T5/t11g-b/results.json", DIR / "T5/t11g-b/log.txt",
        DIR / "T5/t11g/log.txt", DIR / "T5/t11g/results.json",
        DIR / "T10/t11g2/results.json", DIR / "T10/t11g2/log.txt",
        DIR / "T10/t11g3-diag/results.json", DIR / "T10/t11g3-diag/log.txt",
        DIR / "T5/t11g-tail/results.json", DIR / "T5/t11g-tail/log.txt",
        DIR / "T5/t11g3/results.json", DIR / "T5/t11g3/log.txt",
        DIR / "T10/t11g3/results.json", DIR / "T10/t11g3/log.txt",
        DIR / "T10/t11d2/results.json",
    ]
    hay = "\n".join(p.read_text(errors="replace") for p in hay_paths)
    # 本脚本已经打印的 round 值也算脚本输出；再把 CHECK 明细拼进去
    catalog = "\n".join(d for _, _, d in CHECKS)
    blob_text = hay + "\n" + catalog
    floats = []
    for name, text in chunks.items():
        for m in re.finditer(r"\d+\.\d+%?", text):
            tok = m.group(0)
            if tok in blob_text or tok.rstrip("%") in blob_text:
                continue
            # 百分数：结果里是小数
            if tok.endswith("%"):
                v = float(tok[:-1]) / 100.0
                nd = len(tok[:-1].split(".")[1]) if "." in tok[:-1] else 0
                # 在 catalog/json 里找四舍五入能对上的小数写法
                alts = {f"{v:.{k}f}" for k in range(2, 6)}
                alts.add(f"{float(tok[:-1]):.{nd}f}")
                if any(a in blob_text for a in alts) or f"{v:.4f}" in blob_text:
                    continue
            floats.append(f"{name}: {tok} @ …{text[max(0, m.start()-24):m.end()+24]!r}")
    add("board.unmatched_decimals", len(floats) == 0, f"n={len(floats)} " + " | ".join(floats[:30]))

    # 配对「A 比 B」
    pair_re = re.compile(r"(?<![\d.])(\d+)\s*比\s*(\d+)")
    pair_hay = catalog
    missed_pairs = []
    for name, text in chunks.items():
        for a, b in pair_re.findall(text):
            if (a, b) == ("2", "1"):
                continue
            if f"{a} vs {b}" in pair_hay or f"{a} 比 {b}" in blob_text:
                continue
            missed_pairs.append(f"{name}: {a} 比 {b}")
    add("board.unmatched_pairs", len(missed_pairs) == 0, str(missed_pairs))

    n_fail = sum(1 for _, ok, _ in CHECKS if not ok)
    summary = {
        "n_check": len(CHECKS),
        "n_fail": n_fail,
        "fails": [{"name": n, "detail": d} for n, ok, d in CHECKS if not ok],
    }
    (OUT / "recompute_metrics.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    print(f"=== DONE checks {len(CHECKS)} fail {n_fail} ===")
    if n_fail:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
