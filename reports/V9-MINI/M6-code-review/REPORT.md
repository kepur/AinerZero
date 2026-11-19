# ainerzero.V9.A37 执行报告

角色：executor；负责人：grok-m4q8；时间：2026-11-19
任务状态：reported；实验状态：未执行（代码复核，没有训练、没有登记运行）
任务依据：AinerRelay ainerzero.V9.A37，参数 v1，复核提交 0eb00608；m 世界基准为 6400a136 的 world.py
输入身份：复算时 HEAD b65cd594（review_m6.out.txt）；写引用时 HEAD 0be0841b（evidence/citations.txt）。world.py、mapagent.py、run.py、test_world_h.py 相对 0eb00608 的 diff 为空。PLAN.md 相对该提交为 5 行（3 增 2 删）。MLX 0.32.2（项目 .venv）
修改文件：只新增 reports/V9-MINI/M6-code-review/。src/、tests/、已有报告未改。坏对照在 /tmp/m6-code-review-badctl 的 git archive 副本里，跑完后 src 与 tests 的 git diff 为空
实际执行：`.venv/bin/python reports/V9-MINI/M6-code-review/review_m6.py`；`.venv/bin/python -m pytest tests/v9/mini/test_world_h.py -q --tb=line`；`.venv/bin/python reports/V9-MINI/M6-code-review/badctl/run_badctl.py`。长命令经 `relay exec` 跑，前台，无 nohup
验证结果：见下文。pytest 8 passed in 5.75s，exit 0。三处指定坏对照 exit 1。没有碰 artifacts/locks/m0-worker.lock
产物：本目录 REPORT.md、review_m6.py、review_m6.out.txt、metrics_raw.json、指标.json、pytest.out.txt、baseline/world_6400a136.py、badctl/、evidence/citations.txt
失败与限制：没有重跑 M4/M5，没有打开冻结产物。生成耗时是这次进程里 make_layout 的墙钟，设计说明里的 0.07 秒是另一段文字
交回统筹：结论为可以进入登记规模的探索。必改项无。建议项见下，不改冻结参数、不追加运行

## 结论

可以进入登记规模的探索。

必改项：无。

建议项：

1. `test_h2_layouts_have_all_laws_and_no_traps` 把单向门个数写成必须等于 `cfg.gates`。这次 200 张里少放 1 张，种子 7100127，门数最小值 4，位姿强连通仍是 0 张失败。测试区间里 TEST_SEED 7950000 到 7950005 每一行都是 gates=6。少放是生成器写明允许的。建议断言改成不超过配置，并单独钉一张少放的种子。
2. 同一条测试不统计冰格。隔离副本里让 `_place_ice` 直接返回后，这条测试 1 passed in 2.09s，exit 0。
3. `_place_pads` 的注释写「不挨着传送门的出口」以及「出口落在跳板上会接着跳」。代码只把出口格本身排除在候选外。200 张里落在出口上的跳板是 0，挨着出口的跳板是 29。自写用例 `portal_to_pad_does_not_chain_jump` 落到出口上的跳板后停住，同一拍不再跳。
4. 跳板不检查中间格，因此可以跨过单向门。200 张里这种朝向有 19 个。种子 7100006 从 (16, 7) 朝东一步，落到 (19, 7)，中间门的类型是 17。强连通按真实 `step` 计算，这 200 张没有因此失败。建议在设计说明里写上这条组合，探索时单独计数。
5. `test_fold_type_gate_relative_to_heading` 点了未知、地板、跳板和一扇门的相对方向，并用最大类号等于 `RAY_CLASSES - 1` 收尾。墙、冰、传送门的类号要靠这次扫描才看到。8 类都有实例，`FOLD_MISSING []`。
6. `_place_portals` 在内层 200 次都 `continue` 之后，仍会放下最后一对。这次 200 张 h2 的最短曼哈顿距离是 8，不合格对数是 0，这条退路没有触发。

## 1. m 世界不变性

基准文件是 `git show 6400a136:src/ainerzero/v9/mini/world.py`，存在 `baseline/world_6400a136.py`。当前 `world.py` 用 `importlib` 与它对读。

种子来自脚本里的 `range(7_100_000, 7_100_050)` 与 `range(8_100_000, 8_100_050)`，游走 50 步（`W.walk(fresh, pa, 50, ...)`）。m2 另加测试钉住的 7900003 与 8104017。

```
M_WORLD m1 seeds=100 walk_steps=50 train=7100000..7100049 hold=8100000..8100049 grid_bad=0 portal_bad=0 pose_bad=0 walk_bad=0 view_bad=0 obs_vector_identical=0 cache_bad=0 writable_hits=0
M_WORLD m2 seeds=102 walk_steps=50 train=7100000..7100049 hold=8100000..8100049 grid_bad=0 portal_bad=0 pose_bad=0 walk_bad=0 view_bad=0 obs_vector_identical=0 cache_bad=0 writable_hits=0
```

