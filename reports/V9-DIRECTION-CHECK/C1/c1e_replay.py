"""阶段 C1-d 第 2a 步（方向验证板，诊断，不进回路）：在 M 录下的检测流上离线回放跟踪器的修法候选。

由 T10/t11e2.py --stream 在同一进程里调用，用同一个动力学模型和同一张 σ(r) 表。做法、度量与选法见
reports/V9-DIRECTION-CHECK/BOARD.md「阶段 C1-d 第 2 步细化」。
- 回放不闭合回路：朝向、走法、估计位姿、位姿方差、自建柱子都照录下的；
- 每种跟踪器的随机数都用 [种子, 回合, 31]；
- 主度量「预测偏离率」用 t11e2.forecast_err，与回路里记的相同。
跟踪器：
- base：原样（t11c2b.ManagedTracker）；
- tf_ideal：每步更新前把跟踪平移真的位姿误差变化（同 _tf，用真值，只作校验）；
- 其余是 t11e2.fx_opts 的选项串（如 q10、k、q20k），即 M_fx{选项串} 的跟踪器；
- 第二轮另加两个诊断回放（原样跟踪器，用真值换检测，只作诊断）：
  - zsyn：与真盘一对一配上（1.0 米内）的检测换成「这一步估计坐标系里的真位置 + 独立的 N(0, σ(r)²)」，没配上的照旧；
    噪声随机数用 [种子, 回合, 37]，跟踪器的仍用 [种子, 回合, 31]；
  - zng：只留配上的检测（删掉幽灵与重复检测），配上的照录下的。
列（只在 base 上另算，用真值，只作校验）：
- joint：全部已确认跟踪的均值一起往前推（同规划）；
- matched：只推一对一配上的跟踪；
- tv：同 matched，速度换成真速度（对应 _tv）；
- ty：同 matched，出生不到 11 步的换成真位置与真速度（对应 _ty）。
第三轮诊断另加三种分组（每一列都算，只读真值，不改跟踪器，不耗随机数；见 BOARD「阶段 C1-d 第 2a 步第三轮诊断」）：
- by_since_contact：配上的真盘离上次接触（盘、墙或柱子，发生在 s → s+1）过了几步：1-5、6-15、16-30、31+、never；
- by_since_update：跟踪离上次被检测更新过了几步：0、1-2、3-10、11+；
- by_regime：coast（离上次更新 ≥ 3 步）；否则 recent（离上次接触 ≤ 15 步）；否则 steady。
第四轮另加两列上限（只在 base 上，用真值，只作诊断；见 BOARD「阶段 C1-d 第 2a 步第四轮」）：
- ls：同 matched，速度换成「真接触分段的最小二乘」：这个真盘上次接触之后（接触在 s → s+1，取 s+1 起）、到这一步为止，
  与它一对一配上（1.0 米内）的检测按匀速直线拟合；少于 3 个点时用跟踪器的速度；
- lsp：同 ls，起点位置也换成拟合在这一步的位置；
- 两列的速度误差记的是拟合速度（其余列记跟踪器的）；只读真值与录下的检测，不耗随机数。
第五轮的候选 w…（BOARD「阶段 C1-d 第 2a 步第五轮」）：joint 列的速度误差记预报用的速度（TrackerFix.forecast_v，即自己分段的拟合，
点不够时是滤波的）；另记 w_cover[名字] = [预报里用了拟合速度的跟踪·步, 已确认跟踪·步]。
"""
from __future__ import annotations

import math

import numpy as np

CANDIDATES = ("q10", "q20", "n", "r", "m", "k", "d45")
DEFAULT = ("base", "tf_ideal") + CANDIDATES
DIAG = ("zsyn", "zng")
AGES = ((0, 10, "0-10"), (11, 20, "11-20"), (21, None, "21+"))
SINCE_C = ((1, 5, "1-5"), (6, 15, "6-15"), (16, 30, "16-30"), (31, None, "31+"))
SINCE_U = ((0, 0, "0"), (1, 2, "1-2"), (3, 10, "3-10"), (11, None, "11+"))
COAST_U, RECENT_C = 3, 15
LS_MIN = 3
GROUPS = (("by_age", 0), ("by_contact", 1), ("by_since_contact", 6), ("by_since_update", 7), ("by_regime", 8))


def age_label(a):
    for lo, hi, name in AGES:
        if hi is None or a <= hi:
            return name
    raise ValueError(a)


def bucket(x, table):
    if x is None:
        return "never"
    for lo, hi, name in table:
        if x >= lo and (hi is None or x <= hi):
            return name
    raise ValueError(x)


def regime(since_u, since_c):
    if since_u >= COAST_U:
        return "coast"
    return "recent" if since_c is not None and since_c <= RECENT_C else "steady"


