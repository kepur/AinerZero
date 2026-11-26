# A45 独立复算：B-I2R2 final

**结论：有出入**

五条门和预登记列出的只报告项，按每个统计量新开 `numpy.random.default_rng(0)`、4000 次重抽样重算后，与 `final/verdict.json` 逐位相同（脚本输出 `VERDICT_BIT_EXACT True`，`verdict_diff_n` 0）。有理数门槛与 `pass` 一致，五条都过（`PASS_ALL True`）。

出入只有一处措辞。`RESULT.md` 写「种子 1 前七个臂的日志读数也逐字相同」。去掉行末墙钟 `(…s)` 后，七行读数逐字相同（`LOG_S1_FIRST7_READING_IDENTICAL True`）。整行并不相同（`LOG_S1_FIRST7_FULL_LINE_IDENTICAL False`）。主臂墙钟是中止那次的 `(5314.4s)` 与重跑的 `(453.4s)`。这不改任何门，也不改 `results.json` 里的结局。

复算脚本 `a45_recompute.py` 不 import `judge_b2`、`judge_b`、`boundary_check`、`r*_read` 或 `t11e2`。环境是 `.venv/bin/python`，numpy 2.5.3。未跑 t11e2，未生成回合。

## 1. 输入身份

查了 `final/results.json` 的 SHA-256、`args`、种子和每臂回合数。证据在 `evidence/recompute.stdout` 的 `SHA256_*`、`ARGS`、`SEEDS`、`ARM_LEN`、`COUNT`。

- SHA-256 `453870efbcef88f60736f526755f500ffcf6d3277d74c1910e4d0c2e4ce4ee24`，`SHA256_MATCH True`。`verdict.json`、`log.txt`、`judge.txt`、`final-lid.txt` 以及中止那次的 `results.json`、`log.txt` 与 `RESULT.md`、`ABORT.md` 所记哈希一致（六行 `SHA256_* MATCH`）。
- 种子 `[0, 1, 2]`。九个臂都是 `[300, 300, 300]`。成功、撞上、超时之和都是 900。各臂存档的比率与结局计数一致（`STORED_RATE_MATCH` 九行都是 True）。
- `args`：`episodes_from` `b2-final`，`seeds` `0,1,2`，`episodes` `300`，`freeze` `reports/V9-DIRECTION-CHECK/B-I2R2/FREEZE.json`，`gdir` `t11g-b`，`gcdir` `t11g3`，`vdir` `t11e1b`，`samples` `20000`，`steps` `1500`，`n_train_self` `400`。以上十项 `MATCH True`。`v4dir`、`pdir` 都是 None，`n_cal` 20。
- 冻结清单 `combined_sha256` `1d34e259b677db37c09ce11f323a4394a8d16d6abb253a0c77b31988c038c61e`，55 个文件（`FREEZE_N_FILES_55 True`），`frozen_at` `2026-11-25T20:54Z`。
- 复现标记 `REPRO [True, None, None]`，与 `verdict.json` 一致。

主臂成功数 832，对照臂：struct90m 778，M_shift 821，D 761，full_gc 740，full 702，struct90m_lk180_w15 844，M_prior 829，oracle 900。

## 2. 五条门

点估计按成功数。区间有两套。

- **自己的发生器：** `random.Random(20261126)` 一条流，手写线性百分位，4000 次。宽度与 `verdict.json` 接近，端点差一档在千分之一上下。最大宽度差是 G3 的 `own_width_minus 0.0022222222222221255`。G2 下端点差 `own_lo -0.0012072388538975076`。
- **预登记写法：** 每个统计量新开 `numpy.random.default_rng(0)`。五行 `prereg_match True`（G1–G3、G5；G4 无区间）。整份判定 `VERDICT_BIT_EXACT True`。

