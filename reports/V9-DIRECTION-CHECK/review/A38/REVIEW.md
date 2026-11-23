# A38 复核：T11e–T11g-3（速度读出、定位上限臂、盘心回归、投票聚类）

结论：**建议通过**。

复核人：grok-b580（二级，非作者）。对象提交 `02ff5b75`（2026-11-22 18:50:25 +0000）。作者判定与数字以 `BOARD.md` 的 T11e–T11g-3 各节，以及各结果目录的 `results.json`、`log.txt` 为准。本卡没有改 `src/`、`tests/`，也没有改 `reports/V9-DIRECTION-CHECK/` 里已有文件。

环境（`evidence/env.txt`）：Python 3.12.2，numpy 2.5.3，mlx 0.32.2。解释器是项目的 `.venv/bin/python`。

复算不 import `t11e2.py` / `t11g.py` / `t11g3.py`。348 项检查，0 项失败：`recompute_a38.out.txt`、`recompute_metrics.json`。

## 问题（按严重程度）

没有挡住「建议通过」的问题。下面三条是展示或措辞，都不改判据的真假。

1. **低。** T11g-3 诊断表里，full_pstruct 相邻帧跳动 p90 写成 1.53。三个种子的 `jitter_p90` 是 1.536、1.538、1.500，均值 1.5249，直接保留两位是 **1.52**。先保留三位得到 1.525 再进位，才会写成 1.53。数据在 `T10/t11g3-diag/results.json`。这一格不是判据。
2. **低。** T11g-2 结果写「没有碰撞时两者相同」。full_g 上，墙/柱反事实中位数均值是学到的 0.395 对手写 0.387，无接触是 0.420 对 0.410，差约 0.01，不是逐位相同。有盘盘碰撞的 0.629 对 0.676 与板一致。判据不看这句话。
3. **低。** T11g-3 离线写「召回高 0.092」。0.935 − 0.843 是先各自保留三位再相减。未舍入的差是 0.09149。三条判据用的是未舍入的比较，仍然成立。

训练损失：板上「1.45–1.48 降到 0.37–0.40」对得上两份 `log.txt` 的 `step 18000` 窗口（T11g-b 为 0.366、0.400、0.374，0.366 保留两位是 0.37）。`results.json` 的 `final_loss` 是最后 200 步均值，种子 0 为 0.358。两套定义不一样，判据不依赖损失。

## 1. 真值泄露，部署臂

查了 `T10/t11e2.py` 的 `GDetector`、`fit_sigma_g`、`log_det_err`、`sharpen`、`run_full`。引文在 `evidence/citations.txt`。结果是在 `a0f40248` 及更早的代码上产生的；`02ff5b75` 与 `a0f40248` 的这三份脚本没有 diff。其后的 A3 改动给 `run_full` 加了 `_vp` / `_kf` / `_tp` 等分支，部署臂不进入这些分支。

部署臂 full、full_g、full_gc、full_gc_shift、full_gc_prior：

- 决策用的检测来自网络输出。full 走 `t11d.vis_detect`：相机在真实位姿渲染，换到地图坐标只用 `a_est`（`t11d.py` 47–58 行，与 `GDetector.__call__` 相同）。规划用 `a_est`。撞上、到达、`record`、`log_det_err` 用真值，只记结果，不写回跟踪器。
- `log_det_err` 只往 `rec["det_err"]` 追加，匈牙利配对，不消耗随机数，在 `tracker.step` 之前调用，不改 `z`。
- `sharpen` 只在 `pmode` 为 p50 或 pstruct 时调用，也就是 full_p50、full_pstruct。full_detstruct 走 `detect90`，不走 `sharpen`。五个部署臂的 `pmode` 都是空。
- σ(r) 用 `t11c1b.build(t11c1c.CAL_NS, …)`，`CAL_NS` 是 `dirchk-t11c1c-cal`。`fit_sigma` / `fit_sigma_g` 只吃这份校准帧。评测回合不参与拟合。校准集上用真值配对来估计 σ，是细化写明的做法；评测时 σ 只按距离查表。

