"""T11e-1e（方向验证板，探索，不算证据）：4 帧输入读速度（离线）。

读出网络改看 t−3…t 四帧（每个 patch 3072 维），从各种子的 T11e-1b 读出权重出发：输入层新加两帧的权重置零、
后两帧照搬；输出头从 7 个通道加到 10 个，新 3 个（t−3 帧可见、t−3→t 的 Δr₃、Δb₃）从 T11e-1b 的速度通道复制、
缩放取 3 倍（0.06 / 0.03）。开训前网络与 T11e-1b 逐元素相同（脚本里断言）。位置仍由原检测器看 t−1、t 给出。
v₃ = [R(h_t)·p − R(h_{t−3})·polar(r − Δr₃, b − Δb₃) + 自己 3 步的位移] / (3·DT)。
判据见 reports/V9-DIRECTION-CHECK/BOARD.md 的 T11e-1e 细化。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11e1e.py --out reports/V9-DIRECTION-CHECK/T5/t11e1e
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
import t11e1b as B  # noqa: E402  （导入时把 E 的一步缩放改成 0.02 / 0.01，与 T11e-1b 的权重一致）

NF = 4
DR3, DB3 = 0.06, 0.03
HEAD = 10
WARMUP = 1000
FAR = 5.0
RANGE_BINS = ((0.0, 1.5), (1.5, 3.0))
SLOPE_OK = (0.85, 1.15)
SIG_BINS = 5
ARMS = ("v3", "v1", "b1", "zero", "posdiff1", "posdiff3", "true1", "true3")


def render_job4(job):
    """回路式 4 帧：朝向都取当前朝向，每步沿朝向往回退 s（独立取），s > 0 加里程计噪声；盘取 t−3…t。"""
    ns, ep_idx, stride, offset, kinds = job
    ep = t5.W4.generate_episode(ns, ep_idx, 6, steps=t5.STEPS)
    rng = np.random.default_rng([zlib.crc32(ns.encode()), ep_idx, 1125])
    ts = list(range(offset, t5.STEPS, stride))
    out = {k: np.zeros((len(ts), NF, 224, 224, 3), np.uint8) for k in kinds}
    lab = np.zeros((len(ts), 14, 14, 5), np.float32)
    vlab1 = np.zeros((len(ts), 14, 14, 3), np.float32)
    vlab3 = np.zeros((len(ts), 14, 14, 3), np.float32)
    agent = np.zeros((len(ts), NF, 3)); pos = np.zeros((len(ts), NF, 6, 2)); vis = np.zeros((len(ts), 6))
    for si, t in enumerate(ts):
        x, y, h = ep.steps[t].agent
        poses = [(x, y, h)]
        for _ in range(NF - 1):
            cx, cy, _ = poses[0]
            s = float(rng.choice(B.STEP_CHOICES, p=B.STEP_P))
            n = rng.normal(0.0, B.ODOM, 2) if s > 0 else np.zeros(2)
            px, py = cx - s * math.cos(h) + n[0], cy - s * math.sin(h) + n[1]
            if not B.free_cam(px, py, ep.pillars):
                px, py = cx, cy
            poses.insert(0, (px, py, h))
        qs = [ep.steps[t - NF + 1 + f].positions for f in range(NF)]
        ids_all = []
        for fi in range(NF):
            img, depth, ids = t5.render(poses[fi], qs[fi], ep.pillars, width=224, height=224, return_ids=True)
            agent[si, fi] = poses[fi]; pos[si, fi] = qs[fi]
            ids_all.append(ids)
            if fi == NF - 1:
                lab[si] = t11c1b.patch_labels_b(depth, ids)
                vis[si] = [int((ids == 100 + j).sum()) for j in range(6)]
                vlab1[si] = E.vel_labels(ids_all[-2], ids, agent[si, -2], agent[si, -1], pos[si, -2], pos[si, -1])
                vlab3[si] = E.vel_labels(ids_all[0], ids, agent[si, 0], agent[si, -1], pos[si, 0], pos[si, -1])
            for k in kinds:
                if k == "DEFAULT":
                    out[k][si, fi] = t5.to_uint8(img)
                else:
                    im, _ = t5.render(poses[fi], qs[fi], ep.pillars, width=224, height=224,
                                      appearance=t5.appearance_for(k, ep_idx, t))
                    out[k][si, fi] = t5.to_uint8(im)
    return ep_idx, out, lab, vlab1, vlab3, agent, pos, vis


def build4(ns, n, stride, offset, kinds, workers):
    jobs = [(ns, i, stride, offset, tuple(kinds)) for i in range(n)]
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn")) as ex:
        res = sorted(ex.map(render_job4, jobs), key=lambda r: r[0])
    frames = {k: np.concatenate([r[1][k] for r in res]) for k in kinds}
    return frames, *(np.concatenate([r[j] for r in res]) for j in (2, 3, 4, 5, 6, 7))


def to_patches4(fr):
    """[B, NF, 224, 224, 3] uint8 -> [B, 196, NF·768]，排列 (h, w | dt, dh, dw, c)，与 t5.to_patches 一致。"""
    Bn, T = fr.shape[:2]
    x = fr.reshape(Bn, T, 14, 16, 14, 16, 3).transpose(0, 2, 4, 1, 3, 5, 6)
    return x.reshape(Bn, 196, T * 768).astype(np.float32) / 255.0


def infer4(net, fr):
    import mlx.core as mx
    return np.concatenate([np.array(net(mx.array(to_patches4(fr[i:i + 32])))) for i in range(0, len(fr), 32)])


def vdet4_class():
    import mlx.nn as nn

    class VDet4(nn.Module):
        def __init__(self, student, norm):
            super().__init__()
            self.student = student
            self.norm = norm
            self.head = nn.Linear(192, HEAD)

        def __call__(self, patches):
            tok, _ = self.student(patches)
            return self.head(self.norm(tok)).reshape(-1, 14, 14, HEAD)
    return VDet4


def make_vnet4(seed, ck_base, ck_1b):
    """T11e-1b 读出 → 4 帧：输入层前两帧置零、后两帧照搬；头的 7..9 从 4..6 复制。"""
    import mlx.core as mx
    import mlx.nn as nn
    v = E.make_vnet(seed, ck_base)
    v.load_weights(str(ck_1b))
    W, b = v.student.embed.weight, v.student.embed.bias            # [192, 1536]：(t−1, t)
    emb = nn.Linear(NF * 768, 192)
    emb.weight = mx.concatenate([mx.zeros((192, (NF - 2) * 768)), W], 1)
    emb.bias = b
    v.student.embed = emb
    net = vdet4_class()(v.student, v.norm)
    net.head.weight = mx.concatenate([v.head.weight, v.head.weight[4:7]], 0)
    net.head.bias = mx.concatenate([v.head.bias, v.head.bias[4:7]], 0)
    mx.eval(net.parameters())
    return net


def load_vnet4(seed, ck_base, ck4):
    """回路里用：按同样结构建网络，再载入 4 帧权重。"""
    net = make_vnet4(seed, ck_base, HERE / "t11e1b" / "ckpt" / f"detv-s{seed}.safetensors")
    net.load_weights(str(ck4))
    return net


def train4(net, frames, lab, vlab1, vlab3, steps, batch, lr, seed, log):
    import mlx.core as mx
    import mlx.nn as nn
    import mlx.optimizers as optim

    # 线性预热 WARMUP 步：冒烟时不预热 20 步就把一步读出从 0.42 推到 0.83（Adam 头几步每个参数都按满学习率走）
    opt = optim.AdamW(learning_rate=lambda step: lr * mx.minimum(1.0, (step + 1) / WARMUP), weight_decay=0.01)
    rng = np.random.default_rng([seed, 1125])

    def masked_l1(pred, y, m):
        return mx.sum(mx.abs(pred - mx.where(m > 0, y, 0.0)) * m) / (mx.sum(m) + 1e-6)

    def bce_on(pos, logit, y):
        return mx.sum(pos * (y * nn.softplus(-logit) + (1 - y) * nn.softplus(logit))) / (mx.sum(pos) + 1e-6)

    def loss_fn(model, x, y, yv1, yv3):
        o = model(x)
        pos = y[..., 0]
        tot = mx.mean(t11c1b.POS_W * pos * nn.softplus(-o[..., 0]) + (1 - pos) * nn.softplus(o[..., 0]))
        for ch, yc in ((1, 2), (2, 3), (3, 4)):
            tot = tot + masked_l1(o[..., ch], y[..., yc], pos * (~mx.isnan(y[..., yc])).astype(mx.float32))
        for (c_pv, c_dr, c_db, sr, sb), yv in (((4, 5, 6, E.DR_SCALE, E.DB_SCALE), yv1), ((7, 8, 9, DR3, DB3), yv3)):
            tot = tot + bce_on(pos, o[..., c_pv], yv[..., 0])
            mv = pos * (~mx.isnan(yv[..., 1])).astype(mx.float32)
            tot = tot + masked_l1(o[..., c_dr], yv[..., 1] / sr, mv) + masked_l1(o[..., c_db], yv[..., 2] / sb, mv)
        return tot

    vg = nn.value_and_grad(net, loss_fn)
    t0 = time.time(); losses = []
    for s in range(steps):
        idx = rng.integers(0, len(lab), batch)
        loss, g = vg(net, mx.array(to_patches4(frames[idx])), mx.array(lab[idx]), mx.array(vlab1[idx]), mx.array(vlab3[idx]))
        opt.update(net, g)
        mx.eval(net.parameters(), opt.state, loss)
        losses.append(float(loss))
        if (s + 1) % 1000 == 0:
            log(f"      step {s + 1} loss {np.mean(losses[-500:]):.4f} ({time.time() - t0:.0f}s)")
    return {"train_sec": round(time.time() - t0, 1), "final_loss": float(np.mean(losses[-200:]))}


def readout_ch(o, comp, w, c_pv, c_dr, c_db, sr, sb):
    """块内按原检测器概率加权；可见概率的加权均值 ≤ 0.5 时没有读数。"""
    ij = tuple(np.array(comp).T)
    pv = 1 / (1 + np.exp(-o[..., c_pv][ij]))
    if float((w * pv).sum() / w.sum()) <= E.PV_THR:
        return None
    return float((w * o[..., c_dr][ij]).sum() / w.sum()) * sr, float((w * o[..., c_db][ij]).sum() / w.sum()) * sb


def velocity_k(p, h, h_prev, dr, db, ego_disp, k):
    return E.velocity_from(p, h, h_prev, dr, db, ego_disp) / k


def to_world(p, h):
    c, s = math.cos(h), math.sin(h)
    return np.array([p[0] * c - p[1] * s, p[0] * s + p[1] * c])


def collect(o4, o10, o7, o4p1, o4p3, calib, agent, pos, vis, near):
    """匹配上的检测（真值距离 ≤ near）：每个臂的速度估计（没有读数为 None）与真值。"""
    rows, n_match = [], 0
    for k in range(len(o4)):
        a3, a1, a0 = agent[k, 0], agent[k, -2], agent[k, -1]          # t−3、t−1、t
        ego, dist = D.ego_of(a0, pos[k, -1])
        ego1, _ = D.ego_of(a1, pos[k, -2]); ego3, _ = D.ego_of(a3, pos[k, 0])
        ok = [j for j in range(6) if vis[k, j] >= t11c1.MIN_VIS]
        if not ok:
            continue
        prev1 = [d[0] for d in t11c1c.calibrated(o4p1[k], *calib)]
        prev3 = [d[0] for d in t11c1c.calibrated(o4p3[k], *calib)]
        d1 = np.array(a0[:2]) - np.array(a1[:2]); d3 = np.array(a0[:2]) - np.array(a3[:2])
        for p, comp, w in E.decode_with_comps(o4[k], *calib):
            j = min(ok, key=lambda j: math.hypot(p[0] - ego[j, 0], p[1] - ego[j, 1]))
            if math.hypot(p[0] - ego[j, 0], p[1] - ego[j, 1]) > t11c1.MATCH or dist[j] > near:
                continue
            n_match += 1
            est = {"zero": np.zeros(2)}
            ro = readout_ch(o10[k], comp, w, 7, 8, 9, DR3, DB3)
            est["v3"] = None if ro is None else velocity_k(p, a0[2], a3[2], ro[0], ro[1], d3, 3)
            ro = readout_ch(o10[k], comp, w, 4, 5, 6, E.DR_SCALE, E.DB_SCALE)
            est["v1"] = None if ro is None else velocity_k(p, a0[2], a1[2], ro[0], ro[1], d1, 1)
            ro = E.readout(o7[k], comp, w)
            est["b1"] = None if ro is None else E.velocity_from(p, a0[2], a1[2], ro[0], ro[1], d1)
            r0, b0 = E.polar_of(a0, pos[k, -1, j])
            r1_, b1_ = E.polar_of(a1, pos[k, -2, j]); r3_, b3_ = E.polar_of(a3, pos[k, 0, j])
            est["true1"] = velocity_k(p, a0[2], a1[2], r0 - r1_, E.wrap(b0 - b1_), d1, 1)
            est["true3"] = velocity_k(p, a0[2], a3[2], r0 - r3_, E.wrap(b0 - b3_), d3, 3)
            for name, dets, eg, ap_, dd, kk in (("posdiff1", prev1, ego1, a1, d1, 1), ("posdiff3", prev3, ego3, a3, d3, 3)):
                est[name] = None
                if dets:
                    q = min(dets, key=lambda d: math.hypot(d[0] - eg[j, 0], d[1] - eg[j, 1]))
                    if math.hypot(q[0] - eg[j, 0], q[1] - eg[j, 1]) <= t11c1.MATCH:
                        est[name] = (to_world(p, a0[2]) - to_world(q, ap_[2]) + dd) / (kk * E.DT)
            u = pos[k, -1, j] - np.array(a0[:2]); u = u / max(np.linalg.norm(u), 1e-9)
            rows.append({"dist": float(dist[j]), "vt": (pos[k, -1, j] - pos[k, -2, j]) / E.DT,
                         "vt3": (pos[k, -1, j] - pos[k, 0, j]) / (3 * E.DT), "u": u, "est": est})
    return rows, n_match


def slope(a, b):
    A = np.stack([np.array(a), np.ones(len(a))], 1)
    return float(np.linalg.lstsq(A, np.array(b), rcond=None)[0][0])


def summarize(rows, n_match, arm, near=E.NEAR):
    sel = [x for x in rows if x["est"][arm] is not None and x["dist"] <= near]
    n_all = sum(1 for x in rows if x["dist"] <= near)
    if len(sel) < 10:
        return {"n": len(sel), "coverage": len(sel) / max(n_all, 1)}
    med = lambda v: float(np.median(v))  # noqa: E731

    def comps(x, key):
        u = x["u"]; n = np.array([-u[1], u[0]])
        return x[key] @ u, x[key] @ n, x["est"][arm] @ u, x["est"][arm] @ n

    out = {"n": len(sel), "coverage": len(sel) / max(n_all, 1),
           "vel_err_median": med([np.linalg.norm(x["est"][arm] - x["vt"]) for x in sel]),
           "vel_err_vs_mean3": med([np.linalg.norm(x["est"][arm] - x["vt3"]) for x in sel])}
    c = [comps(x, "vt") for x in sel]
    out["radial_median"] = med([abs(e - t) for t, _, e, _ in c])
    out["tangential_median"] = med([abs(e - t) for _, t, _, e in c])
    out["slope_radial"] = slope([t for t, _, _, _ in c], [e for _, _, e, _ in c])
    out["slope_tangential"] = slope([t for _, t, _, _ in c], [e for _, _, _, e in c])
    out["by_range"] = {}
    for lo, hi in RANGE_BINS:
        s2 = [comps(x, "vt") + (np.linalg.norm(x["est"][arm] - x["vt"]),) for x in sel if lo <= x["dist"] < hi]
        ent = {"n": len(s2)}
        if len(s2) >= 10:
            ent |= {"median": med([z[4] for z in s2]),
                    "slope_radial": slope([z[0] for z in s2], [z[2] for z in s2]),
                    "slope_tangential": slope([z[1] for z in s2], [z[3] for z in s2])}
        out["by_range"][f"{lo}-{hi}"] = ent
    return out


def fit_sigma(rows, arm):
    """σ_v(r)：每轴 = 误差中位数 / 1.177，按真值距离 1 米分箱到 5 米（≥ 20 对），下限 0.05。"""
    have = [(x["dist"], float(np.linalg.norm(x["est"][arm] - x["vt"]))) for x in rows if x["est"][arm] is not None]
    rs, es = np.array([h[0] for h in have]), np.array([h[1] for h in have])
    centers, sig = [], []
    for lo in range(SIG_BINS):
        m = (rs >= lo) & (rs < lo + 1)
        if m.sum() >= E.V_MIN_PAIRS:
            centers.append(lo + 0.5); sig.append(max(E.V_FLOOR, float(np.median(es[m])) / 1.177))
    return {"centers": centers, "sigma": sig, "n_pairs": len(have)}


def judge(rows_by_seed, arm):
    m = lambda kind, key: float(np.mean([r["eval"][kind][arm].get(key, math.inf) for r in rows_by_seed]))  # noqa: E731
    v = {"default_vel_err": m("DEFAULT", "vel_err_median"), "shift_vel_err": m("SHIFT_ALL", "vel_err_median"),
         "default_coverage": m("DEFAULT", "coverage"), "shift_coverage": m("SHIFT_ALL", "coverage")}
    bad = []
    for r in rows_by_seed:
        for kind in ("DEFAULT", "SHIFT_ALL"):
            by = r["eval"][kind][arm].get("by_range") or {f"{lo}-{hi}": {} for lo, hi in RANGE_BINS}
            for b, ent in by.items():
                for c in ("slope_radial", "slope_tangential"):
                    s = ent.get(c)
                    if s is None or not (SLOPE_OK[0] <= s <= SLOPE_OK[1]):
                        bad.append(f"s{r['seed']} {kind} {b} {c} {s if s is None else round(s, 3)}")
    v["slope_violations"] = bad
    v["err_ok"] = bool(v["default_vel_err"] <= 0.30 and v["shift_vel_err"] <= 0.35)
    v["coverage_ok"] = bool(min(v["default_coverage"], v["shift_coverage"]) >= 0.6)
    v["slope_ok"] = not bad
    v["pass"] = v["err_ok"] and v["coverage_ok"] and v["slope_ok"]
    return v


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
    tr_frames, tr_lab, tr_v1, tr_v3, tr_ag, _, _ = build4("dirchk-t5-train", args.n_train, t5.TRAIN_STRIDE, NF - 1, kinds, args.workers)
    views = [tr_frames[k] for k in kinds]
    m = tr_lab[..., 0] > 0
    moved = np.linalg.norm(tr_ag[:, -1, :2] - tr_ag[:, 0, :2], axis=-1)
    log(f"[data] 训练 {len(tr_lab)} × {len(kinds)} 套外观（回路式 4 帧，3 步后退中位 {np.median(moved):.3f}）；正样本 patch 里 "
        f"t−1 帧可见 {tr_v1[..., 0][m].mean():.3f}、t−3 帧可见 {tr_v3[..., 0][m].mean():.3f}；Δr₃ 绝对值中位 "
        f"{np.nanmedian(np.abs(tr_v3[..., 1][m])):.3f}，Δb₃ {np.nanmedian(np.abs(tr_v3[..., 2][m])):.4f}；{time.time() - t0:.0f}s")
    sets = {}
    for ns, ks in ((t11c1c.CAL_NS, t11c1c.CAL_KINDS), (t11c1c.TEST_NS, ("DEFAULT", "SHIFT_ALL"))):
        sets[ns] = build4(ns, args.n_eval, t5.EVAL_STRIDE, NF - 1, list(ks), args.workers)
        log(f"[data] {ns}：{len(sets[ns][1])} 个样本；{time.time() - t0:.0f}s")
    cal_runs = json.loads((HERE / "t11c1c" / "results.json").read_text())["runs"]
    b_runs = json.loads((HERE / "t11e1b" / "results.json").read_text())["runs"]
    rows = []
    f3 = lambda x: "—" if x is None else f"{x:.3f}"  # noqa: E731
    for seed in (int(s) for s in args.seeds.split(",")):
        ck = HERE / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        ck_1b = HERE / "t11e1b" / "ckpt" / f"detv-s{seed}.safetensors"
        b_row = next(r for r in b_runs if r["seed"] == seed)
        if hashlib.sha256(ck_1b.read_bytes()).hexdigest() != b_row["vnet_sha256"]:
            raise RuntimeError(f"T11e-1b detv-s{seed} 与登记的哈希不一致")
        base = t11c1b.make_net(seed); base.load_weights(str(ck))
        v1b = E.make_vnet(seed, ck); v1b.load_weights(str(ck_1b))
        cal = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        calib = (np.array(cal["centers"]), np.array(cal["offsets"]))
        net = make_vnet4(seed, ck, ck_1b)
        fr0 = sets[t11c1c.TEST_NS][0]["DEFAULT"][:32]
        diff = float(np.abs(infer4(net, fr0)[..., :7] - t11c1c.infer(v1b, fr0[:, -2:])).max())
        if diff > 1e-3:
            raise RuntimeError(f"s{seed} 4 帧网络开训前与 T11e-1b 不一致（{diff:.2e}）")
        log(f"[s{seed}] 开训前与 T11e-1b 一致（最大差 {diff:.1e}）")
        tr = train4(net, t5c.MultiView(views, np.random.default_rng([seed, 78])), tr_lab, tr_v1, tr_v3,
                    args.steps, args.batch, args.lr, seed, log)
        vck = out / "ckpt" / f"detv4-s{seed}.safetensors"
        net.save_weights(str(vck))
        row = {"seed": seed, "train": tr, "head": HEAD, "frames": NF, "warmup": WARMUP,
               "scales": {"dr": E.DR_SCALE, "db": E.DB_SCALE, "dr3": DR3, "db3": DB3},
               "detector_sha256": hashlib.sha256(ck.read_bytes()).hexdigest(), "vnet1b_sha256": b_row["vnet_sha256"],
               "vnet_sha256": hashlib.sha256(vck.read_bytes()).hexdigest(), "eval": {}, "sigma_v": {}}

        def run_set(fr):
            o4 = t11c1c.infer(base, fr[:, -2:])
            o10 = infer4(net, fr)
            o7 = t11c1c.infer(v1b, fr[:, -2:])
            o4p1 = t11c1c.infer(base, np.stack([fr[:, -2], fr[:, -2]], 1))
            o4p3 = t11c1c.infer(base, np.stack([fr[:, 0], fr[:, 0]], 1))
            return o4, o10, o7, o4p1, o4p3

        fr, _, _, _, ag, ps, vs = sets[t11c1c.CAL_NS]
        cal_rows = []
        for kind in t11c1c.CAL_KINDS:
            cal_rows += collect(*run_set(fr[kind]), calib, ag, ps, vs, FAR)[0]
        for arm in ("v3", "v1", "b1"):
            row["sigma_v"][arm] = fit_sigma(cal_rows, arm)
        log(f"[s{seed}] σ_v(r)：" + "；".join(
            f"{arm} " + "，".join(f"{a:.1f} 米 {b:.3f}" for a, b in zip(row['sigma_v'][arm]["centers"], row['sigma_v'][arm]["sigma"]))
            for arm in ("v3", "v1", "b1")))
        fr, _, _, _, ag, ps, vs = sets[t11c1c.TEST_NS]
        for kind in ("DEFAULT", "SHIFT_ALL"):
            rws, n_match = collect(*run_set(fr[kind]), calib, ag, ps, vs, E.NEAR)
            row["eval"][kind] = {arm: summarize(rws, n_match, arm) for arm in ARMS}
            row["eval"][kind]["n_match"] = n_match
            for arm in ARMS:
                r_ = row["eval"][kind][arm]
                if "vel_err_median" not in r_:
                    log(f"[s{seed} {kind} {arm}] 读数不够（{r_['n']}）")
                    continue
                log(f"[s{seed} {kind} {arm}] 有读数 {r_['coverage']:.3f}；误差中位 {f3(r_['vel_err_median'])}（对 3 步平均 "
                    f"{f3(r_['vel_err_vs_mean3'])}；径向 {f3(r_['radial_median'])}、切向 {f3(r_['tangential_median'])}）；斜率 径向 "
                    f"{f3(r_['slope_radial'])}、切向 {f3(r_['slope_tangential'])}；"
                    + "，".join(f"{b} 米 {f3(e.get('median'))}（斜率 {f3(e.get('slope_radial'))}/{f3(e.get('slope_tangential'))}）"
                               for b, e in r_["by_range"].items()))
        rows.append(row)
        (out / "results.json").write_text(json.dumps({"runs": rows, "args": vars(args) | {"out": str(args.out)}},
                                                     ensure_ascii=False, indent=1))
    verdict = {arm: judge(rows, arm) for arm in ("v3", "v1")}
    adopted = "v3" if verdict["v3"]["pass"] else ("v1" if verdict["v1"]["pass"] else None)
    verdict["adopted"] = adopted
    verdict["pass"] = adopted is not None
    for arm in ("v3", "v1"):
        v = verdict[arm]
        log(f"[判定 {arm}] DEFAULT 误差 {v['default_vel_err']:.3f}，SHIFT_ALL {v['shift_vel_err']:.3f}（{'够' if v['err_ok'] else '不够'}）；"
            f"有读数 {v['default_coverage']:.3f}/{v['shift_coverage']:.3f}（{'够' if v['coverage_ok'] else '不够'}）；斜率越界 "
            f"{len(v['slope_violations'])} 处" + ("" if v["slope_ok"] else "：" + "；".join(v["slope_violations"][:12])))
    log(f"[判定] {'成立，采用 ' + adopted if adopted else '不成立'}")
    (out / "results.json").write_text(json.dumps({"runs": rows, "verdict": verdict, "args": vars(args) | {"out": str(args.out)}},
                                                 ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
