# A43 复核：阶段 B 重做（B-I2R2）冻结前

- **复核人：** grok-p7w2。作者 claude 没有做这份复核。
- **对象：** `9663544d` 到 `a1651ebd` 的 `t11e2.py`，以及 `B-I2R2/` 的预登记、`judge_b2.py`、`b2_freeze.py`、`run_b2.sh`、`guard_check.txt`、`smoke/`。预登记 r1 是 `4b853827`。dev 已跑完，结果在 `B-I2R2/dev/`。
- **结论：建议冻结。** 五条门和用户 2026-11-25 的决定一致，判定脚本与预登记逐条一致，dev 上的独立复算与 `judge_b2.py`、已发布的 `verdict.json` 逐位相同。新守卫在生成 `b2-final` 回合之前。r0 到 r1 没有改门、臂、回合和预算上限。

没有跑 `t11e2` 主程序，没有调用 `setup_episode` / `generate_episode`，没有碰 `m0-worker.lock`。环境是 `.venv/bin/python`。

## 1. 门与判定脚本

查的是 `B-I2R2/PREREG.md` §1 和 `judge_b2.py` 的 `judge()`。引文在 `evidence/citations.txt`。

| 门 | 预登记 | 脚本 | 比较 |
|---|---|---|---|
| G1 | M / struct90m ≥ 0.85，点估计 | `value >= 0.85` | 一致 |
| G2 | M_shift / M ≥ 0.95，点估计 | `value >= 0.95` | 一致 |
| G3 | M − D ≥ 0.05，且区间下界 > 0；D = full_bc_at30_lk180_w15 | `value >= 0.05 and ci[0] > 0` | 一致 |
| G4 | 近处速度误差 M / D ≤ 0.75，各种子中位数的平均 | `mean(near_vel_err_median)` 再 `<= 0.75`，没有区间 | 一致 |
| G5 | M − full_gc ≥ 0.05，且区间下界 > 0 | 同 G3 | 一致 |

重抽样是回合整簇、4000 次、种子 0。`boot()` 每次调用都 `np.random.default_rng(0)`，每个统计量一条新流，和 `judge_b.boot` 一样。配对胜负写在 G3、G5 和只报告的差值里，不参与 `pass`。

只报告的项与 §1 对得上，没有多、没有少：M − full、full_gc − full、D − full、M − M_prior、struct90m − M、struct90m_lk180_w15 − M、struct90m_lk180_w15 − struct90m、M / oracle、struct90m / oracle、M / struct90m_lk180_w15、各臂撞上与超时、五个会转头的臂的 `look_frac` 与 `lag_frac`。位姿、地图、检测和被挡统计留在 t11e2 的逐臂输出里，预登记写的就是这样，判定脚本不再汇总一遍。

防呆：`episodes_from` 不对、种子不是 0、1、2、缺臂、回合数不是 100（dev）或 300（final）都会 `RuntimeError`。合成结果上官方脚本和独立脚本都报了这四句。

**结论：通过。**

## 2. 独立复算

`a43_recompute.py` 不 import `judge_b2`、`judge_b`、`r*_read`。它自己做矩阵、配对和重抽样，再另起进程跑 `judge_b2.py` 比 JSON。输出在 `evidence/recompute.stdout`，`recompute_summary.json` 的 `mismatches` 是空的。

合成数据上五条门的点估计、区间、配对和 pass，以及只报告各项的点估计和区间，都逐位相同。门槛：

- G1 在 255/300 上等于 0.85，过；254/300 不过。
- G2 在 285/300 上等于 0.95，过。
- G4 在 0.75 上过；比 0.75 高 1 ulp 不过。
- G3、G5：计数差 16/300 且下界 > 0 时过；点估计 0.0533 但下界是 −0.013 时不过（`>` 不是 `>=`）。
- 计数差恰好 15 格、两边成功率分别是 255/300 和 240/300 时，`mean(M) − mean(D)` 是 `0.04999999999999993`，低于字面 0.05，下界仍大于 0，门不过。只在一边少 15 个成功时，差值是 `0.050000000000000044`，过。final 规模上只在一边少 45 个成功（45/900）也是这个略大于 0.05 的浮点，过。比较符没有用错；落在 0.05 正下方的是这种两边都有失败时的减法。两条脚本在这个点上一致。阶段 B 的 `judge_b` 也是 `mean(a) − mean(b)`。

dev（`--expect b2-dev`）与 `judge_b2.py`、已有的 `dev/verdict.json` 都逐位相同。`results.json` 的 SHA-256 是 `39e09dd7cd4e44a8c469131629637029e49648b51a0131bd3178caef8acbea5f`，`verdict.json` 是 `65d0dc5a6cedacce3eeaa032d2d9420acf8e4a0a6c664afcacbbb9024dd24b31`，和预登记里的前后缀一致。

