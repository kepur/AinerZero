"""T11e-1d（方向验证板，探索，不算证据）：速度读出去偏，不重训。

T11e-1b 的读出会把盘自己的运动往 0 拉（径向斜率约 0.5，切向约 0.78），逐帧融合只收敛到打折后的速度。
这里在校准集上把读出的 Δr、Δb 减去「盘不动、只有自己在动」时的值，得到盘自己的部分，对真值做线性回归
（读出 = α·真值 + β），按解码距离分 3 档（0–1.5、1.5–3、3–5 米）反解；σ_v(r) 用去偏后的读数重拟合（1 米分箱到 5 米）。
权重用 T11e-1b 的，不训练。判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11e-1d 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11e1d.py --out reports/V9-DIRECTION-CHECK/T5/t11e1d
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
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
import t11e1 as E  # noqa: E402
import t11e1b as B  # noqa: E402  （导入时把 E 的缩放改成 0.02 / 0.01，与 T11e-1b 的权重一致）

BINS = ((0.0, 1.5), (1.5, 3.0), (3.0, 5.0))
MIN_N = 30
FAR = 5.0
SLOPE_OK = (0.85, 1.15)


def static_delta(p, h, h_prev, ego_disp):
    """盘停在当前位置 p（当前帧的前/左）时，前帧到当前帧的 Δr、Δb。"""
    r, b = math.hypot(*p), math.atan2(p[1], p[0])
    w = np.array([p[0] * math.cos(h) - p[1] * math.sin(h), p[0] * math.sin(h) + p[1] * math.cos(h)]) + np.asarray(ego_disp, float)
    return r - math.hypot(*w), E.wrap(b - E.wrap(math.atan2(w[1], w[0]) - h_prev))


def bin_of(r):
    for i, (lo, hi) in enumerate(BINS):
        if r < hi:
            return i
    return len(BINS) - 1


def debias(dr, db, p, h, h_prev, ego_disp, table):
    """table：{"r": [[α, β], ...], "b": [[α, β], ...]}，按解码距离分档。"""
    sr, sb = static_delta(p, h, h_prev, ego_disp)
    i = bin_of(math.hypot(*p))
    ar, br = table["r"][i]; ab, bb = table["b"][i]
    return sr + (dr - sr - br) / ar, sb + (E.wrap(db - sb) - bb) / ab


def collect(o4_all, o7_all, calib, agent, pos, vis, far):
    """匹配上的检测（解码距离 ≤ far）：(解码距离, 读出 Δr, Δb, 真值 Δr, Δb, p, 两帧位姿, 真速度)。"""
    out = []
    for k in range(len(o4_all)):
        a0, a1 = agent[k, 0], agent[k, 1]
        ego, dist = D.ego_of(a1, pos[k, 1])
        ok = [j for j in range(6) if vis[k, j] >= t11c1.MIN_VIS]
        if not ok:
            continue
        disp = np.array(a1[:2]) - np.array(a0[:2])
        for p, comp, w in E.decode_with_comps(o4_all[k], *calib):
            j = min(ok, key=lambda j: math.hypot(p[0] - ego[j, 0], p[1] - ego[j, 1]))
            if math.hypot(p[0] - ego[j, 0], p[1] - ego[j, 1]) > t11c1.MATCH or math.hypot(*p) > far:
                continue
            ro = E.readout(o7_all[k], comp, w)
            if ro is None:
                continue
            r0, b0 = E.polar_of(a0, pos[k, 0, j]); r1, b1 = E.polar_of(a1, pos[k, 1, j])
            out.append({"r": float(math.hypot(*p)), "true_dist": float(dist[j]), "dr": ro[0], "db": ro[1],
                        "tdr": r1 - r0, "tdb": E.wrap(b1 - b0), "p": p, "h": float(a1[2]), "h_prev": float(a0[2]),
                        "disp": disp, "vt": (pos[k, 1, j] - pos[k, 0, j]) / E.DT, "u": pos[k, 1, j] - np.array(a1[:2])})
    return out


def fit_table(rows):
    table, info = {"r": [], "b": []}, []
    for i, (lo, hi) in enumerate(BINS):
        sel = [x for x in rows if bin_of(x["r"]) == i]
        j = i
        while len(sel) < MIN_N and j > 0:                      # 不够就并到近一档
            j -= 1
            sel = [x for x in rows if bin_of(x["r"]) in range(j, i + 1)]
        ent = {"bin": [lo, hi], "n": len(sel)}
        for comp in ("r", "b"):
            own_read, own_true = [], []
            for x in sel:
                sr, sb = static_delta(x["p"], x["h"], x["h_prev"], x["disp"])
                if comp == "r":
                    own_read.append(x["dr"] - sr); own_true.append(x["tdr"] - sr)
                else:
                    own_read.append(E.wrap(x["db"] - sb)); own_true.append(E.wrap(x["tdb"] - sb))
            A = np.stack([np.array(own_true), np.ones(len(own_true))], 1)
            a, b = np.linalg.lstsq(A, np.array(own_read), rcond=None)[0]
            table[comp].append([float(a), float(b)])
            ent[comp] = {"alpha": float(a), "beta": float(b)}
        info.append(ent)
    return table, info


def velocities(rows, table):
    out = []
    for x in rows:
        if table is None:
            dr, db = x["dr"], x["db"]
        else:
            dr, db = debias(x["dr"], x["db"], x["p"], x["h"], x["h_prev"], x["disp"], table)
        out.append(E.velocity_from(x["p"], x["h"], x["h_prev"], dr, db, x["disp"]))
    return out


def report(rows, vs):
    """3 米内（真值距离）：误差中位数；径向、切向的回归斜率。"""
    sel = [(x, v) for x, v in zip(rows, vs) if x["true_dist"] <= E.NEAR]
    err = [float(np.linalg.norm(v - x["vt"])) for x, v in sel]
    tr, rr, tt, rt = [], [], [], []
    for x, v in sel:
        u = x["u"] / np.linalg.norm(x["u"]); n = np.array([-u[1], u[0]])
        tr.append(x["vt"] @ u); rr.append(v @ u); tt.append(x["vt"] @ n); rt.append(v @ n)

    def slope(a, b):
        A = np.stack([np.array(a), np.ones(len(a))], 1)
        return float(np.linalg.lstsq(A, np.array(b), rcond=None)[0][0])
    return {"n": len(sel), "vel_err_median": float(np.median(err)), "slope_radial": slope(tr, rr),
            "slope_tangential": slope(tt, rt),
            "radial_err_median": float(np.median(np.abs(np.array(rr) - np.array(tr)))),
            "tangential_err_median": float(np.median(np.abs(np.array(rt) - np.array(tt))))}


def fit_sigma_v(rows, vs):
    """σ_v(r)：每轴 = 误差中位数 / 1.177，按真值距离 1 米分箱到 5 米（≥ 20 对），下限 0.05。"""
    rs = np.array([x["true_dist"] for x in rows]); es = np.array([np.linalg.norm(v - x["vt"]) for x, v in zip(rows, vs)])
    centers, sig = [], []
    for lo in np.arange(0, FAR, 1.0):
        m = (rs >= lo) & (rs < lo + 1.0)
        if m.sum() >= E.V_MIN_PAIRS:
            centers.append(lo + 0.5); sig.append(max(E.V_FLOOR, float(np.median(es[m])) / 1.177))
    return centers, sig


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--n-eval", type=int, default=t5.N_EVAL)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--from-dir", default="t11e1b")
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
    sets = {}
    for ns, ks in ((t11c1c.CAL_NS, t11c1c.CAL_KINDS), (t11c1c.TEST_NS, ("DEFAULT", "SHIFT_ALL"))):
        sets[ns] = B.build(ns, args.n_eval, t5.EVAL_STRIDE, 3, list(ks), args.workers)
    log(f"[data] 校准集、留出集各 {len(sets[t11c1c.TEST_NS][1])} 个样本（回路式帧对）；{time.time() - t0:.0f}s")
    cal_runs = json.loads((HERE / "t11c1c" / "results.json").read_text())["runs"]
    from_runs = {r["seed"]: r for r in json.loads((HERE / args.from_dir / "results.json").read_text())["runs"]}
    rows_out = []
    for seed in (int(s) for s in args.seeds.split(",")):
        ck = HERE / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        vck = HERE / args.from_dir / "ckpt" / f"detv-s{seed}.safetensors"
        sha = hashlib.sha256(vck.read_bytes()).hexdigest()
        if sha != from_runs[seed]["vnet_sha256"]:
            raise RuntimeError(f"{vck} 与 {args.from_dir} 登记的哈希不一致")
        base = t11c1b.make_net(seed); base.load_weights(str(ck))
        net = E.make_vnet(seed, ck); net.load_weights(str(vck))
        cal = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        calib = (np.array(cal["centers"]), np.array(cal["offsets"]))
        fr, _, _, ag, ps, vs = sets[t11c1c.CAL_NS]
        cal_rows = []
        for kind in t11c1c.CAL_KINDS:
            cal_rows += collect(t11c1c.infer(base, fr[kind]), t11c1c.infer(net, fr[kind]), calib, ag, ps, vs, FAR)
        table, info = fit_table(cal_rows)
        c, s = fit_sigma_v(cal_rows, velocities(cal_rows, table))
        row = {"seed": seed, "ckpt_dir": args.from_dir, "vnet_sha256": sha, "scales": {"dr": E.DR_SCALE, "db": E.DB_SCALE},
               "debias": table, "debias_fit": info, "sigma_v": {"centers": c, "sigma": s, "n_pairs": len(cal_rows)}, "eval": {}}
        log(f"[s{seed}] 去偏（校准集 {len(cal_rows)} 对）：" + "；".join(
            f"{e['bin'][0]}–{e['bin'][1]} 米 n={e['n']} 径向 α {e['r']['alpha']:.2f} 切向 α {e['b']['alpha']:.2f}" for e in info)
            + " | σ_v(r)：" + "，".join(f"{a:.1f} 米 {b:.3f}" for a, b in zip(c, s)))
        fr, _, _, ag, ps, vs = sets[t11c1c.TEST_NS]
        for kind in ("DEFAULT", "SHIFT_ALL"):
            rows = collect(t11c1c.infer(base, fr[kind]), t11c1c.infer(net, fr[kind]), calib, ag, ps, vs, FAR)
            raw, deb = report(rows, velocities(rows, None)), report(rows, velocities(rows, table))
            row["eval"][kind] = {"raw": raw, "debiased": deb}
            log(f"[s{seed} {kind}] 3 米内 {deb['n']} 个：未去偏 误差 {raw['vel_err_median']:.3f} 斜率 径向 {raw['slope_radial']:.2f} 切向 {raw['slope_tangential']:.2f}"
                f" | 去偏 误差 {deb['vel_err_median']:.3f}（径向 {deb['radial_err_median']:.3f}、切向 {deb['tangential_err_median']:.3f}）"
                f" 斜率 径向 {deb['slope_radial']:.2f} 切向 {deb['slope_tangential']:.2f}")
        rows_out.append(row)
        (out / "results.json").write_text(json.dumps({"runs": rows_out, "args": vars(args) | {"out": str(args.out)}},
                                                     ensure_ascii=False, indent=1))
    ok = all(SLOPE_OK[0] <= r["eval"][k]["debiased"][s] <= SLOPE_OK[1]
             for r in rows_out for k in ("DEFAULT", "SHIFT_ALL") for s in ("slope_radial", "slope_tangential"))
    v = {"slopes_ok": bool(ok), "pass": bool(ok), "note": "离线一条；回路诊断另看 T10/t11e1d-loopdiag"}
    log(f"[判定·离线] 去偏后斜率全在 {SLOPE_OK[0]}–{SLOPE_OK[1]}：{'是' if ok else '否'}")
    (out / "results.json").write_text(json.dumps({"runs": rows_out, "verdict": v, "args": vars(args) | {"out": str(args.out)}},
                                                 ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