PIN 各行的旧模块哈希、新模块哈希和测试常量相同，并等于测试里的常量：m1/7100000 为 2cd62a59d9c908c7，m1/8100000 为 fdd8f9be022f0441，m2/7900003 为 ad9fe131b6e5ede0，m2/8104017 为 26554435c76fcc1b。

输出里没有 `GRID_DIFF`、`WALK_DIFF`、`POSE_DIFF`。`grep -c` 对 `SC_FAIL|GRID_DIFF|WALK_DIFF|CACHE_DIFF|SC_DISAGREE` 的结果是 0。

m 世界上确实变了的是学生输入的宽度：

```
N_TYPES_OLD 13 N_TYPES_NEW 18
RAY_CLASSES_OLD 5 RAY_CLASSES_NEW 8
OBS_DIM_M_OLD 329 OBS_DIM_M_NEW 454
```

视野格子逐格相同（`view_bad=0`）。观察向量没有一张与旧代码相同（`obs_vector_identical=0`），因为 one-hot 宽度从 13 类变成 18 类，射线从 5 类变成 8 类。布局和 50 步游走与冻结前的动力学一致，所以 M4/M5 已经写下的结果仍对应该当时的代码。用现在这份 world.py 重放学生输入，向量长度与当时不同。这次没有重训，也没有改那些冻结文件。

`make_layout` 的缓存在这些种子上 `cache_bad=0`。对只读网格赋值没有成功（`writable_hits=0`）。

## 2. 新规律的语义

对照 PLAN §13.1：踩上跳板后再沿朝向跳 2 格，落点必须是普通地板，中间可以是墙；位移记 3；解析先验只走 1 格。单向门只允许与门类型相符的朝向进入。`step` 的规律循环是 `for _ in range(layout.cfg.size)`（world.py:351）。

24 条自写用例全部 `ok=1`，`SEMANTIC_FAIL 0 of 24`。原始行在 review_m6.out.txt。要点：

- 朝东踩上跳板落到 (4, 3, 1)，`forward_outcome` 为 3。解析先验落到 (2, 3, 1)。
- 中间格是墙时仍落到 (4, 3, 1)。朝北跨过中间墙落到 (3, 2, 0)。
- 落点是墙、冰、传送门、另一块跳板或单向门时，停在跳板上 (2, 3, 1)。
- 已经站在跳板上再前进，走到下一格 (3, 3, 1)，不再跳。
- 冰面滑上跳板后继续跳，落到 (5, 3, 1)。
- 传送到一块跳板上时停在 (4, 3, 1)，同一拍不连跳。
- 朝东的跳板可以跨过只许朝西的门，落到 (4, 3, 1)。从门前走进去则停在 (2, 3, 1)。
- 只许朝南的门：朝南进入 (3, 3, 2)，朝北停在 (3, 4, 0)，朝东横向停在 (2, 3, 1)，逆向的 `forward_outcome` 为 0。
- 朝北滑向逆向门，停在最后一格冰 (3, 3, 0)。同一段冰滑向顺向门，停在门上 (3, 2, 0)。
- 指向自己的传送门在一次 `step` 内返回 (2, 3, 1)。一整行冰滑到远端 (5, 3, 1) 后停下。

## 3. 生成器

h2 配置来自 `WORLDS`：rooms 5、ice_rooms 4、portals 4、pads 6、gates 6，边长 31。种子 `range(7_100_000, 7_100_200)`，输出 `H2_SEEDS 200`。

```
H2_SC_BAD 0 H2_SC_DISAGREE 0 H2_ROOM_DISAGREE 0 H2_GEOM_BAD 0
H2_PADS min=6 max=6 sum=1200
H2_GATES min=4 max=6 sum=1198 fewer=1 fewer_seeds=[7100127]
H2_PORTALS min=4 max=4 sum=800
H2_TIME n=200 sum=32.8407 mean=0.1642 min=0.0519 p50=0.1207 max=1.0429
H2_CACHE_BAD 0 H2_READONLY_REJECTED 1
H2_MANHATTAN_BAD 0 H2_MIN_MANHATTAN 8
```

200 张的位姿强连通都成立。新旧写法在这 200 张上一致。`range(7_950_200, 7_950_250)` 的每个种子各造 4 张不经连通检查的随机门，参考写法判出 `rej_false=200`、`rej_true=0`，新旧仍一致。`range(7_100_000, 7_100_050)` 的 m2 是 `m2_disagree=0`。合计 `SC_COMPARE_TOTAL 450`。

`_rooms_strongly_connected` 与逐点可达的暴力写法，在输出里每一行 `ROOMS` 上都是 `ok=1`（two_by_two_open、cut_off_room3、one_way_cycle、one_way_no_return、east_gate_is_a_to_b）。200 张生成图的门洞边再比一次，`H2_ROOM_DISAGREE 0`。