结论：部署臂没有把盘的真值写进决策。诊断臂 full_p50、full_pstruct、full_detstruct 故意使用真值，而且代码把它们限制在 `--episodes-from t11d2`。

## 2. 分区卫生

证据：`evidence/git-partition.txt`（`git log --format='%h %ad %s' --date=iso` 与 `git grep` 的原始输出）。

判据提交早于结果提交：

| 项 | 判据 | 结果 |
|---|---|---|
| T11g 细化 | `e83a1d63` 11:53:31 | `9fd25cfd` 13:03:07 |
| T11g-b 细化 | `9fd25cfd` 13:03:07（板上「T11g-b 细化」随 T11g 结果写入，结果目录还没有） | `177af53f` 14:13:57 |
| T11g-2 用 `dirchk-t11e-eval` 的细化 | `e83a1d63`（T11g 细化里的 T11g-2 段） | `9d5d800e` 15:09:49 |
| T11g-3 细化（`dirchk-t11g-test2` 与 `dirchk-t11g3-eval`） | `3f35caee` 16:40:02，该提交没有 `t11g3/` 结果目录 | 离线 `b52862b2` 16:42:23；回路 `a0f40248` 17:47:01 |

新分区只用一次：`dirchk-t11g-test2` 在 `b52862b2` 之前、`dirchk-t11g3-eval` 在 `a0f40248` 之前，都没有出现在任何 `results.json`、`log.txt`、`*.stdout` 里。它们先出现在板和脚本里，这是判据文本，不是结果。

冒烟：仓库里没有冒烟命令行，临时目录也不在仓库里，这一步只能核对到代码。`9fd25cfd` 当时 `--episodes-from` 只有 `t11e`（默认，`dirchk-t11e-eval`）和 `t11d2`。默认落不到后来的两个新命名空间：`dirchk-t11g-test2` 只在 `t11g3.py` 的 `TEST2_NS`，`dirchk-t11g3-eval` 要 `--episodes-from t11g3`，那个选项当时还不存在。T11g 判为不成立，带 `_g` 的臂若不加 `--diagnostic-allow-unpassed-readout` 会直接拒绝；加了这个开关则必须 `--episodes-from t11d2`。所以「冒烟测新接线」这条路径会被代码赶到 T11d-2 的回合上。正式结果的 `args.episodes_from` 与板一致（`t11f` / `t11g2-diag` / `t11g3-diag` 为 t11d2，`t11g2` 为 t11e，`t11g3` 为 t11g3）。

## 3. 复现声明

- `T10/t11f/` 与 `T10/t11g2-diag/` 的 full，三个种子各 100 个 `outcomes` 与 `T10/t11d2/results.json` 的 full 逐回合相同。`repro_t11d2_full_first20` 只在种子 0 写入，值为 true；种子 1、2 没有这个字段，整段 outcomes 仍然相同。
- `T10/t11g2/`、`T10/t11g3/` 的该字段只在种子 0 为 true。代码（`t11e2.py` 938–949 行）在种子 0、未加 `--skip-repro` 时，用 `t11d2.setup_episode` 的前 20 回合跑 `run_full("full", …)`，与 T11d-2 的 `outcomes[:20]` 比较，不同就抛错停跑。这两次正式跑的 full 用的是别的命名空间，整段 outcomes 与 T11d-2 不同，所以这个字段不是拿评测回合自己比自己。

没有重跑合跑回路。字段含义按源码核对，整段 outcomes 按 `results.json` 核对。

## 4. 复算判定

脚本 `recompute_a38.py`。配对自行实现：A 成功且 B 不成功计胜，反过来计负。速度误差、分档、p90 是结果里按种子存好的聚合，再对种子取均值；逐帧原始误差不在 `results.json` 里。成功率从 `outcomes` 重数，并与存好的 `success` 一致。

