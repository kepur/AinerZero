"""T11e-1c（方向验证板，探索，不算证据）：速度读出加每个 patch 的不确定性，按它加权。

从 T11e-1b 的读出权重接着训：输出头从 7 个通道加到 9 个（新增 Δr、Δb 各自的 log 尺度 s，从 0 开始）；
Δ 的损失从 L1 换成拉普拉斯负对数似然 |e|·exp(−s) + s（s 截在 [−4, 4]）；读数时块内每个 patch 的权重是
原检测器概率 × exp(−s)。帧对、缩放、其余损失、学习率与 T11e-1b 相同，再训 18000 步。判据同 T11e-1。
做法与判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11e-1c 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11e1c.py --out reports/V9-DIRECTION-CHECK/T5/t11e1c
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import numpy as np  # noqa: E402

import t5  # noqa: E402
import t5c  # noqa: E402
import t11c1b  # noqa: E402
import t11c1c  # noqa: E402
import t11e1 as E  # noqa: E402
import t11e1b as B  # noqa: E402  （导入时把 E 的缩放改成 0.02 / 0.01）

S_CLIP = 4.0
N_OUT = 9


def make_vnet9(seed, ck_base, ck_b=None):
    """T11e-1b 的 7 通道读出（ck_b 为 None 时用原检测器起步的 7 通道）+ 2 个 log 尺度通道。"""
    import mlx.core as mx
    import mlx.nn as nn
    v7 = E.make_vnet(seed, ck_base)
    if ck_b is not None:
        v7.load_weights(str(ck_b))

    class VDet9(nn.Module):
        def __init__(self):
            super().__init__()
            self.student = v7.student
            self.norm = v7.norm
            self.head = nn.Linear(192, N_OUT)

        def __call__(self, patches):
            tok, _ = self.student(patches)
            return self.head(self.norm(tok)).reshape(-1, 14, 14, N_OUT)

    net = VDet9()
    net.head.weight = mx.concatenate([v7.head.weight, mx.zeros((2, 192))], 0)
    net.head.bias = mx.concatenate([v7.head.bias, mx.zeros((2,))], 0)
    mx.eval(net.parameters())
    return net


def readout9(o, comp, w):
    """块内权重 = 原检测器概率 × exp(−s)；前帧可见的加权均值（只用概率）≤ 0.5 时没有读数。"""
    pv = 1 / (1 + np.exp(-np.array([o[a, b, 4] for a, b in comp])))
    if float((w * pv).sum() / w.sum()) <= E.PV_THR:
        return None
    vals = []
    for ch, sch, scale in ((5, 7, E.DR_SCALE), (6, 8, E.DB_SCALE)):
        s = np.clip(np.array([o[a, b, sch] for a, b in comp]), -S_CLIP, S_CLIP)
        ww = w * np.exp(-s)
        vals.append(float((ww * np.array([o[a, b, ch] for a, b in comp])).sum() / ww.sum()) * scale)
    return vals[0], vals[1]


def train(net, frames, lab, vlab, steps, batch, lr, seed, log):
    import mlx.core as mx
    import mlx.nn as nn
    import mlx.optimizers as optim

    opt = optim.AdamW(learning_rate=lr, weight_decay=0.01)
    rng = np.random.default_rng([seed, 1102])

    def masked_l1(pred, y, m):
        return mx.sum(mx.abs(pred - mx.where(m > 0, y, 0.0)) * m) / (mx.sum(m) + 1e-6)

    def masked_nll(pred, s, y, m):
        s = mx.clip(s, -S_CLIP, S_CLIP)
        return mx.sum((mx.abs(pred - mx.where(m > 0, y, 0.0)) * mx.exp(-s) + s) * m) / (mx.sum(m) + 1e-6)

    def loss_fn(model, x, y, yv):
        o = model(x)
        pos = y[..., 0]
        tot = mx.mean(t11c1b.POS_W * pos * nn.softplus(-o[..., 0]) + (1 - pos) * nn.softplus(o[..., 0]))
        for ch, yc in ((1, 2), (2, 3), (3, 4)):
            tot = tot + masked_l1(o[..., ch], y[..., yc], pos * (~mx.isnan(y[..., yc])).astype(mx.float32))
        pv = yv[..., 0]
        tot = tot + mx.sum(pos * (pv * nn.softplus(-o[..., 4]) + (1 - pv) * nn.softplus(o[..., 4]))) / (mx.sum(pos) + 1e-6)
        mv = pos * (~mx.isnan(yv[..., 1])).astype(mx.float32)
        tot = tot + masked_nll(o[..., 5], o[..., 7], yv[..., 1] / E.DR_SCALE, mv)
        tot = tot + masked_nll(o[..., 6], o[..., 8], yv[..., 2] / E.DB_SCALE, mv)
        return tot

    vg = nn.value_and_grad(net, loss_fn)
    t0 = time.time(); losses = []
    for s in range(steps):
        idx = rng.integers(0, len(lab), batch)
        loss, g = vg(net, mx.array(t5.to_patches(frames[idx])), mx.array(lab[idx]), mx.array(vlab[idx]))
        opt.update(net, g)
        mx.eval(net.parameters(), opt.state, loss)
        losses.append(float(loss))
        if (s + 1) % 1000 == 0:
            log(f"      step {s + 1} loss {np.mean(losses[-500:]):.4f} ({time.time() - t0:.0f}s)")
    return {"train_sec": round(time.time() - t0, 1), "final_loss": float(np.mean(losses[-200:]))}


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
    ap.add_argument("--from-dir", default="t11e1b", help="接着训的读出目录（T5 下）")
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

    E.readout = readout9                      # E.evaluate 里的读数换成按不确定性加权
    t0 = time.time()
    kinds = [f"augv{j}" for j in range(t11c1b.N_VIEWS)]
    tr_frames, tr_lab, tr_vlab, _, _, _ = B.build("dirchk-t5-train", args.n_train, t5.TRAIN_STRIDE, 1, kinds, args.workers)
    views = [tr_frames[k] for k in kinds]
    log(f"[data] 训练 {len(tr_lab)} × {len(kinds)} 套外观（回路式帧对，同 T11e-1b）；{time.time() - t0:.0f}s")
    sets = {}
    for ns, ks in ((t11c1c.CAL_NS, t11c1c.CAL_KINDS), (t11c1c.TEST_NS, ("DEFAULT", "SHIFT_ALL"))):
        sets[ns] = B.build(ns, args.n_eval, t5.EVAL_STRIDE, 3, list(ks), args.workers)
        log(f"[data] {ns}：{len(sets[ns][1])} 个样本；{time.time() - t0:.0f}s")
    cal_runs = json.loads((HERE / "t11c1c" / "results.json").read_text())["runs"]
    from_runs = {r["seed"]: r for r in json.loads((HERE / args.from_dir / "results.json").read_text())["runs"]}
    rows = []
    f3 = lambda x: "—" if x is None else f"{x:.3f}"  # noqa: E731
    for seed in (int(s) for s in args.seeds.split(",")):
        ck = HERE / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        ck_b = HERE / args.from_dir / "ckpt" / f"detv-s{seed}.safetensors"
        if hashlib.sha256(ck_b.read_bytes()).hexdigest() != from_runs[seed]["vnet_sha256"]:
            raise RuntimeError(f"{ck_b} 与 {args.from_dir} 登记的哈希不一致")
        base = t11c1b.make_net(seed); base.load_weights(str(ck))
        cal = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        calib = (np.array(cal["centers"]), np.array(cal["offsets"]))
        net = make_vnet9(seed, ck, ck_b)
        tr = train(net, t5c.MultiView(views, np.random.default_rng([seed, 78])), tr_lab, tr_vlab,
                   args.steps, args.batch, args.lr, seed, log)
        vck = out / "ckpt" / f"detv-s{seed}.safetensors"
        net.save_weights(str(vck))
        row = {"seed": seed, "train": tr, "scales": {"dr": E.DR_SCALE, "db": E.DB_SCALE}, "head": N_OUT,
               "from": {"dir": args.from_dir, "vnet_sha256": from_runs[seed]["vnet_sha256"]},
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
            o4, o9 = t11c1c.infer(base, fr[kind]), t11c1c.infer(net, fr[kind])
            o4p = t11c1c.infer(base, np.stack([fr[kind][:, 0], fr[kind][:, 0]], 1))
            res, _ = E.evaluate(o4, o9, calib, ag, ps, vs, vl)
            res["baselines"] = B.baselines(o4, o4p, calib, ag, ps, vs)
            res["delta_err"] = B.delta_errors(o4, o9, calib, ag, ps, vs)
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
