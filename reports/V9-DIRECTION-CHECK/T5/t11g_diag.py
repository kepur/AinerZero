"""T11g 诊断（方向验证板，探索，不算证据）：视觉检测的定位误差从哪来。只推理。

检测器、阈值、距离校准同 T11c-1c（t11c1b 检查点 + t11c1c 校准），在其留出集 `dirchk-t11c1c-test` 上做。
同一批检测（网络连通块 + 校准后的位置与真盘一一配对，≤ 1.0），分别把解码里的量换成 patch 标签算出的值：
  - net：现状（校准后）；net_raw：校准前；
  - row_or：接地行换成标签（块内有圆盘像素的 patch 里最下沿像素中心），列重心仍用网络；
  - u_or：列重心换成标签（按圆盘像素数加权），接地行仍用网络；
  - both_or：两者都换成标签，即 224 像素下这种解码的下限；
  - *_half：接地行再加 0.5 像素（最下沿像素中心到真实下沿的期望偏差），去掉半像素的系统偏差。
另报网络接地行与标签之差（像素），按真值距离分档。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11g_diag.py --out reports/V9-DIRECTION-CHECK/T5/t11g-diag
"""
from __future__ import annotations

import argparse
import fcntl
import json
import math
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import numpy as np  # noqa: E402

import t5  # noqa: E402
import t11c1  # noqa: E402
import t11c1b  # noqa: E402
import t11c1b_diag as D  # noqa: E402
import t11c1c  # noqa: E402
from ainerzero.v9.experiments.s4.assign import hungarian  # noqa: E402

BINS = ((0.0, 1.5), (1.5, 3.0), (3.0, 5.0), (5.0, 7.0))
VARIANTS = ("net", "net_raw", "row_or", "row_or_half", "u_or", "both_or", "both_or_half")


def geo(u, rb):
    """t11c1b 的平地几何：接地行 rb、列 u → 盘心（前, 左）；离地平线太近时返回 None。"""
    y = rb - 112.0
    if y < t11c1b.GEO_MIN:
        return None
    z = t11c1b.CAM_H * t11c1.F_PIX / y
    fwd, left = z, z * (112.0 - u) / t11c1.F_PIX
    n = math.hypot(fwd, left)
    return np.array([fwd + 0.3 * fwd / n, left + 0.3 * left / n])


def calibrate(d, centers, offs):
    r = math.hypot(*d)
    r2 = max(0.05, r + float(np.interp(r, centers, offs)))
    return np.array([d[0] * r2 / r, d[1] * r2 / r])


def variants(o, prob, lab, comp, calib):
    w = np.array([prob[r, c] for r, c in comp])
    u_net = float(np.sum(w * np.array([c * 16 + 8 + o[r, c, 2] * 16 for r, c in comp])) / w.sum())
    rb_net = max(r * 16 + float(np.clip(o[r, c, 3], 0, 1)) * 16 for r, c in comp)
    raw = np.array(D.comp_to_det(o, prob, comp)[0])
    out = {"net_raw": raw, "net": calibrate(raw, *calib)}
    lp = [(r, c) for r, c in comp if lab[r, c, 1] > 0 and np.isfinite(lab[r, c, 4])]
    info = {"rb_net": rb_net, "rb_lab": None}
    if lp:
        n = np.array([lab[r, c, 1] for r, c in lp])
        u_lab = float(np.sum(n * np.array([c * 16 + 8 + lab[r, c, 3] * 16 for r, c in lp])) / n.sum())
        rb_lab = max(r * 16 + float(lab[r, c, 4]) * 16 for r, c in lp)
        info["rb_lab"] = rb_lab
        out["row_or"] = geo(u_net, rb_lab); out["row_or_half"] = geo(u_net, rb_lab + 0.5)
        out["u_or"] = geo(u_lab, rb_net)
        out["both_or"] = geo(u_lab, rb_lab); out["both_or_half"] = geo(u_lab, rb_lab + 0.5)
    return out, info