- **T11f：** G_p = +0.097，G_p50 = +0.063，G_d = +0.090。配对 47 比 18、40 比 21、49 比 22、full_detstruct 对 full_pstruct 30 比 32。读法分支是「定位值得修：目标误差减半」（G_p ≥ 0.05 且胜负至少 2 比 1，G_p50 ≥ 0.5 × G_p）。与 `summary.loc_bound` 一致。
- **T11g：** 五条里 c1、c2 为假（5 米内 0.099；1.5–3 米和 3–5 米超过 0.55 倍），c3、c4、c5 为真，不成立。与存好的 `verdict` 逐项一致。
- **T11g-b：** 五条都真，成立。5 米内 0.062；分档比 0.16、0.35、0.45；召回 0.844 对 0.842，精度 0.850 对 0.804；全换误差 1.08 倍，召回 0.99 倍；斜率 0.98–1.01。各种子 5 米内 0.066、0.056、0.063；3–5 米比 0.53、0.37、0.46。径向/横向六组与板一致。
- **T11g-2：** 增益 +0.063，配对 41 比 22（1.86 比 1，不到 2 比 1），shift 比 0.972，速度误差比 0.657。四条里配对不过，不成立。另报 full_g / struct90m = 0.941，full_g − full_g_prior = −0.007，配对 19 比 21。
- **T11g-3 离线：** 五条仍成立；p90 0.108 / 0.099，超过 0.2 的比例 0.026 / 0.028；召回 0.935 对 0.843，精度 0.849 对 0.844。三条都真，成立。表上的现状、加权平均、投票聚类、全换外观与板一致。
- **T11g-3 回路：** 增益 +0.127，配对 58 比 20，shift 比 0.988，速度误差比 0.446，四条都真，成立。另报 full_gc − full_g = +0.020（30 比 24），full_gc − full_gc_prior = −0.003（19 比 20），full_gc / struct90m = 0.914。struct90m − full_gc = +0.077，配对 35 比 12。
- **T11g-3 诊断与拖尾表：** 四条臂的成功率、速度误差、中位、p90、超过 0.2 的比例、跳动、相关，以及 `T5/t11g-tail/` 六种解码的精度、召回、5 米内误差、p90、超过 0.2 的比例，都与板一致（上面第 1 条的 1.53 除外）。大误差里两个盘占 0.73–0.85，小误差里 0.04–0.06。全换、簇 ≥ 2：精度 0.800、召回 0.927、p90 0.098；加权平均 0.800、0.833、0.342。

## 5. 权重与哈希

只读盘上的文件，权重不在 git 里。

- `T5/t11g-b/ckpt/detg-s{0,1,2}.safetensors` 的 SHA-256 等于 `T5/t11g-b/results.json` 的 `gnet_sha256`。
- `T5/t11c1b/ckpt/detb-s{0,1,2}.safetensors` 等于同文件的 `detector_sha256`。
- `T5/t11g3/results.json` 登记的两份哈希与上面相同。

## 6. 只推理复现

命令：

```bash
.venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11g3.py \
  --out reports/V9-DIRECTION-CHECK/review/A38/t11g3-rerun
```

锁当时空闲，退出码 0，12 秒。`runs` 与 `verdict` 和 `T5/t11g3/results.json` 逐位相同。`args.out` 不同，因为输出不能写回原目录。对照在 `evidence/rerun-compare.txt`。

## 7. 代码复核

