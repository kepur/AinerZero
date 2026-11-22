"""T11e-1b（方向验证板，探索，不算证据）：速度读出重训。

在 T11e-1（t11e1.py）上改三处（判据同 T11e-1，见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11e-1b 细化）：
  1. 帧对改成回路的样子：前帧相机朝向与当前相同，位置沿朝向往回退 s ∈ {0.15（60%）, 0.075（20%）, 0（20%）}，
     s > 0 时加 0.02 的里程计噪声；退回点落在柱子里或场外时 s = 0。盘仍取 W4 回合的前一帧与当前帧。三个集合都这样造；
  2. 18000 步，学习率 2e-4；
  3. Δr 按 0.02、Δb 按 0.01 缩放（t11e1.DR_SCALE / DB_SCALE 在本模块导入时改写，结果里记下缩放）。
另报对照：速度当 0、两帧位置相减（原检测器在前帧上单独解码）、Δ 用真值。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11e1b.py --out reports/V9-DIRECTION-CHECK/T5/t11e1b
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import fcntl
import hashlib
import json
import math
import multiprocessing as mp
from pathlib import Path
import sys
import time
import zlib

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import numpy as np  # noqa: E402

import t5  # noqa: E402
import t5c  # noqa: E402
import t11c1  # noqa: E402
import t11c1b  # noqa: E402
import t11c1b_diag as D  # noqa: E402
import t11c1c  # noqa: E402
import t11e1 as E  # noqa: E402

E.DR_SCALE, E.DB_SCALE = 0.02, 0.01
STEP_CHOICES, STEP_P = (0.15, 0.075, 0.0), (0.6, 0.2, 0.2)
ODOM = 0.02


def free_cam(x, y, pillars):
    if not (0.3 <= x <= t5.W4.ARENA - 0.3 and 0.3 <= y <= t5.W4.ARENA - 0.3):
        return False
    return all(math.hypot(x - cx, y - cy) > r + 0.3 for cx, cy, r in pillars)


def render_job_loop(job):
    ns, ep_idx, stride, offset, kinds = job
    ep = t5.W4.generate_episode(ns, ep_idx, 6, steps=t5.STEPS)
    rng = np.random.default_rng([zlib.crc32(ns.encode()), ep_idx, 1124])
    ts = list(range(offset, t5.STEPS, stride))
    out = {k: np.zeros((len(ts), 2, 224, 224, 3), np.uint8) for k in kinds}
    lab = np.zeros((len(ts), 14, 14, 5), np.float32)
    vlab = np.zeros((len(ts), 14, 14, 3), np.float32)
    agent = np.zeros((len(ts), 2, 3)); pos = np.zeros((len(ts), 2, 6, 2)); vis = np.zeros((len(ts), 6))
    for si, t in enumerate(ts):
        x, y, h = ep.steps[t].agent
        s = float(rng.choice(STEP_CHOICES, p=STEP_P))
        n = rng.normal(0.0, ODOM, 2) if s > 0 else np.zeros(2)
        px, py = x - s * math.cos(h) + n[0], y - s * math.sin(h) + n[1]
        if not free_cam(px, py, ep.pillars):
            px, py = x, y
        poses = ((px, py, h), (x, y, h))
        qs = (ep.steps[t - 1].positions, ep.steps[t].positions)
        ids_prev = None
        for fi in (0, 1):
            img, depth, ids = t5.render(poses[fi], qs[fi], ep.pillars, width=224, height=224, return_ids=True)
            agent[si, fi] = poses[fi]; pos[si, fi] = qs[fi]
            if fi == 0:
                ids_prev = ids
            else:
                lab[si] = t11c1b.patch_labels_b(depth, ids)
                vis[si] = [int((ids == 100 + j).sum()) for j in range(6)]
                vlab[si] = E.vel_labels(ids_prev, ids, agent[si, 0], agent[si, 1], pos[si, 0], pos[si, 1])
            for k in kinds:
                if k == "DEFAULT":
                    out[k][si, fi] = t5.to_uint8(img)
                else:
                    im, _ = t5.render(poses[fi], qs[fi], ep.pillars, width=224, height=224,
                                      appearance=t5.appearance_for(k, ep_idx, t))
                    out[k][si, fi] = t5.to_uint8(im)
    return ep_idx, out, lab, vlab, agent, pos, vis


def build(ns, n, stride, offset, kinds, workers):
    jobs = [(ns, i, stride, offset, tuple(kinds)) for i in range(n)]
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn")) as ex:
        res = sorted(ex.map(render_job_loop, jobs), key=lambda r: r[0])
    frames = {k: np.concatenate([r[1][k] for r in res]) for k in kinds}
    return frames, *(np.concatenate([r[j] for r in res]) for j in (2, 3, 4, 5, 6))


def baselines(o4, o4p, calib, agent, pos, vis):
    """同一批样本（3 米内匹配上的检测）：速度当 0、两帧位置相减、Δ 用真值。"""
    err = {"zero": [], "posdiff": [], "true_delta": []}
    for k in range(len(o4)):
        a0, a1 = agent[k, 0], agent[k, 1]
        ego, dist = D.ego_of(a1, pos[k, 1]); ego0, _ = D.ego_of(a0, pos[k, 0])
        ok = [j for j in range(6) if vis[k, j] >= t11c1.MIN_VIS]
        if not ok:
            continue
        prev_dets = [d[0] for d in t11c1c.calibrated(o4p[k], *calib)]
        disp = np.array(a1[:2]) - np.array(a0[:2])
        for p, _, _ in E.decode_with_comps(o4[k], *calib):
            j = min(ok, key=lambda j: math.hypot(p[0] - ego[j, 0], p[1] - ego[j, 1]))
            if math.hypot(p[0] - ego[j, 0], p[1] - ego[j, 1]) > t11c1.MATCH or dist[j] > E.NEAR:
                continue
            vt = (pos[k, 1, j] - pos[k, 0, j]) / E.DT
            err["zero"].append(float(np.linalg.norm(vt)))
            r0, b0 = E.polar_of(a0, pos[k, 0, j]); r1, b1 = E.polar_of(a1, pos[k, 1, j])
            err["true_delta"].append(float(np.linalg.norm(E.velocity_from(p, a1[2], a0[2], r1 - r0, E.wrap(b1 - b0), disp) - vt)))
            if prev_dets:
                q = min(prev_dets, key=lambda d: math.hypot(d[0] - ego0[j, 0], d[1] - ego0[j, 1]))
                if math.hypot(q[0] - ego0[j, 0], q[1] - ego0[j, 1]) <= t11c1.MATCH:
                    c1, s1, c0, s0 = math.cos(a1[2]), math.sin(a1[2]), math.cos(a0[2]), math.sin(a0[2])
                    w1 = np.array([p[0] * c1 - p[1] * s1, p[0] * s1 + p[1] * c1])
                    w0 = np.array([q[0] * c0 - q[1] * s0, q[0] * s0 + q[1] * c0])
                    err["posdiff"].append(float(np.linalg.norm((w1 - w0 + disp) / E.DT - vt)))
    return {k: (float(np.median(v)) if v else None) for k, v in err.items()}


def delta_errors(o4, o7, calib, agent, pos, vis):
    """有读数的匹配检测上，网络 Δr、Δb 与真值之差的中位数。"""
    dr, db = [], []
    for k in range(len(o4)):
        a0, a1 = agent[k, 0], agent[k, 1]
        ego, dist = D.ego_of(a1, pos[k, 1])
        ok = [j for j in range(6) if vis[k, j] >= t11c1.MIN_VIS]
        if not ok:
            continue
        for p, comp, w in E.decode_with_comps(o4[k], *calib):
            j = min(ok, key=lambda j: math.hypot(p[0] - ego[j, 0], p[1] - ego[j, 1]))
            if math.hypot(p[0] - ego[j, 0], p[1] - ego[j, 1]) > t11c1.MATCH or dist[j] > E.NEAR:
                continue
            ro = E.readout(o7[k], comp, w)
            if ro is None:
                continue
            r0, b0 = E.polar_of(a0, pos[k, 0, j]); r1, b1 = E.polar_of(a1, pos[k, 1, j])
            dr.append(abs(ro[0] - (r1 - r0))); db.append(abs(ro[1] - E.wrap(b1 - b0)))
    return {"dr_median": float(np.median(dr)) if dr else None, "db_median": float(np.median(db)) if db else None}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--steps", type=int, default=18000)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--n-train", type=int, default=t5.N_TRAIN)
    ap.add_argument("--n-eval", type=int, default=t5.N_EVAL)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    fh = open(t5.LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else t5.ROOT / args.out
    (out / "ckpt").mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.txt", "w")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    t0 = time.time()
    kinds = [f"augv{j}" for j in range(t11c1b.N_VIEWS)]
    tr_frames, tr_lab, tr_vlab, tr_ag, _, _ = build("dirchk-t5-train", args.n_train, t5.TRAIN_STRIDE, 1, kinds, args.workers)
    views = [tr_frames[k] for k in kinds]
    m = tr_lab[..., 0] > 0
    moved = np.linalg.norm(tr_ag[:, 1, :2] - tr_ag[:, 0, :2], axis=-1)
    log(f"[data] 训练 {len(tr_lab)} × {len(kinds)} 套外观（回路式帧对，后退距离中位 {np.median(moved):.3f}，原地 {np.mean(moved < 1e-9):.2f}）；"
        f"正样本 patch 里前帧可见占 {tr_vlab[..., 0][m].mean():.3f}；Δr 绝对值中位 {np.nanmedian(np.abs(tr_vlab[..., 1][m])):.3f}，"
        f"Δb {np.nanmedian(np.abs(tr_vlab[..., 2][m])):.4f}；{time.time() - t0:.0f}s")
    sets = {}
    for ns, ks in ((t11c1c.CAL_NS, t11c1c.CAL_KINDS), (t11c1c.TEST_NS, ("DEFAULT", "SHIFT_ALL"))):
        sets[ns] = build(ns, args.n_eval, t5.EVAL_STRIDE, 3, list(ks), args.workers)
        log(f"[data] {ns}：{len(sets[ns][1])} 个样本；{time.time() - t0:.0f}s")
    cal_runs = json.loads((HERE / "t11c1c" / "results.json").read_text())["runs"]
    rows = []
    f3 = lambda x: "—" if x is None else f"{x:.3f}"  # noqa: E731
    for seed in (int(s) for s in args.seeds.split(",")):
        ck = HERE / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        base = t11c1b.make_net(seed); base.load_weights(str(ck))
        cal = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        calib = (np.array(cal["centers"]), np.array(cal["offsets"]))
        net = E.make_vnet(seed, ck)
        tr = E.train(net, t5c.MultiView(views, np.random.default_rng([seed, 77])), tr_lab, tr_vlab,
                     args.steps, args.batch, args.lr, seed, log)
        vck = out / "ckpt" / f"detv-s{seed}.safetensors"
        net.save_weights(str(vck))
        row = {"seed": seed, "train": tr, "scales": {"dr": E.DR_SCALE, "db": E.DB_SCALE},
               "detector_sha256": hashlib.sha256(ck.read_bytes()).hexdigest(),
               "vnet_sha256": hashlib.sha256(vck.read_bytes()).hexdigest(), "eval": {}}
        fr, _, vl, ag, ps, vs = sets[t11c1c.CAL_NS]
        have_all = []
        for kind in t11c1c.CAL_KINDS:
            _, have = E.evaluate(t11c1c.infer(base, fr[kind]), t11c1c.infer(net, fr[kind]), calib, ag, ps, vs, vl)
            have_all += have
        c, s = E.fit_sigma_v(have_all)
        row["sigma_v"] = {"centers": c, "sigma": s, "n_pairs": len(have_all)}
        log(f"[s{seed}] σ_v(r)：{len(have_all)} 对；" + "，".join(f"{a:.1f} 米 {b:.3f}" for a, b in zip(c, s)))
        fr, _, vl, ag, ps, vs = sets[t11c1c.TEST_NS]
        for kind in ("DEFAULT", "SHIFT_ALL"):
            o4, o7 = t11c1c.infer(base, fr[kind]), t11c1c.infer(net, fr[kind])
            o4p = t11c1c.infer(base, np.stack([fr[kind][:, 0], fr[kind][:, 0]], 1))
            res, _ = E.evaluate(o4, o7, calib, ag, ps, vs, vl)
            res["baselines"] = baselines(o4, o4p, calib, ag, ps, vs)
            res["delta_err"] = delta_errors(o4, o7, calib, ag, ps, vs)
            row["eval"][kind] = res
            log(f"[s{seed} {kind}] 3 米内 {res['n_match']} 个匹配，有读数 {res['coverage']:.3f}；速度误差中位 {f3(res['vel_err_median'])}"
                f"（径向 {f3(res['radial_median'])}、切向 {f3(res['tangential_median'])}）；"
                + "，".join(f"{k} 米 {f3(v['median'])}" for k, v in res["by_range"].items())
                + f" | Δr 误差 {f3(res['delta_err']['dr_median'])}、Δb {f3(res['delta_err']['db_median'])}"
                + " | 对照：" + "，".join(f"{k} {f3(v)}" for k, v in res["baselines"].items()))
        rows.append(row)
        (out / "results.json").write_text(json.dumps({"runs": rows, "args": vars(args) | {"out": str(args.out)}},
                                                     ensure_ascii=False, indent=1))
    mean = lambda kind, key: float(np.mean([r["eval"][kind][key] for r in rows]))  # noqa: E731
    v = {"default_vel_err": mean("DEFAULT", "vel_err_median"), "shift_vel_err": mean("SHIFT_ALL", "vel_err_median"),
         "default_coverage": mean("DEFAULT", "coverage"), "shift_coverage": mean("SHIFT_ALL", "coverage")}
    v["pass"] = bool(v["default_vel_err"] <= 0.30 and v["shift_vel_err"] <= 0.35 and min(v["default_coverage"], v["shift_coverage"]) >= 0.6)
    log(f"[判定] DEFAULT 误差 {v['default_vel_err']:.3f}（有读数 {v['default_coverage']:.3f}），SHIFT_ALL {v['shift_vel_err']:.3f}"
        f"（有读数 {v['shift_coverage']:.3f}） → {'成立' if v['pass'] else '不成立'}")
    (out / "results.json").write_text(json.dumps({"runs": rows, "verdict": v, "args": vars(args) | {"out": str(args.out)}},
                                                 ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