dev 读数（不算证据）：G1 1.0227 过，G2 1.0370 过，G3 +0.04333 区间 [0.0, 0.0900] 配对 25 比 12 不过（下界就是 0，不是一个印成 0.000 的正数），G4 0.486 过，G5 +0.08000 区间 [0.0300, 0.130] 配对 43 比 19 过。与预登记 §5 的四舍五入一致。

**结论：通过。**

## 3. t11e2 的新代码

`git diff 9663544d a1651ebd -- t11e2.py` 是 37 行插入、9 行删除。hunk 只有：两个新命名空间和九个臂的常量、`STAGE_B` 扩进 `b2-dev`/`b2-final`、`--episodes-from` 的两个选项、setup 与命名空间表、生成回合之前的 b2 守卫、复现日志改成 `[refo[i] for i in idx]`。`run_full` / `run_struct` 的决策没有 hunk。旧的 `b-dev`、`b-final` 仍在 `STAGE_B` 里，原来的子集、记录和理想臂拒绝还在，条件只是从两个旧名字换成这四元组。

守卫在 `episodes = [setup(i) ...]`（1362 行）之前，1346–1361 行：臂必须来自白名单且不许重复；不许 `--subset`、`--feat`、`--audit`、`--trace-arms`、`--skip-repro`；`b2-final` 要九个臂齐、300 回合、种子字符串正好是 `0,1,2`，并且带 `--freeze`，由 `b2_freeze.check` 核对。`dirchk-b2-final` 只出现在 `episodes-from == b2-final` 的那一项。别的 `--episodes-from` 进不了这个命名空间。

`guard_check.txt` 的 11 个用例都在生成前报错，日志里没有 `[data]`。覆盖了：臂不齐、臂名不在名单、重复臂、`--skip-repro`、`--trace-arms`、`--audit`、诊断开关、final 不带冻结、回合数不对、种子不对、冻结文件不存在。没有覆盖、但代码在同一处拒绝的是 `--subset` 和 `--feat`。诊断开关实际先被 1320 行的「只能在 t11d2」拦住，到不了后面那句「阶段 B 不允许诊断开关」；两种走法都在生成之前停。

`--gdir` 和聚类判据的检查在 1377–1386 行，已经过了 `setup`。九个臂里有 `_gc`，缺 `--gdir` 会在回合生成之后才抛错。那时若 b2 守卫和冻结核对都已通过，生成的是登记的那 300 个 `dirchk-b2-final`，不是另一套回合。`run_b2.sh` 总会带 `--gdir t11g-b`。这不是一条改命名空间或改回合数的旁路。

复现日志（1564–1568 行）：`max(idx) < len(refo)` 时按回合号比；回合数大于 100，或 `--subset` 里有下标 ≥ 100，就跳过、不报错。`a43_static.py` 用同一条件对过：前 20 个、整段 100 个、子集 `[0,5,99]` 会比；101 个和含 100 的子集会跳过。

九个臂的记号（`a43_static.py`，只读 `diag_base` 和子串，没有跑回合）：

| 臂 | 走到哪 | 打开的分支 |
|---|---|---|
| oracle | `t10.run_episode("oracle")` | 上界，不进 `run_full` |
| struct90m | `run_struct`，lk、w 都是空 | 原样结构化参照 |
| struct90m_lk180_w15 | `run_struct`，L=180°，w=15° | 参照加同一档去看 |
| full | `run_full`，没有 `_g` | `VisualDetector`，T11d-2 的检测；没有 `_bc`、`_at`、`_lk` |
| full_gc | `run_full`，`_g` 且 `_gc` | `GDetector` + `TG3.raw_Gc`，投票聚类；没有修复记号 |
| D = full_bc_at30_lk180_w15 | `run_full`，没有 `_g` | T11d-2 的检测；`_bc`、`_at30`、`_lk180`、`_w15` |
| M | `run_full`，`_gc` | 投票聚类；再加 `_bc`、`_at30`、`_lk180`、`_w15` |
| M_shift | 同 M | 名字以 `_shift` 结尾，外观全换 |
| M_prior | 同 M | 名字以 `_prior` 结尾，动力学用手写规则 |

D 的 `diag_base` 是 `full`，M 的是 `full_gc`。九个名字都不含 `_tp`、`_ms`、`_km`、`_r7`、`_pl`、`_nn`、`_eq`、`_bk`、`_mp`、`_gp`、`_tt`、`_rs`、`_pm`、`_v`、`_vp`、`_kf`、`_s90`、`_sig`。

