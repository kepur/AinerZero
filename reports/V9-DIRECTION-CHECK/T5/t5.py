"""T5（方向验证板，探索，不算证据）：训练时随机换外观，视觉前端能不能在没见过的外观上读出圆盘占据。

复用 S5：渲染器 render（DEFAULT / SHIFT_BG / SHIFT_ALL）、学生编码器 Student、占据标签 labels._occupancy_grid、
AP 口径 metrics.grid_ap。缩小：每个样本只取一个管长（相邻两帧 224²，196 个 token）。
读出头仿 S5 FlatHead（逐 token 4 分 + 线性到 12×7）；端到端训练，损失 = 占据 BCE + 逐块对数深度与天空占比 L1（同 S5 A0）。
臂：none（只用 DEFAULT）、aug（每个样本随机外观）、aug_hold（同 aug，但圆盘颜色避开 SHIFT_ALL 圆盘色相 ±40°）。
数据：新的探索命名空间 dirchk-t5-train（60 个世界）、dirchk-t5-eval（20 个世界），不碰登记分区。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T5 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t5.py --out reports/V9-DIRECTION-CHECK/T5/t5
"""
from __future__ import annotations

import argparse
import colorsys
from concurrent.futures import ProcessPoolExecutor
import fcntl
import json
import multiprocessing as mp
from pathlib import Path
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from ainerzero.v9.experiments.s4 import world as W4  # noqa: E402
from ainerzero.v9.experiments.s5 import labels as LB  # noqa: E402
from ainerzero.v9.experiments.s5 import metrics as MT  # noqa: E402
from ainerzero.v9.experiments.s5.render import DEFAULT, SHIFT_ALL, SHIFT_BG, Appearance, render, to_uint8  # noqa: E402

LOCK = ROOT / "artifacts" / "locks" / "m0-worker.lock"
N_TRAIN, N_EVAL, STEPS = 60, 20, 272
TRAIN_STRIDE, EVAL_STRIDE = 4, 8
HOLD_HUE = colorsys.rgb_to_hsv(*SHIFT_ALL.disk)[0]
HOLD_DEG, HOLD_MIN_SAT = 40.0, 0.25
ARM_CODE = {"none": 0, "aug": 1, "aug_hold": 2, "rand_eval": 3}


# ------------------------------------------------------------------ 外观
def _hue_dist_deg(rgb) -> float:
    h, s, _ = colorsys.rgb_to_hsv(*rgb)
    d = abs(h - HOLD_HUE) % 1.0
    return min(d, 1.0 - d) * 360.0, s


def random_appearance(rng: np.random.Generator, hold: bool) -> Appearance:
    def col():
        return tuple(float(x) for x in rng.uniform(0.05, 0.95, 3))

    sky, floor, wall, pillar = col(), col(), col(), col()
    while True:
        disk = col()
        dist, sat = _hue_dist_deg(disk)
        if not (hold and sat >= HOLD_MIN_SAT and dist < HOLD_DEG):
            break
    a = rng.uniform(0, 2 * np.pi)
    return Appearance(sky=sky, floor=floor, wall=wall, pillar=pillar, disk=disk,
                      checker_size=float(rng.uniform(0.5, 2.0)), stripe_width=float(rng.uniform(0.2, 0.8)),
                      light_dir=(float(np.cos(a)), float(np.sin(a))), fog_coeff=float(rng.uniform(0.02, 0.15)),
                      floor_shade_coeff=float(rng.uniform(0.04, 0.14)))


def appearance_for(kind: str, ep_idx: int, t: int):
    if kind == "DEFAULT":
        return DEFAULT
    if kind == "SHIFT_BG":
        return SHIFT_BG
    if kind == "SHIFT_ALL":
        return SHIFT_ALL
    code = {"aug": "aug", "aug_hold": "aug_hold", "RAND": "rand_eval"}[kind]
    rng = np.random.default_rng([20261119, ARM_CODE[code], ep_idx, t])
    return random_appearance(rng, hold=(kind == "aug_hold"))


# ------------------------------------------------------------------ 渲染（工作进程里跑，纯 NumPy）
def _patch_labels(depth: np.ndarray, ids: np.ndarray):
    d = depth.reshape(14, 16, 14, 16).transpose(0, 2, 1, 3).reshape(14, 14, 256)
    i = ids.reshape(14, 16, 14, 16).transpose(0, 2, 1, 3).reshape(14, 14, 256)
    sky = (i == -2) | ~np.isfinite(d)
    sky_frac = sky.mean(-1).astype(np.float32)
    lz = np.log(np.maximum(np.where(sky, 1.0, d), 0.5))
    n = (~sky).sum(-1)
    logd = np.where(n > 0, (lz * ~sky).sum(-1) / np.maximum(n, 1), np.nan).astype(np.float32)
    return logd, sky_frac