def last_contacts(ep):
    """lc[t][j]：真盘 j 在 t 之前最近一次接触的步 s（接触发生在 s → s+1，s < t）；没有为 -1。只读真值。"""
    n = len(ep.steps[0].positions)
    cur, out = np.full(n, -1), []
    for s in range(len(ep.steps)):
        out.append(cur.copy())
        for kind, i, k in ep.steps[s].contacts:
            cur[i] = s
            if kind == "disk":
                cur[k] = s
    return out


def ls_fit(hist, s0, t, dt, nmin=LS_MIN):
    """hist：[(步, 位置 [2])]（每步至多一个）；取 s0 ≤ 步 ≤ t 的点按 p = p_t + v (步 − t) dt 拟合。点不够返回 None，否则 (p_t, v)。"""
    pts = [(tau, p) for tau, p in hist if s0 <= tau <= t]
    if len(pts) < nmin:
        return None
    tau = (np.array([q[0] for q in pts], float) - t) * dt
    if len(set(tau.tolist())) != len(tau):
        raise ValueError("同一步有两个点")
    A = np.stack([np.ones_like(tau), tau], 1)
    coef = np.linalg.lstsq(A, np.stack([np.asarray(q[1], float) for q in pts]), rcond=None)[0]
    return coef[0], coef[1]


def summarize(rows, ep_counts, thr):
    """rows：[(年龄, 碰撞类别, 最大误差, 第 6 步, 第 12 步, 速度误差, 离上次接触, 离上次更新, 状态)]；ep_counts：每个回合 [次数, 偏离次数]。"""
    a = np.array([r[2:6] for r in rows], float).reshape(-1, 4)
    med = lambda x: float(np.median(x)) if len(x) else None  # noqa: E731
    out = {"n": len(rows), "miss": int((a[:, 0] > thr).sum()), "miss_rate": float((a[:, 0] > thr).mean()) if len(a) else None,
           "emax_median": med(a[:, 0]), "e6_median": med(a[:, 1]), "e12_median": med(a[:, 2]), "verr_median": med(a[:, 3]),
           "emax_p90": float(np.percentile(a[:, 0], 90)) if len(a) else None, "ep": ep_counts}
    for key, pos in GROUPS:
        out[key] = {}
        groups = {}
        for r, x in zip(rows, a):
            groups.setdefault(r[pos], []).append(x)
        for g, xs in sorted(groups.items()):
            xs = np.array(xs)
            out[key][g] = {"n": len(xs), "miss_rate": float((xs[:, 0] > thr).mean()), "verr_median": med(xs[:, 3])}
    return out