| 门 | 点估计（脚本） | 预登记区间与 verdict 逐位 | 有理数 | 过 |
|---|---|---|---|---|
| G1 | `832/778` = `1.069408740359897`，三位 `1.069 [1.035, 1.107]` | 是 | `416/389 >= 17/20` | 是 |
| G2 | `821/832` = `0.9867788461538461`，三位 `0.987 [0.966, 1.009]` | 是 | `821/832 >= 19/20` | 是 |
| G3 | `(832-761)/900` = `0.07888888888888888`，配对 111 比 40 | 是，下界 `0.05111111111111111` | `71/900 >= 1/20` 且下界 > 0 | 是 |
| G4 | `0.1553351589995758/0.31359866576249357` = `0.4953310583190431`，三位 `0.155 / 0.314 = 0.495` | 无区间，`G4_VALUE_MATCH True` | 比值 `<= 3/4` | 是 |
| G5 | `(832-740)/900` = `0.10222222222222223`，配对 119 比 27 | 是，下界 `0.07666666666666666` | `23/225 >= 1/20` 且下界 > 0 | 是 |

`PASS_MATCH True`，与作者的五条 `pass` 都是 True 一致。`RESULT.md` 表上的三位读数由 `RESULT_G1` … `RESULT_G5` 复现。

**余量**（其他臂的成功数不动；G3、G5 只动点估计，不重抽区间）：

- G1：主臂再少 170 个仍过，再少 171 个不过（`MARGIN G1_main_fewer_to_fail fewer_or_step 171`）。
- G2：主臂在分母上。再少成功不会跌破 0.95（`never_fails_this_direction`）。主臂再多 33 个成功则不过；M_shift 再少 31 个成功则不过。
- G3：主臂再少 26 个，点估计仍 ≥ 0.05；再少 27 个则点估计不过。现区间下界折成 46.0 个成功差，高于 0。
- G4：不是成功数。速度误差比还差 `ratio_room 0.2546689416809569` 才到门槛 3/4；主臂中位数平均的上限是 `vel_cap 0.23519899932187016`，余量 `vel_room 0.07986384032229436`。
- G5：主臂再少 47 个，点估计仍 ≥ 0.05；再少 48 个则不过。区间下界折成 69.0 个成功差。

## 3. 只报告各项

七个差的点估计、预登记区间、配对、撞上差、超时差都 `prereg_match True`，`REPORT_PAIRED_MATCH True`。三位格式与 `RESULT.md`、`judge.txt` 一致。

| 项 | 点估计 | 三位区间 | 配对 | 撞上差三位 | 超时差三位 |
|---|---|---|---|---|---|
| M − full | `0.14444444444444443` | `+0.111 +0.179` | 164 比 34 | `-0.130` | `-0.014` |
| full_gc − full | `0.042222222222222223` | `+0.009 +0.076` | 120 比 82 | `-0.041` | `-0.001` |
| D − full | `0.06555555555555556` | `+0.034 +0.096` | 119 比 60 | `-0.050` | `-0.016` |
| M − M_prior | `0.0033333333333333335` | `-0.016 +0.022` | 38 比 35 | `-0.003` | `+0.000` |
| struct90m − M | `-0.06` | `-0.089 -0.031` | 38 比 92 | `+0.062` | `-0.002` |
| struct90m_lk180_w15 − M | `0.013333333333333334` | `-0.010 +0.038` | 49 比 37 | `-0.011` | `-0.002` |
| struct90m_lk180_w15 − struct90m | `0.07333333333333333` | `+0.050 +0.098` | 73 比 7 | `-0.073` | `+0.000` |

比值与 verdict 逐位相同：M / oracle `0.9244444444444444`（三位 0.924），struct90m / oracle `0.8644444444444445`（0.864），M / struct90m_lk180_w15 `0.985781990521327`（0.986）。

各臂三位表 `ARM_TABLE_MATCH True`。成功数见上。撞上与超时的三位是：oracle 0.000 / 0.000；struct90m 0.136 / 0.000；struct90m_lk180_w15 0.062 / 0.000；full 0.203 / 0.017；full_gc 0.162 / 0.016；D 0.153 / 0.001；M 0.073 / 0.002；M_shift 0.087 / 0.001；M_prior 0.077 / 0.002。近处速度误差三位：full 0.337，full_gc 0.161，D 0.314，M 0.155。