def render_episode(job):
    """job = (ns, ep_idx, stride, offset, kinds)。返回该世界所有样本：各外观的两帧 uint8，以及标签。"""
    ns, ep_idx, stride, offset, kinds = job
    ep = W4.generate_episode(ns, ep_idx, 6, steps=STEPS)
    ts = list(range(offset, STEPS, stride))
    out = {k: np.zeros((len(ts), 2, 224, 224, 3), np.uint8) for k in kinds}
    occ = np.zeros((len(ts), 12, 7), np.uint8)
    logd = np.zeros((len(ts), 2, 14, 14), np.float32)
    sky = np.zeros((len(ts), 2, 14, 14), np.float32)
    for si, t in enumerate(ts):
        for fi, tt in enumerate((t - 1, t)):
            st = ep.steps[tt]
            img, depth, ids = render(st.agent, st.positions, ep.pillars, width=224, height=224, return_ids=True)
            logd[si, fi], sky[si, fi] = _patch_labels(depth, ids)
            if fi == 1:
                occ[si] = LB._occupancy_grid(st, ep.pillars, precomputed_frame=(img, depth, ids))
            for k in kinds:
                if k == "DEFAULT":
                    out[k][si, fi] = to_uint8(img)
                else:
                    im, _ = render(st.agent, st.positions, ep.pillars, width=224, height=224,
                                   appearance=appearance_for(k, ep_idx, t))
                    out[k][si, fi] = to_uint8(im)
    return ep_idx, out, occ, logd, sky


def build(ns: str, n: int, stride: int, offset: int, kinds: list, workers: int):
    jobs = [(ns, i, stride, offset, tuple(kinds)) for i in range(n)]
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn")) as ex:
        res = sorted(ex.map(render_episode, jobs), key=lambda r: r[0])
    frames = {k: np.concatenate([r[1][k] for r in res]) for k in kinds}
    return frames, np.concatenate([r[2] for r in res]), np.concatenate([r[3] for r in res]), \
        np.concatenate([r[4] for r in res])


def to_patches(frames_u8: np.ndarray) -> np.ndarray:
    """[B, 2, 224, 224, 3] uint8 -> [B, 196, 1536] float32，顺序与 S5 tubelet_patches 一致 (h, w | dt, dh, dw, c)。"""
    B = frames_u8.shape[0]
    x = frames_u8.reshape(B, 2, 14, 16, 14, 16, 3).transpose(0, 2, 4, 1, 3, 5, 6)
    return x.reshape(B, 196, 1536).astype(np.float32) / 255.0


# ------------------------------------------------------------------ 模型与训练（MLX，只在主进程导入）
def make_model(seed: int):
    import mlx.core as mx
    import mlx.nn as nn
    from ainerzero.v9.experiments.s5.student import Student

    class Net(nn.Module):
        def __init__(self):
            super().__init__()
            self.student = Student(d=192, depth=6, heads=3, num_tokens=196)
            self.norm = nn.LayerNorm(192)
            self.score = nn.Linear(192, 4)
            self.position = nn.Linear(196 * 4, 84)
            self.depth = nn.Linear(192, 4)

        def __call__(self, patches):
            tok, _ = self.student(patches)
            B = tok.shape[0]
            occ = self.position(self.score(self.norm(tok)).reshape(B, 196 * 4)).reshape(B, 12, 7)
            dep = self.depth(tok).reshape(B, 14, 14, 4).transpose(0, 3, 1, 2)   # [B, 4, 14, 14]
            return occ, dep[:, :2], dep[:, 2:]

    mx.random.seed(seed)
    net = Net()
    mx.eval(net.parameters())
    return net