门洞几何 `H2_GEOM_BAD 0`。竖墙门的西邻房间号等于 a、东邻等于 b，方向只取东或西；横墙门的北邻等于 a、南邻等于 b，方向只取北或南。这与 world.py:309 和 world.py:312 的房间号一致。朝东或朝南进门时 state 为 1，表示只能从 a 到 b（world.py:323）。生成图上门格两个横向邻居都是墙：`gate_lateral_not_wall 0`。

缓存：同一键第二次 `make_layout` 与 `_make_layout` 的网格和传送门相同，`H2_CACHE_BAD 0`。第一张缓存网格拒绝写入，`H2_READONLY_REJECTED 1`。

规律挨在一起的计数（200 张上的格子或朝向次数）：

```
ADJ pad_touch_exit 29
ADJ pad_on_exit 0
ADJ pad_touch_ice 99
ADJ pad_touch_portal 20
ADJ pad_jump_over_gate 19
ADJ gate_touch_ice 69
ADJ gate_touch_portal 27
ADJ gate_touch_pad 19
ADJ gate_lateral_not_wall 0
```

这些叠放会改变一步的落点，见第 2 节的冰上跳板、传送不连跳、滑行撞门和跨门跳跃。`step` 有 `cfg.size` 次上界，自写的冰行和自环传送都返回了。生成器在放门前后都做位姿强连通，200 张 `H2_SC_BAD 0`。叠放留在学习问题里，代码这边有确定结果，也没有留下走不通的图。

## 4. 射线折叠

`fold_type` 扫过 `N_TYPES_NEW 18` 所覆盖的类型以及 -1，四个朝向。`FOLD_CLASSES [0, 1, 2, 3, 4, 5, 6, 7]`，`FOLD_MISSING []`。类 0 是未知，1 是墙和越界，2 是冰，3 是传送门，4 是地板颜色，5 是跳板，6 是与朝向一致的门，7 是其余门。

地图智能体的 `Frame.table` 与 `world.ray` 逐格逐朝向比较。官方测试用的是种子 7950000；这里另取 7950100、7950101、8200000、7100200。这几行都是 `cells=3844`、`mismatch=0`。把 (4, 4) 改成未知后再比，`unknown_mismatch=0`。h1 种子 7950100 也是 `mismatch=0`。

## 5. 测试是否恒真

实盘 `tests/v9/mini/test_world_h.py`：`8 passed in 5.75s`，exit 0（pytest.out.txt）。

逐条看过：m 世界哈希能被 6400a136 的模块复现，见第 1 节的 PIN 行。跳板、单向门、解析步和快/慢强连通都有具体坐标或双实现对照。折叠测试的覆盖缺口写在建议 5。h2 计数测试的门数等号和冰带缺口写在建议 1、2。

坏对照用 `git archive 0eb00608` 导出到 /tmp，`PYTHONPATH` 指向副本的 src。导入到的文件分别是三个副本里的 world.py。实盘 diff 为空（badctl/run_badctl.out.txt 的 `REAL_TREE_DIFF` 两行之间没有内容）。

| 副本 | 改动 | 测试 | 结果 |
|---|---|---|---|
| pad1 | 跳板从再跳 2 格改成 1 格 | test_pad_jumps | exit 1，得到 (3, 3, 1)，断言要 (4, 3, 1) |
| gate2 | `can_enter` 在可走时直接返回 True | test_gate | exit 1，朝西走进了门 (3, 3, 3)，断言要停在 (4, 3, 3) |
| fewer | 跳板抽样个数改成 0 | test_h2 | exit 1，`np.int64(0) == 6` |
| noice | `_place_ice` 开头返回 | test_h2 | exit 0，1 passed in 2.09s |

前三行是任务要求的坏对照，相应测试都会失败。第四行说明少放冰带目前不会让这条测试失败。

## 6. run.py

`--help` 印出的选项是 `--preset {medium,quick,full,hquick,hmedium}` 和 `--world {m1,m2,h1,h2}`。

注意力窗口的默认值是 600。medium、quick、full 的预设里没有 `attn_window`，套用后窗口仍是 600。hquick 与 hmedium 有这个键，窗口变成 1000。对应源码是 run.py:171 的 `if "attn_window" in preset`。h 预设同时把前缀写成 800、游走地平线写成 300；m 预设的前缀是 400、地平线是 200。

留出图重叠检查不看世界名字。默认留出起点 7900000 时，medium、hmedium、hquick 的区间都不重叠，输出里 `overlap=0`。把留出起点改成训练起点 7100000 后，hmedium 与 medium 都是 `overlap=1`。这两次调用了 `run.main`，都在抢锁之前 `SystemExit`，信息是「留出图种子 [7100000, 7100048) 与训练图种子 [7100000, 7100200) 重叠」。不重叠的组合没有调用 `main`，避免进入持锁路径。

## 交回

登记规模的探索可以按现有 h 预设往下排。上面六条建议可以跟探索并行改测试和注释，不必挡住第一轮。参数 v1 没有改。