臂标志由脚本按 `run_full` 的布尔重写，不 import。五个部署臂：`vel`、`use4`、`sharpen`、`vp_or_kf` 都为假。full 没有 `_g`。full_g 用加权平均的 σ。full_gc、full_gc_shift、full_gc_prior 用聚类 σ；只有 `_shift` 结尾换外观，只有 `_prior` 结尾用手写规则。`_g` 会命中 `full_gc`，随后 `_gc` 把 σ 表从 mean 换成 cluster，两套不会叠用。`sharpen` 与 `gmode` 在 `if/elif` 的不同支上。full 的检测路径与 T11d-2 的 `vis_detect` 相同；第 3 节的逐回合相同是这件事的结果。

`raw_Gc` 与 T11g-3 细化一致：半径 0.35，按原检测器概率从高到低，离已有簇心 ≤ 半径则并入并把簇心改成加权平均，否则开新簇；少于 2 个 patch 的簇丢掉，全都太小时留权重和最大的一簇。多个簇都在半径内时，并入的是列表里的第一个，细化没有要求「最近的那个」。

`evaluate` / `fit_calib` / `judge` 与 T11g 细化一致。5 米内召回和误差中位数走 `t11c1b_diag.score`：真值距离 `dist < 5`，配对 ≤ `t11c1.MATCH`。分档是 [0, 1.5)、[1.5, 3)、[3, 5)。斜率是真值距离在 [0.5, 5.0) 上，检测距离对真值距离的回归，门槛 0.95–1.05，每个种子、两种外观。距离校准是 0.5 米一箱、至少 20 对、中位数偏移，与 `t11c1c` 的 `BIN` / `MIN_PAIRS` 相同。T11g-b 的 `t11gb.py` import `t11g`，判据函数是同一份；五条与存好的 verdict 一致。

变异：`git archive HEAD` 导出到 `/tmp/a38-r0` 与 `/tmp/a38-min1`（`src` 与 T11g-3 依赖的 T5 脚本、两份 `results.json`）。副本的 `t5.ROOT` 不是仓库根，所以把副本里的 `artifacts/locks/m0-worker.lock` 符号链接到仓库的同一把锁，没有另开锁。权重目录只读符号链接。`PYTHONPATH` 指向副本的 `src`。diff 在 `evidence/mutation.diff`。

| 改动 | 5 米内召回 | 精度 | 判定 | 预期 |
|---|---|---|---|---|
| 原样（复现） | 0.935 | 0.849 | 成立 | — |
| 半径 0，簇仍 ≥ 2 | 0.848 | 0.853 | 不成立（召回不再高于加权平均 0.05） | 拆不开两个盘，召回掉回去 |
| 半径 0.35，簇 ≥ 1 | 0.946 | 0.762 | 不成立（精度低于现状 − 0.02） | 单 patch 碎片拉低精度、略抬召回 |

现状臂和加权平均臂在两次变异里与原样逐位相同，变的只有 Gc。数字在 `evidence/mutation-summary.json`。

## 8. 板上数字

对 T11g-b 结果、T11g-2 结果、T11g-3 诊断结果、T11g-3 结果四节，脚本把每个小数和「A 比 B」对进结果文件或本脚本输出。对不上而需要解释的，就是上面三条低严重度（1.53、无碰撞「相同」、0.092 的舍入），加上两处不是结果的数：

- 「T11d-2 时 full 是 0.870」是 `T10/t11d2/results.json` 的 `ratio_full_struct90m` = 0.869565，保留三位为 0.870。
- 「22.5°」是 `t10.HEADINGS` 的 16 个朝向（360/16），不是这次的测量。

「至少 2 比 1」是开跑前的门槛，不是某一次的胜负。

## 复现命令

```bash
.venv/bin/python reports/V9-DIRECTION-CHECK/review/A38/recompute_a38.py
.venv/bin/python reports/V9-DIRECTION-CHECK/T5/t11g3.py \
  --out reports/V9-DIRECTION-CHECK/review/A38/t11g3-rerun
```

变异命令见 `evidence/mutation.diff` 文件头和本节第 7 项。锁忙时 `t11g3.py` 退出 75；这次锁空闲，三项推理都跑完了。