转头与没转到，是 `results.json` 里各种子已经汇总的 `look_frac` / `lag_frac` 再取平均，与 verdict 逐位相同。三位：D 0.197 / 0.246，M 0.197 / 0.246，M_shift 0.203 / 0.253，M_prior 0.195 / 0.241，struct90m_lk180_w15 0.153 / 0.180。

M − M_prior 的区间跨过 0，`RESULT.md` 写「分不出」与这个区间相符。这些项都在 `RESULT.md` 的「只报告的各项（不设门）」下。

## 4. RESULT.md 的其他说法

dev 读数从 `dev/verdict.json` 取出，三位与 `RESULT.md` 的 dev 表一致：`RESULT_DEV_G1 1.023`，`RESULT_DEV_G2 1.037`，`RESULT_DEV_G3 +0.043 [+0.000, +0.090]`，`RESULT_DEV_G4 0.486`，`RESULT_DEV_G5 +0.080 [+0.030, +0.130]`，`RESULT_DEV_K1 -0.017 [-0.050, +0.017]`，`RESULT_DEV_STW +0.057 [+0.017, +0.100]`。dev 的 G3 `DEV_PASS_G3 False`，与「按门槛读不过」一致。

G3 的「约 1.3 个标准误」可以复现。算法：区间半宽除以 1.96 当作标准误，两次之差的标准误取平方和的平方根。全精度：差 `0.03555555555555555`（三位 0.036），半宽 dev `0.044999999999999984`、final `0.02888888888888891`，标准误 `0.027283126419122762`，倍数 `1.3032067883039473`。用 RESULT 表上的三位差 0.036 再算的倍数是 `1.318015383026816`（`G3_SE_ROUNDED`）。final 落在 dev 区间内（`final_in_dev_ci True`），dev 的点估计低于 final 下界（`dev_below_final_lo True`）。

种子 0：九个臂的逐回合结局与中止那次完全相同（`SEED0_ALL_ARMS_IDENTICAL True`）。中止的 `results.json` 只有种子 `[0]`。

种子 1：见文首。七行读数相同，整行墙钟不同。中止日志没有 M_shift 这一行（`LOG_S1_SHIFT_IN_ABORTED False`）。

用时：账本 `2026-11-26T10:54:59Z final exit=0 用时 10992s`，在 18000 秒上限内（`LEDGER_10992 True`）。进程日志是 `[done] 10990s`。`RESULT.md` 写的 10992 秒对的是账本，不是进程内的 10990。从 `07:51:47Z` 到 `10:54:59Z` 就是账本上的 10992 秒。

盖子：`final-lid.txt` 184 条，`bad 0`，`LID_ALL_OPEN_AC True`。抽查首尾都是 `lid=No 'AC Power'`（`evidence/citations.txt`）。

措辞：含「证明」或「现实」的只有第 87–88 行的否定清单（不说架构被证明正确，不说相机转速现实）。确认性支持是预登记允许的句子。只报告项没有被写成门。

## 5. 中止那次

`ABORT.md`、`pmset_sleep.txt`、`ledger.txt` 对得上。合盖一条：`2026-11-25 22:39:41 +0000`，`Clamshell Sleep`，`Using AC (Charge:100%)`（`PMSET_CLAMSHELL` 1 条）。账本停止行 `2026-11-26T01:57:12Z final exit=143 用时 18144s`（`LEDGER_18144 True`）。中止目录没有 `verdict.json`（`ABORTED_HAS_VERDICT False False`）。主臂在中止日志里的墙钟是 `(5314.4s)`。

`git diff 2cbd0389 8c77ac3a -- FREEZE.json PREREG.md run_b2.sh` 为空（`GITDIFF_EMPTY True`，`GITDIFF_STDOUT_LEN 0`）。

## 限制

`look_frac` 与 `lag_frac` 在 `results.json` 里已经是每个种子一个数。这里只对三个种子取平均，没有从逐步日志重算。位姿、检测 p90、被挡检测的长串，`RESULT.md` 指向 `final/log.txt`；本卡清单要求比对的差、比、撞上、超时和转头占比已经重算。那些长串没有再解析成独立数字。

未改冻结文件，未训练，未碰 `m0-worker.lock`。