def collect(o_all, lab_all, calib, agent, pos, vis):
    rows = []
    for k in range(len(o_all)):
        o, lab = o_all[k], lab_all[k]
        prob = 1 / (1 + np.exp(-o[..., 0]))
        comps = D.components(prob > t11c1c.THR, 4)
        if not comps:
            continue
        ego, dist = D.ego_of(agent[k], pos[k])
        true_idx = [j for j in range(6) if vis[k, j] >= t11c1.MIN_VIS and dist[j] <= 7]
        vs = [variants(o, prob, lab, comp, calib) for comp in comps]
        dets = [v[0]["net"] for v in vs]
        keep = [i for i, d in enumerate(dets) if math.hypot(*d) <= 7.5]
        if not keep or not true_idx:
            continue
        cost = np.array([[math.hypot(dets[i][0] - ego[j, 0], dets[i][1] - ego[j, 1]) for j in true_idx] for i in keep])
        for r, c in hungarian(cost):
            if cost[r, c] > t11c1.MATCH:
                continue
            j = true_idx[c]
            est, info = vs[keep[r]]
            q = ego[j]; u = q / np.linalg.norm(q); nrm = np.array([-u[1], u[0]])
            ent = {"dist": float(dist[j]), "rb_err": None if info["rb_lab"] is None else info["rb_net"] - info["rb_lab"]}
            for name in VARIANTS:
                p = est.get(name)
                if p is None:
                    ent[name] = None
                    continue
                e = p - q
                ent[name] = (float(np.linalg.norm(e)), float(e @ u), float(abs(e @ nrm)))
            rows.append(ent)
    return rows


def summarize(rows):
    out = {}
    have = [x for x in rows if all(x[v] is not None for v in VARIANTS)]       # 所有变体都有值的同一批检测
    out["n"] = len(rows); out["n_all_variants"] = len(have)
    med = lambda a: float(np.median(a)) if len(a) else None  # noqa: E731
    for name in VARIANTS:
        ent = {"within5_median": med([x[name][0] for x in have if x["dist"] <= 5])}
        for lo, hi in BINS:
            sel = [x[name] for x in have if lo <= x["dist"] < hi]
            ent[f"{lo}-{hi}"] = {"n": len(sel), "err": med([s[0] for s in sel]), "radial_abs": med([abs(s[1]) for s in sel]),
                                 "radial_bias": med([s[1] for s in sel]), "lateral": med([s[2] for s in sel])}
        out[name] = ent
    out["rb_err_px"] = {}
    for lo, hi in BINS:
        e = np.array([x["rb_err"] for x in rows if x["rb_err"] is not None and lo <= x["dist"] < hi])
        out["rb_err_px"][f"{lo}-{hi}"] = {"n": int(len(e)), "median_abs": med(np.abs(e)), "p90_abs": float(np.percentile(np.abs(e), 90)) if len(e) else None,
                                          "median": med(e)}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--n", type=int, default=t5.N_EVAL)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    fh = open(t5.LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else t5.ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.txt", "w")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    t0 = time.time()
    kinds = ["DEFAULT", "SHIFT_ALL"]
    fr, lab, ag, ps, vs = t11c1b.build(t11c1c.TEST_NS, args.n, t5.EVAL_STRIDE, 3, kinds, args.workers)
    log(f"[data] {t11c1c.TEST_NS}：{len(ag)} 个样本；{time.time() - t0:.0f}s")
    cal_runs = json.loads((HERE / "t11c1c" / "results.json").read_text())["runs"]
    f3 = lambda x: "—" if x is None else f"{x:.3f}"  # noqa: E731
    res = []
    for seed in (int(s) for s in args.seeds.split(",")):
        net = t11c1b.make_net(seed); net.load_weights(str(HERE / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"))
        cal = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        calib = (np.array(cal["centers"]), np.array(cal["offsets"]))
        row = {"seed": seed}
        for kind in kinds:
            s = summarize(collect(t11c1c.infer(net, fr[kind]), lab, calib, ag, ps, vs))
            row[kind] = s
            log(f"[s{seed} {kind}] 配对 {s['n']}（各变体都有值 {s['n_all_variants']}）")
            for name in VARIANTS:
                e = s[name]
                log(f"    {name:13s} 5 米内 {f3(e['within5_median'])} | " + "；".join(
                    f"{b} 米 {f3(e[b]['err'])}（径向 {f3(e[b]['radial_abs'])}、偏 {f3(e[b]['radial_bias'])}，横向 {f3(e[b]['lateral'])}）"
                    for b in (f"{lo}-{hi}" for lo, hi in BINS)))
            log("    接地行误差（像素，网络 − 标签）：" + "；".join(
                f"{b} 米 |中位| {f3(v['median_abs'])} p90 {f3(v['p90_abs'])} 中位 {f3(v['median'])}（{v['n']}）" for b, v in s["rb_err_px"].items()))
        res.append(row)
        (out / "results.json").write_text(json.dumps({"runs": res, "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
