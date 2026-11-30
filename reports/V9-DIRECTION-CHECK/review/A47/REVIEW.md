# A47 独立复算：C3R final

**结论：有出入**

四条门和预登记列出的只报告项，按每个统计量新开 `numpy.random.default_rng(0)`、4000 次、`np.percentile` 线性插值重算后，与 `final/verdict.json` 逐位相同（`evidence/recompute.stdout` 的 `VERDICT_BIT_EXACT True`，`VERDICT_DIFF_N 0`）。有理数门槛与 `pass` 一致，四条都过（`PASS_ALL True`，`PASS_MATCH True`）。

出入有两处，都不改门，也不改 `results.json` 里的结局。

1. `RESULT.md` 各种子写「MCV / MC 分别是 0.956、0.980、0.936」。种子 1 是 `286/292 = 0.9794520548`，三位是 `0.979`。脚本输出第 330 行 `SEED1_COUNTS M 276 MC 292 MCV 286 ratio 286/292 0.9794520548 3dp 0.979`，第 339–340 行 `SEED_RATIO_RESULT_MATCH False`、`SEED1_RATIO_EXACT 286/292 0.9794520548 3dp 0.979 result_wrote 0.980`。种子 0、2 的三位 `0.956`、`0.936` 与原文一致。MC − M 的 `+17、+16、+21` 和 H 差的 `+0.224、+0.225、+0.217` 也一致（`SEED_DIFF_TEXT_MATCH True`，`SEED_H_TEXT_MATCH True`）。
2. 同文件写「final 的点值更大」。小检查的 MCV − MC 是 `−0.030`，final 是 `−0.042`。有符号点值 final 更小（`SIGNED_POINT_FINAL_LARGER_THAN_EXPLORE False`）；代价幅度 final 更大（`COST_MAGNITUDE_LARGER True`）。同句已经写出这两个负数。区间「不跨 0」与 `MCV_MC_CI_CROSSES_0 False` 一致。

复算脚本 `a47_recompute.py` 不 import `judge_c3`、`final_recheck`、`c3_read`、`c3_recheck`、`boundary_check`、`c1f_read` 或 `t11e2`（`IMPORT_BANNED False`）。环境是 `.venv/bin/python`，numpy `2.5.3`。未跑 t11e2 主程序，未调用 `setup_episode` / `generate_episode`，未训练，未碰 `m0-worker.lock`。`c3_freeze.py check` 以子进程跑过，它会导入 t11e2 算文件哈希，不生成回合。

## 1. 输入身份

查了 `final/results.json` 的 SHA-256、`args`、种子、每臂回合数、网络哈希、`h_ep` 合计、冻结清单和 `git diff`。证据在 `evidence/recompute.stdout` 的 `SHA256_*`、`ARGS_*`、`SEEDS`、`ARM_LEN`、`NET_MATCH`、`H_EP_SUM_MATCH`、`FREEZE_*`、`GITDIFF_EMPTY`，引文在 `evidence/citations.txt`。