`smoke/results.json` 没有 oracle、struct90m、full_gc（冒烟只跑了新组合加 full）。跑了的臂：full 的 `look_frac` 是 0、没有 `bd`；D、M、M_shift、M_prior 都有 `bd.n_test`（120、119、153、120）并且 `look_frac` > 0；struct90m_lk180_w15 有转头、没有 `bd`。dev 的 `log.txt` 上，full 和 full_gc 的行没有「被挡检测」，D 和 M 有。

**结论：通过。** 旧臂的决策代码没有改。复现日志按 A42 的备注改成了按回合号比。

## 4. 冻结工具与运行脚本

`b2_freeze.code_manifest` 和 `check` 就是 `b_freeze` 的同名函数。`artifacts()` 先取阶段 B 的清单（主臂名不含 `_vp`，所以不加视觉柱子权重），再写入 `B-I2R2/judge_b2.py` 和 `B-I2R2/run_b2.sh`。`write` 在预算里没有 `cap_total_sec` 时抛错。

两个新进程各跑一次 `b2_freeze.py manifest`，组合 SHA 都是 `c317622f41129d5f3865faca1140de7d35b8be1f538f26d008aec23d50b6edbc`，55 个文件。先 `import mlx` 再调用 `code_manifest` 的两个进程（一个先导入 `t11e2`，一个只走 `b2_freeze`）得到同一个 SHA、同一份路径列表，产物里都有那两个新文件。

写冻结记录时 `b2_freeze.py` 是 `__main__`，t11e2 核对时 t11e2 是 `__main__` 并导入 `b2_freeze`。两边的清单都来自 `code_manifest()`：它自己导入 `t11e2` 和那个延迟模块，再按路径收集 `src/` 与 `reports/V9-DIRECTION-CHECK/` 下已经加载的 `.py`。`b2_freeze.py` 当 `__main__` 时靠 `__main__.__file__` 计入，当被导入时靠模块的 `__file__` 计入，是同一个路径。`b_freeze.py` 在 `b2_freeze` 导入时就加载。`write` 和 `check` 都在 `code_manifest` 之前导入 mlx；mlx 不在这两棵目录下。所以两套入口的文件集相同。`manifest` 子命令不先导入 mlx，这次测下来 SHA 也一样。

`run_b2.sh` 相对 `run_b.sh` 的 diff 只有：目录和脚本名、主臂必须是 `full_gc_bc_at30_lk180_w15`（去掉了 `_vp` 的 `--pdir`）、九个臂、`--episodes-from b2-final`、显式 `--seeds 0,1,2`、跑完再 `b2_freeze.py check`、然后 `judge_b2.py --expect b2-final`。不覆盖、Preview、超时连子进程一起停、锁忙等 30 秒重试，这几段没有改。

**结论：通过。**

## 5. 措辞

预登记把 R4、R7-b 的数字放在「只用来定设计，不算证据」下面，没有写成这次的登记结果。G3 的改比较臂写明是用户批准的改门。阶段 B 的 +0.040 仍写成已登记、不过，并写了不覆盖、不重读。结论模板写了「不说相机转速现实」。15°/步写成 150°/s，是 0.1 秒一步的换算，不是「转速现实」的结论。dev 的 G3 写成不过，并写了 final 上过不过事先说不准。

r0（`a1651ebd`）到 r1（`4b853827`）：标题和文首状态句从 r0 改成 r1；正文只填了 §5、§6、§7 的实测和状态。§8 仍是「待冻结时填写」。门、臂、回合、7200 秒和 18000 秒的上限都没有改。参数 v1 要求核对的就是 §5、§6、§7；任务正文里曾写到 §8，以 v1 为准，§8 也确实没改。

板上「阶段 B 重做细化」的门、用户决定和「不覆盖」与预登记一致。有一句过时：「两个都没用过」。dev 的 `dirchk-b2-dev` 已经跑过，final 还没有。预登记 §2 写的是「开稿时」没用过，冻结稿本身没有这句现时陈述。建议作者改板上那一句。不挡这次冻结。

**结论：通过。** 板上那一句请改，不作为冻结条件。

## 不改代码的备注

1. 计数差恰好 15/300、两边都有失败时，差值会落到 0.05 下面一档，门不过。见第 2 节。不建议为了这个去改已经和阶段 B 对齐的 `mean(a) − mean(b)`。
2. 缺 `--gdir` 的报错在 `setup` 之后。`run_b2.sh` 会带上 `--gdir`。若要和「所有检查都在生成之前」字面一致，可以把 `--gdir` 的要求挪到 1362 行之前。不挡冻结。
3. `guard_check.txt` 没有 `--subset` 和 `--feat` 两条。代码在 1349 行拒绝它们。
