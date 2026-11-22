"""T11e-1e 诊断（方向验证板，探索，不算证据）：只推理。

1. 4 帧网络用没用前两帧：把 t−3、t−2 两帧换成 t−1 的拷贝（画面里没有更早的运动），看 v₃、v₁ 变不变；
2. 去掉打折后的信息量：读出 = α·真值 + β + 残差，等效观测噪声 = 残差标准差 / α（Gaussian 后验均值反解出的似然噪声），
   径向、切向分开，按距离 0–1.5、1.5–3 米分档；与两帧、3 步位置相减比。
在 T11c-1c 留出集（回路式 4 帧，与 t11e1e 相同的帧）上做，权重用 T5/t11e1e/ckpt。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11e1e_diag.py --out reports/V9-DIRECTION-CHECK/T5/t11e1e-diag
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
import t11c1b  # noqa: E402
import t11c1c  # noqa: E402
import t11e1 as E  # noqa: E402
import t11e1e as F  # noqa: E402

DIAG_ARMS = ("v3", "v1", "b1", "posdiff1", "posdiff3")


def lik_noise(rows, arm):
    """每档：径向、切向的 α、残差标准差、等效观测噪声 = 残差标准差 / α。"""
    out = {}
    for lo, hi in F.RANGE_BINS:
        sel = [x for x in rows if x["est"][arm] is not None and lo <= x["dist"] < hi]
        ent = {"n": len(sel)}
        if len(sel) >= 20:
            for name, fn in (("radial", lambda x: x["u"]), ("tangential", lambda x: np.array([-x["u"][1], x["u"][0]]))):
                t = np.array([x["vt"] @ fn(x) for x in sel]); e = np.array([x["est"][arm] @ fn(x) for x in sel])
                A = np.stack([t, np.ones(len(t))], 1)
                (a, b), *_ = np.linalg.lstsq(A, e, rcond=None)
                res = float(np.std(e - a * t - b))
                ent[name] = {"alpha": float(a), "resid_sd": res, "lik_sd": res / a if a > 0.05 else None,
                             "truth_sd": float(np.std(t))}
        out[f"{lo}-{hi}"] = ent
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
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
    out.mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.txt", "w")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    t0 = time.time()
    fr_all, _, _, _, ag, ps, vs = F.build4(t11c1c.TEST_NS, args.n_eval, t5.EVAL_STRIDE, F.NF - 1, ["DEFAULT", "SHIFT_ALL"], args.workers)
    log(f"[data] {t11c1c.TEST_NS}：{len(ag)} 个样本；{time.time() - t0:.0f}s")
    cal_runs = json.loads((HERE / "t11c1c" / "results.json").read_text())["runs"]
    e_runs = json.loads((HERE / "t11e1e" / "results.json").read_text())["runs"]
    f3 = lambda x: "—" if x is None else f"{x:.3f}"  # noqa: E731
    rows_out = []
    for seed in (int(s) for s in args.seeds.split(",")):
        ck = HERE / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        ck_1b = HERE / "t11e1b" / "ckpt" / f"detv-s{seed}.safetensors"
        ck4 = HERE / "t11e1e" / "ckpt" / f"detv4-s{seed}.safetensors"
        erow = next(r for r in e_runs if r["seed"] == seed)
        if hashlib.sha256(ck4.read_bytes()).hexdigest() != erow["vnet_sha256"]:
            raise RuntimeError(f"detv4-s{seed} 与 t11e1e 登记的哈希不一致")
        base = t11c1b.make_net(seed); base.load_weights(str(ck))
        v1b = E.make_vnet(seed, ck); v1b.load_weights(str(ck_1b))
        net = F.load_vnet4(seed, ck, ck4)
        cal = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        calib = (np.array(cal["centers"]), np.array(cal["offsets"]))
        row = {"seed": seed, "vnet_sha256": erow["vnet_sha256"]}
        for kind in ("DEFAULT", "SHIFT_ALL"):
            fr = fr_all[kind]
            o4 = t11c1c.infer(base, fr[:, -2:])
            o7 = t11c1c.infer(v1b, fr[:, -2:])
            o4p1 = t11c1c.infer(base, np.stack([fr[:, -2], fr[:, -2]], 1))
            o4p3 = t11c1c.infer(base, np.stack([fr[:, 0], fr[:, 0]], 1))
            abl = fr.copy(); abl[:, 0] = fr[:, -2]; abl[:, 1] = fr[:, -2]
            res = {}
            for tag, f4 in (("normal", fr), ("old_frames_static", abl)):
                rws, n_match = F.collect(o4, F.infer4(net, f4), o7, o4p1, o4p3, calib, ag, ps, vs, E.NEAR)
                res[tag] = {"summary": {arm: F.summarize(rws, n_match, arm) for arm in ("v3", "v1")}}
                if tag == "normal":
                    res[tag]["lik"] = {arm: lik_noise(rws, arm) for arm in DIAG_ARMS}
                    res[tag]["summary"] |= {arm: F.summarize(rws, n_match, arm) for arm in ("b1", "posdiff1", "posdiff3")}
            row[kind] = res
            for tag in ("normal", "old_frames_static"):
                for arm in ("v3", "v1"):
                    s_ = res[tag]["summary"][arm]
                    log(f"[s{seed} {kind} {tag} {arm}] 误差 {f3(s_.get('vel_err_median'))}（径向 {f3(s_.get('radial_median'))}、切向 "
                        f"{f3(s_.get('tangential_median'))}）；斜率 {f3(s_.get('slope_radial'))}/{f3(s_.get('slope_tangential'))}")
            for arm in DIAG_ARMS:
                lk = res["normal"]["lik"][arm]
                log(f"[s{seed} {kind} 等效观测噪声 {arm}] " + "；".join(
                    f"{b} 米 径向 α {f3(e['radial']['alpha'])} σ {f3(e['radial']['lik_sd'])}，切向 α {f3(e['tangential']['alpha'])} "
                    f"σ {f3(e['tangential']['lik_sd'])}" for b, e in lk.items() if "radial" in e))
        rows_out.append(row)
        (out / "results.json").write_text(json.dumps({"runs": rows_out, "args": vars(args) | {"out": str(args.out)}},
                                                     ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