- SHA-256 `7bba59e0845e0ffa09e4cb3b737914bb3b49ea82a5905575350991b30f91b8a0`，`SHA256_MATCH True`。`verdict.json`、`log.txt`、`judge.txt`、`final-lid.txt` 与 `RESULT.md` 所记哈希一致（四行 `SHA256_*_MATCH True`）。
- 种子 `[0, 1, 2]`，`SEEDS_MATCH True`。七个臂都是 `[300, 300, 300]`，`ARM_LEN_300 True`。成功、撞上、超时之和都是 900（`SUM3_oracle 900`，其余臂同）。结局标签只有 `success`、`collision`、`timeout`。
- `args` 的值：`episodes_from` `c3-final`，`n_disks` `6`，`seeds` `0,1,2`，`episodes` `300`，`freeze` `reports/V9-DIRECTION-CHECK/C3R/FREEZE.json`，`gdir` `t11g-c1`，`gcdir` `t11c1b-c1-confirm`，`vdir` `t11e1b`，`pdir` `a3b`，`bdir` `t11c1b-c1`，`v4dir` `None`，`samples` `20000`，`steps` `1500`，`n_train_self` `400`，`n_cal` `20`。七个臂与预登记一致。`ARGS_VALUE_MATCH True`。这些字段在 JSON 里是字符串，和整数做严格相等是 `ARGS_STRICT_TYPE_MATCH False`；按字符串读与登记值相同。
- 三个种子的 `bnet_sha256`、`pnet_sha256` 与 `T5/t11c1b-c1/results.json`、`T5/a3b/results.json` 逐种子相同，`NET_MATCH True`。
- `h_ep` 第 0 列之和等于 `near_n`，第 1 列之和等于 `trk_aged_n`，六个有跟踪的臂都是 `H_EP_SUM_MATCH_* True`，合计 `H_EP_SUM_MATCH True`。MC 是 cover `57624`、near `87076`；M 是 cover `35591`、near `80946`。
- 冻结清单 `combined_sha256` `290bbebf3b805bcff3770bc63a03e743d8844e19b536d54f80046df0691d520b`，55 个源文件，27 个权重与结果文件，`frozen_at` `2026-11-28T22:17Z`，上限 `18000`。`FREEZE_ID_MATCH True`。
- `.venv/bin/python reports/V9-DIRECTION-CHECK/C3R/c3_freeze.py check --freeze reports/V9-DIRECTION-CHECK/C3R/FREEZE.json` 退出码 0，标准输出 `冻结一致`（`FREEZE_CHECK_OK True`，原文在 `evidence/freeze_check.txt`）。
- `git diff 7890991c 1caeac51 -- FREEZE.json PREREG.md judge_c3.py run_c3r.sh t11e2.py` 为空（`GITDIFF_EMPTY True`，`GITDIFF_STDOUT_LEN 0`，原文在 `evidence/git_diff.txt`）。

成功数：oracle `900`，struct90m `825`，struct180m `890`，M `828`，MC `882`，M_vpn `799`，MCV `844`。

## 2. 四条门

点估计按成功数与 H 的整数计数，用 `fractions.Fraction` 和「≥」。区间有两套。

- **自己的发生器：** `random.Random(20261130)` 一条流，4000 次，最近秩百分位（`ceil(0.025·n)-1` 与 `ceil(0.975·n)-1`）。最大端点差 `OWN_MAX_ABS_ENDPOINT_DIFF 0.002222222222222195`，出在 G3 上端（`OWN_G3` 的 `minus` 第二项）。这是 2/900，和一格成功之差同一量级。
- **预登记写法：** 每个统计量新开 `numpy.random.default_rng(0)`，`np.percentile` 取 2.5 与 97.5。`VERDICT_BIT_EXACT True`。

| 门 | 点估计（脚本） | 预登记区间与 verdict 逐位 | 有理数 | 过 |
|---|---|---|---|---|
| G1 | `900/900 = 1.000` | 判定脚本未给 G1 区间；点值逐位 | `900/900 ≥ 9/10` | 是 |
| G2 | `0.662 − 0.440 = +0.222 [+0.208, +0.236]` | 是，`CI_G2 [0.20820019924810867, 0.23609003959196717]` | `H(MC)−H(M) ≥ 1/10` | 是 |
| G3 | `(882 − 828) / 900 = +0.060 [+0.039, +0.081]`，配对 `65 比 11` | 是 | `54/900 ≥ −2/100` | 是 |
| G4 | `844/882 = 0.957 [0.936, 0.977]`，配对 `14 比 52` | 是，`CI_G4 [0.9358108108108107, 0.977116704805492]` | `844/882 ≥ 95/100` 且下界 `≥ 0.90` | 是 |

三位格式与 `RESULT.md` 的门表一致，见 `RESULT_G1` … `RESULT_G4`。G4 的全精度点值是 `0.9569160997732427`（约分 `422/441`）。下界比 0.90 高 `G4_CI_LO_MINUS_0.90 0.03581081081081072`。

