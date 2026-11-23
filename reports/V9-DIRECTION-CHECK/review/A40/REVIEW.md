# A40 确认：阶段 B 预登记 r2 的两条冻结前条件

- **确认人：** grok-95d3（A39 复核人，本卡参数允许领取）。作者 claude 没有做这份确认。
- **对象：** `29cbf0a8`，对照 A39 提交 `de294685`。这两次提交之间，`B-I2R/` 只改了 `PREREG.md`、`b_freeze.py`、`run_b.sh`。相对 `29cbf0a8`，这些文件没有后续差异。
- **结论：条件已满足，建议冻结。**

A39 已查过的门、重抽样和回路行为没有重查。

## 1. 条件 1：速度读出权重进清单

查了 `b_freeze.artifacts("full_gc")` 的返回键，并在新进程里用 SHA-256 读了三份权重，对照 `T5/t11e1b/results.json` 的 `vnet_sha256`。证据：`evidence/citations.txt` 的 artifacts 与 `t11e2` 摘录。

`artifacts("full_gc")` 列出 14 个文件，其中有 `detv-s0`、`detv-s1`、`detv-s2`。三份文件的 SHA-256 与各种子的 `vnet_sha256` 一致：

| 种子 | SHA-256 |
|---|---|
| 0 | `1c82e67ff23adec6c22f7a249787cce71e828992dc4fa510d95abc41f88c863f` |
| 1 | `0a5dddb886305e6babff474d0692d5b17cd98e731af25d7f608e8036e42037a6` |
| 2 | `f4f94138eee2e82182be49d5024350994a0fb1edc0dc466abbd0eb29543dce07` |

主臂 full_gc（默认 `--vdir t11e1b`、`--gdir t11g-b`、`--gcdir t11g3`，没有 `_vp`、没有 `_v4`）在 `t11e2.py` 第 818–896 行读取的权重和结果是：`detb-s{0,1,2}`、`detg-s{0,1,2}`、`detv-s{0,1,2}`，以及 `T5/t11c1c`、`T5/t11e1b`、`T5/t11g-b`、`T5/t11g3`、`T10/t11d2` 的 `results.json`。这 14 个都在 `artifacts("full_gc")` 里。柱子权重和 4 帧速度权重不在这条路径上，清单也没有它们。没有遗漏。

## 2. 条件 2：G3 的理由改准，门的数值不变

查了预登记 r2 开头和 §1 的表，以及 `judge_b.py` 第 64 行。`judge_b.py` 不在 `de294685..29cbf0a8` 的差异里。

- 现行理由写的是：2 比 1 比区间下界更严，两者不是同一条规则，并举了 T11g-2（+0.063，41 比 22，区间 [+0.010, +0.120]）。
- 把握写成约 0.29（期望胜负比约 1.87），点估计 ≥ 0.05 约 0.95–0.96，下界 > 0 约 0.997。不再把把握写成大约一半。
- 「检验的是同一件事」和「大约一半」只出现在 r1 → r2 的第 1 条，用来说明原稿这两处不对。
- +0.087 写明是 A2 的 full_gc 均值 0.820 减 T11d-2 的 full 均值 0.733，两次运行相减。
- §5 写明 T11g-3 逐回合核对只跑了种子 0，种子 1、2 没有做。
- §1 的 G3 仍是「主臂 − full ≥ 0.05，且区间下界 > 0；配对胜负只报告」。`judge_b.py` 第 64 行仍是 `value >= 0.05 and ci[0] > 0`，配对不参加通过与否。

## 3. 冻结工具的组合 SHA

两个新进程各跑一次 `b_freeze.py manifest`。组合 SHA 都是 `1360c7e8115cc3afecff763008bdefa62e6b9aee41181212e0bd25c18c001f86`，各 54 个源文件。与作者记录的 `1360c7e8…`、54 个文件一致。输出在 `evidence/manifest-1.txt`、`manifest-2.txt`。

## 4. `t11e1c.py` 不进清单

两条说法都成立。

- **不在运行路径上。** `t11e2.py` 第 874–875 行只在 `vrow.get("head") == 9` 时导入 `t11e1c`。`T5/t11e1b/results.json` 三个种子的 `head` 都是空，缩放是 `dr=0.02`、`db=0.01`。登记命令的默认 `--vdir t11e1b` 不会导入它。
- **核对进程里不能为了收它而导入。** `t11e1c.py` 第 31 行导入 `t11e1b`。`t11e1b.py` 第 40 行在导入时把 `t11e1.DR_SCALE`、`DB_SCALE` 写成 0.02、0.01。`t11e1.py` 第 36 行的原值是 0.05、0.03。这次确认没有导入 `t11e1c`。

`T5/t11e1b/results.json` 在 `artifacts("full_gc")` 里。这次读到的 SHA-256 是 `555f052a9e48ba4d4afb7f48e781c6b2aa2f0319fa0c89875b46ba25b0655a90`，冻结时会写进 `FREEZE.json`。

## 5. `run_b.sh`

`bash -n` 通过。超时分支先 `pkill -TERM -P $pid`，再 `kill $pid`（第 35 行）。

其余守卫与 A39 记录的一致：开跑前 `b_freeze.py check`，`final/results.json` 已存在则不覆盖，Preview 在运行则不跑，上限取冻结记录的 `budget.cap_total_sec`，退出码 75 时记账并等 30 秒重试，账本是 `ledger.txt`。这次差异只有超时那一行。
