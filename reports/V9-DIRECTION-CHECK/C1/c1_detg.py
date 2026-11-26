"""阶段 C1-a 修复第 2 步（方向验证板，探索，不算证据）：在 6 个和 12 个盘混合的画面上续训盘心回归网络（T11g-c1）。

从各种子的 T11g-b 权重（T5/t11g-b/ckpt/detg-s{seed}）接着训 18000 步：学习率 2e-4，前 1000 步线性预热，之后余弦退到 0，
损失同 T11g（用 t11gb.train_gb）。数据：原训练集 dirchk-t5-train（60 个世界，6 个盘）加 dirchk-c1-dettrain（60 个世界，12 个盘），
取样与 4 套外观同 T11g，两套拼在一起均匀抽。连通块检测器仍是 T11c-1b。距离校准同 T11g-b，在 T11c-1c 校准集上重拟合。
自带检查：T11g 的五条在 T11c-1c 留出集（6 个盘）上仍成立（t11g.judge）。输出写到 T5/t11g-c1，供 c1_det.py 确认、t11e2 读取。
做法见 reports/V9-DIRECTION-CHECK/BOARD.md「阶段 C1-a 结果」的修复第 2 步。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/C1/c1_detg.py --out reports/V9-DIRECTION-CHECK/T5/t11g-c1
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
T5 = HERE.parent / "T5"
sys.path.insert(0, str(T5))

import numpy as np  # noqa: E402

import t5  # noqa: E402
import t5c  # noqa: E402
import t11c1b  # noqa: E402
import t11c1c  # noqa: E402
import t11g as TG  # noqa: E402
import t11gb  # noqa: E402

FROM_DIR = "t11g-b"
TRAIN12_NS = "dirchk-c1-dettrain"
ARMS = ("base", "G")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--steps", type=int, default=18000)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    if (args.seeds, args.steps, args.batch, args.lr) != ("0,1,2", 18000, 32, 2e-4):
        raise RuntimeError("按板上写的跑：种子 0,1,2，18000 步，批 32，学习率 2e-4")
    fh = open(t5.LOCK, "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("m0-worker.lock 忙，退出", flush=True)
        return 75
    out = args.out if args.out.is_absolute() else t5.ROOT / args.out
    if (out / "results.json").exists():
        raise RuntimeError(f"{out} 已有结果，不覆盖")
    (out / "ckpt").mkdir(parents=True, exist_ok=True)
    logf = open(out / "log.txt", "w")

    def log(msg):
        print(msg, flush=True)
        logf.write(msg + "\n")
        logf.flush()

    t0 = time.time()
    kinds = [f"augv{j}" for j in range(t11c1b.N_VIEWS)]
    a_fr, a_lab, a_clab, _, _, _ = TG.build_g("dirchk-t5-train", t5.N_TRAIN, t5.TRAIN_STRIDE, 1, kinds, args.workers)
    b_fr, b_lab, b_clab, _, _, b_vs = TG.build_g(TRAIN12_NS, t5.N_TRAIN, t5.TRAIN_STRIDE, 1, kinds, args.workers, n_disks=12)
    if b_vs.shape[1] != 12:
        raise RuntimeError("新训练集不是 12 个盘")
    views = [np.concatenate([a_fr[k], b_fr[k]]) for k in kinds]
    del a_fr, b_fr
    lab, clab = np.concatenate([a_lab, b_lab]), np.concatenate([a_clab, b_clab])
    m = lab[..., 0] > 0
    log(f"[data] 训练 {len(a_lab)}（6 个盘）+ {len(b_lab)}（12 个盘）× {len(kinds)} 套外观；正样本 patch 里有盘心标签 "
        f"{np.isfinite(clab[..., 0][m]).mean():.3f}；{time.time() - t0:.0f}s")
    sets = {}
    for ns, ks in ((t11c1c.CAL_NS, t11c1c.CAL_KINDS), (t11c1c.TEST_NS, ("DEFAULT", "SHIFT_ALL"))):
        fr, _, _, ag, ps, vs = TG.build_g(ns, t5.N_EVAL, t5.EVAL_STRIDE, 3, list(ks), args.workers)
        sets[ns] = (fr, ag, ps, vs)
        log(f"[data] {ns}：{len(ag)} 个样本；{time.time() - t0:.0f}s")
    cal_runs = json.loads((T5 / "t11c1c" / "results.json").read_text())["runs"]
    g_runs = json.loads((T5 / FROM_DIR / "results.json").read_text())["runs"]
    runs = []
    for seed in (int(s) for s in args.seeds.split(",")):
        ck = T5 / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        ck0 = T5 / FROM_DIR / "ckpt" / f"detg-s{seed}.safetensors"
        g0 = next(r for r in g_runs if r["seed"] == seed)
        if hashlib.sha256(ck0.read_bytes()).hexdigest() != g0["gnet_sha256"]:
            raise RuntimeError(f"{FROM_DIR} detg-s{seed} 与登记的哈希不一致")
        base = t11c1b.make_net(seed); base.load_weights(str(ck))
        cal_base = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        net = TG.load_gnet(seed, ck, ck0)
        tr = t11gb.train_gb(net, t5c.MultiView(views, np.random.default_rng([seed, 81])), lab, clab,
                            args.steps, args.batch, args.lr, seed, log)
        gck = out / "ckpt" / f"detg-s{seed}.safetensors"
        net.save_weights(str(gck))
        row = {"seed": seed, "train": tr, "from": {"dir": FROM_DIR, "sha256": g0["gnet_sha256"]}, "schedule": "warmup1000+cosine",
               "data": {"dirchk-t5-train": int(len(a_lab)), TRAIN12_NS: int(len(b_lab))},
               "scales": {"logr": TG.LR_SCALE, "b": TG.B_SCALE}, "detector_sha256": hashlib.sha256(ck.read_bytes()).hexdigest(),
               "gnet_sha256": hashlib.sha256(gck.read_bytes()).hexdigest(), "calibration": {}, "eval": {}}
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
                    "G": [TG.apply_calib(TG.raw_G(ob[k], og[k]), row["calibration"]["G"]) for k in range(len(ob))]}
            row["eval"][kind] = {arm: TG.evaluate(dets[arm], ag, ps, vs) for arm in ARMS}
            for arm in ARMS:
                e = row["eval"][kind][arm]
                log(f"[s{seed} {kind} {arm:4s}] 精度 {e['precision']:.3f} 召回(≤5m) {e['recall5']:.3f} 误差中位(≤5m) {e['err5_median']:.3f} | 距离斜率 {e['range_slope']:.3f}")
        runs.append(row)
        (out / "results.json").write_text(json.dumps({"runs": runs, "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    v = TG.judge(runs)
    log(f"[判定] T11g 五条（6 个盘，T11c-1c 留出集）：{'成立' if v['pass'] else '不成立'}（{v['c1']},{v['c2']},{v['c3']},{v['c4']},{v['c5']}；"
        f"5 米内误差 {v['err5']:.3f}，召回 {v['recall']:.3f}，精度 {v['precision']:.3f}）")
    (out / "results.json").write_text(json.dumps({"runs": runs, "verdict": v, "args": vars(args) | {"out": str(args.out)}}, ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