**余量**（其他臂不动；G4 的区间不随「只改成功总数」重抽）：

- G1：oracle 再少 `90` 个仍过（`810/900`），再少 `91` 个不过（`809/900`）。`MARGIN_G1_still 90 fail_if_fewer 91`。
- G2：MC 的覆盖步再少 `10630` 个仍过，再少 `10631` 个不过。现有覆盖步 `57624`，近处步 `87076`，门槛上的最少覆盖步 `46994`。`MARGIN_G2_still 10630 fail_if_fewer_cover 10631`。
- G3：MC 再少 `72` 个仍过（差恰好 `−18/900`），再少 `73` 个不过。`MARGIN_G3_still 72 fail_if_fewer 73`。
- G4：`0.95 × 882 = 837.9`。`837/882` 不过（`0.9489795918367347`），`838/882` 过（`0.9501133786848073`）。实得 `844`，只多 `6` 个；再少 `7` 个点值就不过。`G4_AUTHOR_EXTRA6_MATCH True`。作者写的「只多 6 个」与这个计数一致。

## 3. 只报告各项

六个成功率之差的点估计、预登记区间、配对都逐位相同。三位格式与 `RESULT.md`、`judge.txt` 一致。

| 项 | 三位 | 配对 | 区间是否跨 0 |
|---|---|---|---|
| MCV − MC | `-0.042 [-0.063, -0.022]` | `14 比 52` | 否（`MCV_MC_CI_CROSSES_0 False`） |
| M_vpn − M | `-0.032 [-0.057, -0.007]` | `47 比 76` | 否 |
| MCV − M | `+0.018 [-0.010, +0.047]` | `66 比 50` | 是 |
| struct180m − struct90m | `+0.072 [+0.048, +0.099]` | `68 比 3` | 否 |
| MC − struct180m | `-0.009 [-0.022, +0.002]` | `10 比 18` | 是 |
| M − struct90m | `+0.003 [-0.019, +0.028]` | `44 比 41` | 是 |

`RESULT.md` 里 M_vpn − M 与 M − struct90m 没有印配对。配对在 `verdict.json` 里，与上表一致。跨 0 的三项，原文写「分不出」，与区间相符。

H 的点值与区间逐位相同。三位：struct90m `0.390`，struct180m `0.629`，M `0.440`，MC `0.662`，M_vpn `0.428`，MCV `0.648`。struct180m − struct90m 的 H 差是 `+0.238 [+0.222, +0.257]`（`CELL_Hdiff`）。

比值：`MC / struct180m = 0.991`。各臂 / oracle：`0.917 0.989 0.920 0.980 0.888 0.938`（struct90m、struct180m、M、MC、M_vpn、MCV）。

各臂明细与 `RESULT.md` 的表一致（`ARM_ROW_*`）。撞上 / 超时 / 撞上前没在跟踪：

- oracle `0 / 0`
- struct90m `72 / 3 / 68`
- struct180m `9 / 1 / 6`
- M `64 / 8 / 50`
- MC `11 / 7 / 2`
- M_vpn `78 / 23 / 63`
- MCV `29 / 27 / 20`

近处速度误差三位：struct90m `0.092`，struct180m `0.089`，M `0.112`，MC `0.110`，M_vpn `0.159`，MCV `0.138`。位姿误差：M `0.074`，MC `0.073`，M_vpn `0.161`，MCV `0.122`。按轨迹年龄分的中位数是三个种子中位数的平均，与 `verdict.json` 逐位相同（六行 `BIT_BY_AGE_* True`）。

柱子地图是三个种子 `missing_per_ep`、`phantom_per_ep`、`center_err_median` 的平均。漏柱子 MC `0.111111` → 两位 `0.11`，MCV `0.175556` → `0.18`。假柱子 MC `0.000000` → `0.00`，MCV `0.091111` → `0.09`。柱心 MC `0.061707` → `0.062`，MCV `0.083487` → `0.083`。与「0.11 → 0.18，0 → 0.09，0.062 → 0.083」一致。