def train(net, frames, occ, logd, sky, steps: int, batch: int, lr: float, seed: int, log,
          eval_at=(), on_eval=None) -> dict:
    import mlx.core as mx
    import mlx.nn as nn
    import mlx.optimizers as optim

    opt = optim.AdamW(learning_rate=lr, weight_decay=0.01)
    rng = np.random.default_rng(seed)

    def loss_fn(model, x, y_occ, y_logd, y_sky):
        p_occ, p_logd, p_sky = model(x)
        l_occ = nn.losses.binary_cross_entropy(p_occ, y_occ, with_logits=True, reduction="mean")
        valid = ~mx.isnan(y_logd)
        v = valid.astype(mx.float32)
        l_d = mx.sum(mx.abs(p_logd - mx.where(valid, y_logd, 0.0)) * v) / (mx.sum(v) + 1e-6)
        l_s = mx.mean(mx.abs(p_sky - y_sky))
        return l_occ + l_d + l_s

    vg = nn.value_and_grad(net, loss_fn)
    n = len(occ)
    t0 = time.time()
    losses = []
    for s in range(steps):
        idx = rng.integers(0, n, batch)
        x = mx.array(to_patches(frames[idx]))
        loss, g = vg(net, x, mx.array(occ[idx].astype(np.float32)), mx.array(logd[idx]), mx.array(sky[idx]))
        opt.update(net, g)
        mx.eval(net.parameters(), opt.state, loss)
        losses.append(float(loss))
        if (s + 1) % 500 == 0:
            log(f"      step {s + 1} loss {np.mean(losses[-500:]):.4f} ({time.time() - t0:.0f}s)")
        if on_eval is not None and (s + 1) in eval_at:
            on_eval(s + 1, float(np.mean(losses[-200:])))
    return {"train_sec": round(time.time() - t0, 1), "final_loss": float(np.mean(losses[-200:]))}


def predict(net, frames) -> np.ndarray:
    import mlx.core as mx
    out = []
    for i in range(0, len(frames), 64):
        p, _, _ = net(mx.array(to_patches(frames[i:i + 64])))
        out.append(np.array(p))
    return np.concatenate(out)


def score(scores: np.ndarray, occ: np.ndarray) -> dict:
    return {"ap": MT.grid_ap(scores, occ), "by_dist": MT.grid_ap_by_distance(scores, occ)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--arms", default="none,aug,aug_hold")
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--steps", type=int, default=3000)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--n-train", type=int, default=N_TRAIN)
    ap.add_argument("--n-eval", type=int, default=N_EVAL)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--eval-at", default="", help="中途评测的步数，逗号分隔（T5b 用）；最后一步总会评")
    args = ap.parse_args()
    eval_at = {int(s) for s in args.eval_at.split(",") if s}
    fh = open(LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.txt", "w")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    arms = args.arms.split(",")
    t0 = time.time()
    train_kinds = ["DEFAULT"] + [a for a in arms if a != "none"]
    tr_frames, tr_occ, tr_logd, tr_sky = build("dirchk-t5-train", args.n_train, TRAIN_STRIDE, 1, train_kinds, args.workers)
    tr_frames["none"] = tr_frames.pop("DEFAULT")
    log(f"[data] 训练 {len(tr_occ)} 个样本，正例率 {tr_occ.mean():.4f}，{time.time() - t0:.0f}s")
    t1 = time.time()
    eval_kinds = ["DEFAULT", "SHIFT_BG", "SHIFT_ALL", "RAND"]
    ev_frames, ev_occ, _, _ = build("dirchk-t5-eval", args.n_eval, EVAL_STRIDE, 3, eval_kinds, args.workers)
    p = float(ev_occ.mean())
    log(f"[data] 评测 {len(ev_occ)} 个样本，正例率 p={p:.4f}，{time.time() - t1:.0f}s")
    np.savez_compressed(out / "eval_labels.npz", occ=ev_occ)

    rows = []
    for seed in (int(s) for s in args.seeds.split(",")):
        for arm in arms:
            log(f"[s{seed} {arm}] 训练")
            net = make_model(seed)

            def evaluate(step=None, loss=None):
                res = {k: score(predict(net, ev_frames[k]), ev_occ) for k in eval_kinds}
                base = res["DEFAULT"]["ap"]
                for k in eval_kinds:
                    res[k]["rho"] = (res[k]["ap"] - p) / (base - p) if base > p else None
                log(f"   {'' if step is None else f'@{step} '}AP " +
                    " | ".join(f"{k}={res[k]['ap']:.3f}" for k in eval_kinds) + "   ρ " +
                    " | ".join(f"{k}={res[k]['rho']:.2f}" for k in eval_kinds if k != "DEFAULT"))
                return res

            by_step = {}

            def on_eval(step, loss):
                by_step[str(step)] = {"eval": evaluate(step), "loss": loss}

            tr = train(net, tr_frames[arm], tr_occ, tr_logd, tr_sky, args.steps, args.batch, args.lr, seed, log,
                       eval_at=eval_at - {args.steps}, on_eval=on_eval)
            res = evaluate()
            row = {"seed": seed, "arm": arm, "train": tr, "eval": res}
            if by_step:
                row["by_step"] = by_step
            rows.append(row)
            (out / "results.json").write_text(json.dumps(
                {"p_eval": p, "n_train": int(len(tr_occ)), "n_eval": int(len(ev_occ)), "runs": rows,
                 "hold": {"hue_deg": HOLD_HUE * 360, "band_deg": HOLD_DEG, "min_sat": HOLD_MIN_SAT},
                 "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