def replay(E, streams, sel, model, sig_table, seed, log, variants=None):
    """E：t11e2 模块（由它的 main 传入，避免再导入一份）。streams[q] 是 sel[q] 回合的逐步记录。"""
    variants = list(variants or DEFAULT)
    if "base" not in variants:
        raise ValueError("回放要带 base 作比较")
    sc, ss = (np.asarray(x, float) for x in sig_table)
    H = E.t10.H
    res = {}
    cover = [0, 0]                                   # ls 列：配上的跟踪里拟合点够的次数、总次数（只在 base 上记）
    w_cover = {}                                     # 第五轮 w：预报里用了拟合速度的跟踪·步、已确认跟踪·步
    for name in variants:
        if tuple(DIAG) != tuple(E.REPLAY_DIAG):
            raise RuntimeError("诊断回放名单与 t11e2 不同")
        opts = None if name in ("base", "tf_ideal") + DIAG else E.fx_opts(E.B2_MAIN + "_fx" + name)
        if opts and opts["look"]:
            raise ValueError(f"修法 l 改相机朝向，回放不闭合回路，不能回放：{name}")
        cols = ("joint", "matched", "tv", "ty", "ls", "lsp") if name == "base" else ("joint",)
        lsv = bool(opts and opts["ls_thr"] is not None)
        if lsv:
            w_cover[name] = [0, 0]
        rows = {c: [] for c in cols}
        epc = {c: [] for c in cols}
        for (i, (ep, _s, _g)), st in zip(sel, streams):
            rng = np.random.default_rng([seed, i, 31])
            nrng = np.random.default_rng([seed, i, 37])
            pv = [0.0]
            nopose = bool(opts and opts["nopose"])
            sigma_fn = lambda r, pv=pv, nopose=nopose: float(math.sqrt(np.interp(r, sc, ss) ** 2 + (0.0 if nopose else pv[0])))  # noqa: E731
            region = E.t11c2b.REGION["vism"]
            tracker = (E.TrackerFix(model, E.t11a.pad_pillars(()), rng, sigma_fn, region, opts) if opts else
                       E.t11c2b.ManagedTracker(model, E.t11a.pad_pillars(()), rng, sigma_fn, region))
            e_prev = None
            lc = last_contacts(ep)
            hist = {}
            cnt = {c: [0, 0] for c in cols}
            for x in st:
                t, a_est, a_true = x["t"], x["a_est"], x["a_true"]
                tracker.pillars = x["pil"]
                pv[0] = x["P"]
                if name == "tf_ideal":
                    e_now = a_est - a_true
                    if e_prev is not None and tracker.P.shape[1]:
                        tracker.P = tracker.P + (e_now - e_prev)
                    e_prev = e_now
                z = x["z"]
                if name == "base":
                    zz = np.asarray(z, float).reshape(-1, 2)
                    for k, j in E.match_tracks(zz, ep.steps[t].positions - a_true + a_est):
                        hist.setdefault(j, []).append((t, zz[k].copy()))
                if name in DIAG:
                    z = np.asarray(z, float).reshape(-1, 2)
                    tz = ep.steps[t].positions - a_true + a_est
                    mz = E.match_tracks(z, tz)
                    if name == "zng":
                        z = z[sorted(k for k, _ in mz)]
                    else:
                        z = z.copy()
                        for k, j in sorted(mz):
                            sd = float(np.interp(float(np.linalg.norm(z[k] - a_est)), sc, ss))
                            z[k] = tz[j] + nrng.normal(0.0, sd, 2)
                if opts:
                    tracker.step(z, a_est, x["heading"], x["delta"] if opts["known"] else None)
                else:
                    tracker.step(z, a_est, x["heading"])
                conf = tracker.confirmed()
                if not conf:
                    continue
                mu, vmu = tracker.P[:, conf].mean(0), (tracker.forecast_v(conf)[0] if lsv else tracker.V[:, conf].mean(0))
                vtrue = np.asarray(ep.steps[t].velocities, float)

                def add(col, pairs, kmap, vel=None):
                    for k, j, emax, e6, e12 in pairs:
                        kc = conf[kmap[k]]
                        su = tracker.t - 1 - tracker.last[kc]
                        sc_ = int(t - lc[t][j]) if lc[t][j] >= 0 else None
                        rows[col].append((age_label(tracker.t - 1 - tracker.born[kc]), E.contact_class(ep, t, j), emax, e6, e12,
                                          float(np.linalg.norm((vmu[kmap[k]] if vel is None else vel[k]) - vtrue[j])),
                                          bucket(sc_, SINCE_C), bucket(su, SINCE_U), regime(su, sc_)))
                        cnt[col][0] += 1; cnt[col][1] += emax > E.PM_THR

                add("joint", E.forecast_err(mu, tracker.predict(H), ep, t, a_true, a_est), list(range(len(conf))))
                if name != "base":
                    continue
                tm = ep.steps[t].positions - a_true + a_est
                mt = E.match_tracks(mu, tm)
                if not mt:
                    continue
                kk, jj = [k for k, _ in mt], [j for _, j in mt]

                def prop(p0, v0):
                    p_, v_, out = p0[None].copy(), v0[None].copy(), []
                    for _ in range(H):
                        p_, v_ = tracker.model(p_, v_, tracker.pillars)[:2]
                        out.append(p_[0])
                    return np.stack(out)

                young = np.array([tracker.t - 1 - tracker.born[conf[k]] <= E.TY_AGE for k in kk])
                py, vy = mu[kk].copy(), vmu[kk].copy()
                py[young], vy[young] = tm[jj][young], vtrue[jj][young]
                for col, pred in (("matched", prop(mu[kk], vmu[kk])), ("tv", prop(mu[kk], vtrue[jj])), ("ty", prop(py, vy))):
                    add(col, E.forecast_err(mu[kk], pred, ep, t, a_true, a_est), kk)
                fits = [ls_fit(hist.get(j, ()), lc[t][j] + 1, t, E.t10.W.DT) for j in jj]
                vl = np.array([f[1] if f else vmu[k] for f, k in zip(fits, kk)])
                pl = np.array([f[0] if f else mu[k] for f, k in zip(fits, kk)])
                cover[0] += sum(f is not None for f in fits); cover[1] += len(fits)
                for col, pred in (("ls", prop(mu[kk], vl)), ("lsp", prop(pl, vl))):
                    add(col, E.forecast_err(mu[kk], pred, ep, t, a_true, a_est), kk, vl)
            for c in cols:
                epc[c].append(cnt[c])
            if lsv:
                w_cover[name][0] += tracker.ls_used[0]; w_cover[name][1] += tracker.ls_used[1]
        res[name] = {c: summarize(rows[c], epc[c], E.PM_THR) for c in cols}
        log(f"[s{seed} 回放 {name}] " + "；".join(
            f"{c} 偏离率 {v['miss_rate']:.4f}（{v['n']} 次）速度误差中位 {v['verr_median']:.3f}" for c, v in res[name].items() if v["n"]))
    return {"variants": variants, "thr": E.PM_THR, "r": E.PM_R, "results": res, "episodes": [int(i) for i, _ in sel], "ls_cover": cover,
            **({"w_cover": w_cover} if w_cover else {})}