被挡检测按 `n_blk_tested` 加权：MC `0.7327935222672065`（`n 494`）两位 `0.73`；MCV `0.5164644714038128`（`n 577`）两位 `0.52`。`BLK_TEXT_MATCH True`。不加权的 MCV 均值是 `0.5117207760348768`，两位会是 `0.51`；作者的 `0.52` 对的是加权值。

转头 `look_frac`：`0.181 0.101 0.091 0.146 0.078`（M、MC、MCV、struct90m、struct180m），`LOOK_TEXT_MATCH True`。没转到 `lag_frac`：`0.207 0.137 0.129 0.165 0.108`，`LAG_TEXT_MATCH True`。

接缝按步数与 `n3_seam`、`n3_rest` 加权。每步合并数 MC `0.13270722743977134` → `0.133`，MCV `0.1191810737033667` → `0.119`。3 米内接缝区 / 其余：MC `0.0181` / `0.0205`，MCV `0.0194` / `0.0211`。接缝区的误差小于其余，原文「接缝不比别处差」与这两个数相符。

## 4. RESULT.md 的其他说法

各臂表见第 3 节，`ARM_ROW_*` 与原文逐格相同。各种子三行里，差值和 H 差相同；比值的中间一位见文首。

「视觉柱子的代价」那段：超时 `7 → 27`（`TOUT_MC_MCV 7 27`），撞上 `11 → 29`（`COLL_MC_MCV 11 29`），撞上前没在跟踪 `2 → 20`（`UNT_MC_MCV 2 20`），位姿 `0.073 → 0.122`，地图与被挡见上。相对损失 `G4_REL_LOSS 0.043084 4.3%`，与「实际损失 4.3%」一致。MCV − MC 的区间不跨 0，原文「这次能分出来」与这个区间相符。

「两台相机的收益大致抵过了视觉柱子的代价」：点估计 `+0.060` 与 `−0.042222222222222223` 相加等于 MCV − M 的 `+0.017777777777777778`（三位 `+0.018`）。`SENTENCE_ARITHMETIC_HOLDS True`。这个残余的区间 `[-0.010, +0.047]` 跨 0，`MCV_M_CI_CROSSES_0 True`，与同句的「分不出」相符。这句话站得住。

小检查对 final 的表，小检查列从 `C3/c3/reading.json` 取出：

| 项 | reading.json 格式化后 | 与 RESULT 的小检查列 |
|---|---|---|
| G1 | `SMALL_G1 1.000` | 一致 |
| G2 | `SMALL_G2 +0.208`（raw `0.20775787328437917`） | 一致 |
| G3 | `+0.037 [+0.003, +0.073] 17 比 6` | 一致 |
| G4 点值 | `0.969`（raw `0.9686411149825783`） | 一致 |
| MCV − MC | `-0.030 [-0.070, +0.003] 7 比 16`，区间跨 0 | 一致 |
| M_vpn − M | `-0.060` | 一致 |
| MC − struct180m | `-0.017` | 一致 |

G4 的小检查区间 `[0.929, 1.004]` 不在 `reading.json`（`SMALL_G4_CI_IN_READING False`）。它与 `PREREG.md` 里「约 [0.929, 1.004]」相同（`evidence/citations.txt` 首段）。本卡不重抽探索回合。final 列的门与第 2 节相同。

作者复算的十个区间：用 `random.Random(20261129)`、10000 次、下标 `int(0.025·n)` 与 `int(0.975·n)-1` 重算 G2、G3、G4、六个成功率之差和 H 的参照差。最大端点差 `AUTHOR_MAX_ABS_ENDPOINT_DIFF 0.0011111111111111321`，与 `1/900 = 0.0011111111111111111` 之差小于 `1e-12`（`AUTHOR_MAX_IS_ONE_OVER_900 True`），四位小数 `0.0011`（`AUTHOR_MAX_ROUNDED_4DP 0.0011`）。达到一格成功之差的端点在 `AUTHOR_G3` 上端、`AUTHOR_mv_minus_m` 下端、`AUTHOR_ref180_minus_ref90` 两端、`AUTHOR_m_minus_ref90` 上端。与作者写的位置一致，也与自己的发生器（最大 `0.002222222222222195`）同一量级。H 的另一算法 `cover3 × (1 − 年龄 < 3 占比)` 六个臂到第 4 位小数都相同（六行 `H_ALT_4DP_* True`）。

