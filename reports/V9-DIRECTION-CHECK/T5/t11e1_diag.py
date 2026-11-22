"""T11e-1 事后诊断（方向验证板，探索，不算证据）：速度读出为什么只有 0.82。只推理，用 T11e-1 的权重和留出集。

同一批样本（留出集 DEFAULT，3 米内与真盘匹配、有读数的检测）上比：
  readout   ：T11e-1 的读出；
  zero      ：速度当 0；
  posdiff   ：原检测器在前帧上单独解码（前帧复制成两帧输入，同回路第一帧），两帧位置相减；
  true_delta：Δr、Δb 用真值，p 仍是解码出的位置（看位置误差本身带来多少）；
  static    ：Δr、Δb 按「盘不动、只有自己在动」算（看读出是不是只学到了自身运动）。
另报网络 Δr、Δb 本身的误差，以及读出误差按两帧朝向变化分档。

用法（仓库根目录）：
    .venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11e1_diag.py --out reports/V9-DIRECTION-CHECK/T5/t11e1-diag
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
import t11e1 as E  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--n-eval", type=int, default=t5.N_EVAL)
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
    fr, _, vl, ag, ps, vs = E.build(t11c1c.TEST_NS, args.n_eval, t5.EVAL_STRIDE, 3, ["DEFAULT"], 8)
    fr = fr["DEFAULT"]
    prev_pair = np.stack([fr[:, 0], fr[:, 0]], 1)
    cal_runs = json.loads((HERE / "t11c1c" / "results.json").read_text())["runs"]
    rows = []
    for seed in (int(s) for s in args.seeds.split(",")):
        ck = HERE / "t11c1b" / "ckpt" / f"detb-s{seed}.safetensors"
        base = t11c1b.make_net(seed); base.load_weights(str(ck))
        net = E.make_vnet(seed, ck); net.load_weights(str(HERE / "t11e1" / "ckpt" / f"detv-s{seed}.safetensors"))
        cal = next(r["calibration"] for r in cal_runs if r["seed"] == seed)
        calib = (np.array(cal["centers"]), np.array(cal["offsets"]))
        o4, o7, o4p = t11c1c.infer(base, fr), t11c1c.infer(net, fr), t11c1c.infer(base, prev_pair)
        err = {k: [] for k in ("readout", "zero", "posdiff", "true_delta", "static")}
        d_err = {"dr_net": [], "db_net": [], "dr_static": [], "db_static": [], "dr_abs": [], "db_abs": []}
        by_dh = {"|dh|<0.05": [], "0.05-0.15": [], ">=0.15": []}
        for k in range(len(o4)):
            a0, a1 = ag[k, 0], ag[k, 1]
            ego, dist = D.ego_of(a1, ps[k, 1])
            ego0, _ = D.ego_of(a0, ps[k, 0])
            ok = [j for j in range(6) if vs[k, j] >= t11c1.MIN_VIS]
            if not ok:
                continue
            prev_dets = [d[0] for d in t11c1c.calibrated(o4p[k], *calib)]
            disp = np.array(a1[:2]) - np.array(a0[:2])
            dh = abs(E.wrap(a1[2] - a0[2]))
            for p, comp, w in E.decode_with_comps(o4[k], *calib):
                j = min(ok, key=lambda j: math.hypot(p[0] - ego[j, 0], p[1] - ego[j, 1]))
                if math.hypot(p[0] - ego[j, 0], p[1] - ego[j, 1]) > t11c1.MATCH or dist[j] > E.NEAR:
                    continue
                ro = E.readout(o7[k], comp, w)
                if ro is None:
                    continue
                vt = (ps[k, 1, j] - ps[k, 0, j]) / E.DT
                r0, b0 = E.polar_of(a0, ps[k, 0, j]); r1, b1 = E.polar_of(a1, ps[k, 1, j])
                tdr, tdb = r1 - r0, E.wrap(b1 - b0)
                rs, bs = E.polar_of(a0, ps[k, 1, j])          # 盘不动（停在当前位置）时前帧看到的距离与方位
                sdr, sdb = r1 - rs, E.wrap(b1 - bs)
                v = E.velocity_from(p, a1[2], a0[2], ro[0], ro[1], disp)
                err["readout"].append(float(np.linalg.norm(v - vt)))
                err["zero"].append(float(np.linalg.norm(vt)))
                err["true_delta"].append(float(np.linalg.norm(E.velocity_from(p, a1[2], a0[2], tdr, tdb, disp) - vt)))
                err["static"].append(float(np.linalg.norm(E.velocity_from(p, a1[2], a0[2], sdr, sdb, disp) - vt)))
                if prev_dets:
                    q = min(prev_dets, key=lambda d: math.hypot(d[0] - ego0[j, 0], d[1] - ego0[j, 1]))
                    if math.hypot(q[0] - ego0[j, 0], q[1] - ego0[j, 1]) <= t11c1.MATCH:
                        c1, s1, c0, s0 = math.cos(a1[2]), math.sin(a1[2]), math.cos(a0[2]), math.sin(a0[2])
                        w1 = np.array([p[0] * c1 - p[1] * s1, p[0] * s1 + p[1] * c1])
                        w0 = np.array([q[0] * c0 - q[1] * s0, q[0] * s0 + q[1] * c0])
                        err["posdiff"].append(float(np.linalg.norm((w1 - w0 + disp) / E.DT - vt)))
                d_err["dr_net"].append(abs(ro[0] - tdr)); d_err["db_net"].append(abs(ro[1] - tdb))
                d_err["dr_static"].append(abs(sdr - tdr)); d_err["db_static"].append(abs(sdb - tdb))
                d_err["dr_abs"].append(abs(tdr)); d_err["db_abs"].append(abs(tdb))
                key = "|dh|<0.05" if dh < 0.05 else ("0.05-0.15" if dh < 0.15 else ">=0.15")
                by_dh[key].append(err["readout"][-1])
        med = lambda x: float(np.median(x)) if x else None  # noqa: E731
        row = {"seed": seed, "vel_err_median": {k: med(v) for k, v in err.items()}, "n": {k: len(v) for k, v in err.items()},
               "delta_err_median": {k: med(v) for k, v in d_err.items()},
               "readout_by_dh": {k: {"median": med(v), "n": len(v)} for k, v in by_dh.items()}}
        rows.append(row)
        f3 = lambda x: "—" if x is None else f"{x:.3f}"  # noqa: E731
        log(f"[s{seed}] 速度误差中位：" + "，".join(f"{k} {f3(v)}（{row['n'][k]}）" for k, v in row["vel_err_median"].items()))
        log(f"[s{seed}] Δ 误差中位：" + "，".join(f"{k} {f3(v)}" for k, v in row["delta_err_median"].items())
            + " | 读出按朝向变化：" + "，".join(f"{k} {f3(v['median'])}（{v['n']}）" for k, v in row["readout_by_dh"].items()))
    (out / "diag.json").write_text(json.dumps({"runs": rows, "args": {k: str(v) for k, v in vars(args).items()}},
                                              ensure_ascii=False, indent=1))
    log(f"[done] {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
