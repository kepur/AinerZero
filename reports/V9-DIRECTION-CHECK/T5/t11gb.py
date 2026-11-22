"""T11g-b（方向验证板，探索，不算证据）：盘心回归加长训练。

从各种子的 T11g 权重（T5/t11g/ckpt/detg-s{seed}）接着训 18000 步：学习率 2e-4，前 1000 步线性预热，之后余弦退到 0。
数据、损失、解码、距离校准、判据都同 T11g（t11g.py）；另报径向、横向分开的误差。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11g-b 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11gb.py --out reports/V9-DIRECTION-CHECK/T5/t11g-b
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
import t5c  # noqa: E402
import t11c1  # noqa: E402
import t11c1b  # noqa: E402
import t11c1b_diag as D  # noqa: E402
import t11c1c  # noqa: E402
import t11g as TG  # noqa: E402
from ainerzero.v9.experiments.s4.assign import hungarian  # noqa: E402

ARMS = ("base", "G", "G_raw")


def train_gb(net, frames, lab, clab, steps, batch, lr, seed, log):
    import mlx.core as mx
    import mlx.nn as nn
    import mlx.optimizers as optim

    def sched(step):
        s = mx.minimum(step, steps).astype(mx.float32)
        return lr * mx.minimum(1.0, (s + 1) / TG.WARMUP) * 0.5 * (1 + mx.cos(math.pi * s / steps))

    opt = optim.AdamW(learning_rate=sched, weight_decay=0.01)
    rng = np.random.default_rng([seed, 1127])

    def masked_l1(pred, y, m):
        return mx.sum(mx.abs(pred - mx.where(m > 0, y, 0.0)) * m) / (mx.sum(m) + 1e-6)

    def loss_fn(model, x, y, yc):                                    # 与 t11g.train_g 相同
        o = model(x)
        pos = y[..., 0]
        tot = mx.mean(t11c1b.POS_W * pos * nn.softplus(-o[..., 0]) + (1 - pos) * nn.softplus(o[..., 0]))
        for ch, c in ((1, 2), (2, 3), (3, 4)):
            tot = tot + masked_l1(o[..., ch], y[..., c], pos * (~mx.isnan(y[..., c])).astype(mx.float32))
        m = pos * (~mx.isnan(yc[..., 0])).astype(mx.float32)
        tot = tot + masked_l1(o[..., 4] / TG.LR_SCALE, yc[..., 0] / TG.LR_SCALE, m) + masked_l1(o[..., 5] / TG.B_SCALE, yc[..., 1] / TG.B_SCALE, m)
        return tot

    vg = nn.value_and_grad(net, loss_fn)
    t0 = time.time(); losses = []
    for s in range(steps):
        idx = rng.integers(0, len(lab), batch)
        loss, g = vg(net, mx.array(t5.to_patches(frames[idx])), mx.array(lab[idx]), mx.array(clab[idx]))
        opt.update(net, g)
        mx.eval(net.parameters(), opt.state, loss)
        losses.append(float(loss))
        if (s + 1) % 1000 == 0:
            log(f"      step {s + 1} loss {np.mean(losses[-500:]):.4f} ({time.time() - t0:.0f}s)")
    return {"train_sec": round(time.time() - t0, 1), "final_loss": float(np.mean(losses[-200:]))}


def rad_lat(dets_all, agent, pos, vis):
    """与 t11g.evaluate 相同的配对；按真值距离分档的径向、横向误差中位数。"""
    rows = []
    for k, dets in enumerate(dets_all):
        ego, dist = D.ego_of(agent[k], pos[k])
        true_idx = [j for j in range(6) if vis[k, j] >= t11c1.MIN_VIS and dist[j] <= 7]
        keep = [d for d, _ in dets if math.hypot(*d) <= 7.5]
        if not keep or not true_idx:
            continue
        cost = np.array([[math.hypot(d[0] - ego[j, 0], d[1] - ego[j, 1]) for j in true_idx] for d in keep])
        for r, c in hungarian(cost):
            if cost[r, c] <= t11c1.MATCH:
                j = true_idx[c]; q = ego[j]; u = q / np.linalg.norm(q)
                e = np.asarray(keep[r]) - q
                rows.append((float(dist[j]), abs(float(e @ u)), abs(float(e @ np.array([-u[1], u[0]])))))
    rows = np.array(rows).reshape(-1, 3)
    out = {}
    for lo, hi in TG.BINS:
        m = (rows[:, 0] >= lo) & (rows[:, 0] < hi)
        out[f"{lo}-{hi}"] = {"radial": float(np.median(rows[m, 1])) if m.any() else None,
                             "lateral": float(np.median(rows[m, 2])) if m.any() else None}
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--steps", type=int, default=18000)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--from-dir", default="t11g")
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
    tr_frames, tr_lab, tr_clab, _, _, _ = TG.build_g("dirchk-t5-train", args.n_train, t5.TRAIN_STRIDE, 1, kinds, args.workers)
    views = [tr_frames[k] for k in kinds]
    log(f"[data] 训练 {len(tr_lab)} × {len(kinds)} 套外观；{time.time() - t0:.0f}s")
    sets = {}
    for ns, ks in ((t11c1c.CAL_NS, t11c1c.CAL_KINDS), (t11c1c.TEST_NS, ("DEFAULT", "SHIFT_ALL"))):
        fr, _, _, ag, ps, vs = TG.build_g(ns, args.n_eval, t5.EVAL_STRIDE, 3, list(ks), args.workers)
        sets[ns] = (fr, ag, ps, vs)
        log(f"[data] {ns}：{len(ag)} 个样本；{time.time() - t0:.0f}s")
    cal_runs = json.loads((HERE / "t11c1c" / "results.json").read_text())["runs"]
    g_runs = json.loads((HERE / args.from_dir / "results.json").read_text())["runs"]
    runs = []
    f3 = lambda x: "—" if x is None else f"{x:.3f}"  # noqa: E731
    for seed in (int(s) for s in args.seeds.split(",")):
        ck = HERE / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        ck0 = HERE / args.from_dir / "ckpt" / f"detg-s{seed}.safetensors"
        g0 = next(r for r in g_runs if r["seed"] == seed)
        if hashlib.sha256(ck0.read_bytes()).hexdigest() != g0["gnet_sha256"]:
            raise RuntimeError(f"{args.from_dir} detg-s{seed} 与登记的哈希不一致")
        base = t11c1b.make_net(seed); base.load_weights(str(ck))
        cal_base = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        net = TG.load_gnet(seed, ck, ck0)
        tr = train_gb(net, t5c.MultiView(views, np.random.default_rng([seed, 80])), tr_lab, tr_clab,
                      args.steps, args.batch, args.lr, seed, log)
        gck = out / "ckpt" / f"detg-s{seed}.safetensors"
        net.save_weights(str(gck))
        row = {"seed": seed, "train": tr, "from": {"dir": args.from_dir, "sha256": g0["gnet_sha256"]}, "schedule": "warmup1000+cosine",
               "scales": {"logr": TG.LR_SCALE, "b": TG.B_SCALE}, "detector_sha256": hashlib.sha256(ck.read_bytes()).hexdigest(),
               "gnet_sha256": hashlib.sha256(gck.read_bytes()).hexdigest(), "calibration": {}, "eval": {}, "rad_lat": {}}
        fr, ag, ps, vs = sets[t11c1c.CAL_NS]
        raws = []
        for kind in t11c1c.CAL_KINDS:
            ob, og = t11c1c.infer(base, fr[kind]), t11c1c.infer(net, fr[kind])
            raws += [TG.raw_G(ob[k], og[k]) for k in range(len(ob))]
        ag2, ps2, vs2 = (np.concatenate([a] * len(t11c1c.CAL_KINDS)) for a in (ag, ps, vs))
        row["calibration"]["G"] = TG.fit_calib(raws, ag2, ps2, vs2)
        log(f"[s{seed}] 距离校准 G {row['calibration']['G']['n_pairs']} 对，偏移 " + ",".join(f"{x:+.2f}" for x in row["calibration"]["G"]["offsets"]))
        fr, ag, ps, vs = sets[t11c1c.TEST_NS]
        for kind in ("DEFAULT", "SHIFT_ALL"):
            ob, og = t11c1c.infer(base, fr[kind]), t11c1c.infer(net, fr[kind])
            dets = {"base": [[(np.array(d[0]), 0) for d in t11c1c.calibrated(ob[k], np.array(cal_base["centers"]),
                                                                              np.array(cal_base["offsets"]))] for k in range(len(ob))],
                    "G": [TG.apply_calib(TG.raw_G(ob[k], og[k]), row["calibration"]["G"]) for k in range(len(ob))],
                    "G_raw": [TG.raw_G(ob[k], og[k]) for k in range(len(ob))]}
            row["eval"][kind] = {arm: TG.evaluate(dets[arm], ag, ps, vs) for arm in ARMS}
            row["rad_lat"][kind] = {arm: rad_lat(dets[arm], ag, ps, vs) for arm in ("base", "G")}
            for arm in ARMS:
                e = row["eval"][kind][arm]
                log(f"[s{seed} {kind} {arm:6s}] 精度 {e['precision']:.3f} 召回(≤5m) {e['recall5']:.3f} 误差中位(≤5m) {f3(e['err5_median'])} | "
                    + "，".join(f"{b} 米 {f3(x['median'])}" for b, x in e["by_range"].items()) + f" | 距离斜率 {e['range_slope']:.3f}"
                    + ("" if arm not in row["rad_lat"][kind] else " | 径向/横向 " + "，".join(
                        f"{b} {f3(x['radial'])}/{f3(x['lateral'])}" for b, x in row["rad_lat"][kind][arm].items())))
        runs.append(row)
        (out / "results.json").write_text(json.dumps({"runs": runs, "args": vars(args) | {"out": str(args.out)}},
                                                     ensure_ascii=False, indent=1))
    v = TG.judge(runs)
    log(f"[判定] 5 米内误差 {v['err5']:.3f}（≤ 0.09：{v['c1']}）；分档 " + "，".join(
        f"{b} {v['bins'][b]:.3f}/{v['base_bins'][b]:.3f}" for b in v["bins"]) + f"（≤ 0.55 倍：{v['c2']}）；召回 {v['recall']:.3f}/{v['base_recall']:.3f}，"
        f"精度 {v['precision']:.3f}/{v['base_precision']:.3f}（{v['c3']}）；全换误差 {v['shift_err5']:.3f}、召回 {v['shift_recall']:.3f}（{v['c4']}）；"
        f"距离斜率 " + "，".join(f"{k} {s:.3f}" for k, s in v["slopes"].items()) + f"（{v['c5']}） → {'成立' if v['pass'] else '不成立'}")
    (out / "results.json").write_text(json.dumps({"runs": runs, "verdict": v, "args": vars(args) | {"out": str(args.out)}},
                                                 ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