用时：账本 `2026-11-29T01:16:52Z final exit=0 用时 10714s`，上限行写着 `18000s`。从 `2026-11-28T22:18:18Z` 到 `2026-11-29T01:16:52Z` 是 `WALL_SECONDS 10714`。`final/log.txt` 末行是 `[done] 10706s`，那是 t11e2 进程内的秒数；`RESULT.md` 的 10714 对的是账本和墙钟。

盖子：`LID_N 179`，`LID_BAD 0`，`LID_ALL_OPEN_AC True`。首条 `2026-11-28T22:18:18Z lid=No 'AC Power' 100%`，末条 `2026-11-29T01:16:26Z lid=No 'AC Power' 100%`。

冻结核对三处：`run_c3r.stdout` 里 `冻结一致` 两行（`STDOUT_FREEZE_COUNT 2`），`final/log.txt` 第 1 行 `[冻结] 一致`，账本第三行 `冻结一致`。`FREEZE_THREE True`。

种子 0：`repro_t11d2_full_first20` 是 `[True, None, None]`，与 `verdict.json` 相同（`REPRO_SEED0_TRUE True`）。日志第 4 行是 `[s0 复现] 抄写的 full 循环在 T11d-2 前 20 回合上 逐回合相同`。本卡没有重跑抄写循环。日志里 21 行臂读数的成功、撞上、超时到两位小数与 `results.json` 一致（`LOG_ARM_RATES_MATCH True`）。

## 5. 措辞

`RESULT.md` 与 BOARD「阶段 C3 登记段 final 结果」一节：

- G4 余量写了。`RESULT_HAS_G4_MARGIN True`（「余量很小」「只多 6 个」）。BOARD 写了「余量很小」和「至少 838 个成功，实得 844 个」，`BOARD_HAS_G4_MARGIN True`。
- 只报告的项在「只报告的各项（不设门）」下，`RESULT_REPORT_ONLY_HEAD True`。跨 0 的差写的是「分不出」，没有写成门。
- 结论句是否定式：`不说明相机配置现实`，`也不说明架构被证明正确`。BOARD 是 `不说相机配置现实，也不说架构被证明正确`。`RESULT_DENIES_REALITY True`，`BOARD_DENIES_REALITY True`。含「证明」或「现实」的原句在 `evidence/citations.txt`。
- 小检查标明「不算证据」，`RESULT_EXPLORE_NOT_EVIDENCE True`。门的结论没有拿小检查当证据。

超出字面的一处是文首第 2 条：「点值更大」。同段主题是代价，幅度比较成立，有符号比较不成立。确认性支持是预登记允许的句子。

BOARD 写「180° 主要省掉撞上没跟踪的盘：M 50 次，MC 2 次，MCV 20 次」。这三个数与 `UNT_M 50`、`UNT_MC_MCV 2 20` 一致。M 的撞上是 `64`，MC 是 `11`。

## 限制

`look_frac`、`lag_frac`、位姿误差、近处速度误差、地图的每回合率，在 `results.json` 里已经是每个种子一个数。这里对三个种子取平均，或按 `n_blk_tested`、`n3_seam`、`n3_rest`、步数加权，没有从逐步日志重算。按年龄分的速度中位数与 `verdict.json` 逐位相同，比的是各种子中位数的平均。

种子 0 与 T11d-2 的逐回合相同，只核对了结果里的标记和日志那一句，没有重跑抄写循环。小检查 G4 的区间没有在 `reading.json` 里，没有重抽探索回合。

未改冻结文件，未改 `RESULT.md`。出入留在本报告，由作者处理。
