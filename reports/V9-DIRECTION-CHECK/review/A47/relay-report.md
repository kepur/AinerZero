# ainerzero.V9.A47 执行报告
角色：executor；负责人：grok-q7w4；时间：2026-11-30
任务状态：reported；实验状态：completed
任务依据：接力台 ainerzero.V9.A47，参数 v0；复核提交 1caeac51，冻结提交 7890991c。纯 CPU 独立复算，文件范围 review/A47/
输入身份：final/results.json SHA-256 7bba59e0845e0ffa09e4cb3b737914bb3b49ea82a5905575350991b30f91b8a0，与参数一致
修改文件：reports/V9-DIRECTION-CHECK/review/A47/（REVIEW.md、a47_recompute.py、stdout、citations、指标）
实际执行：.venv/bin/python reports/V9-DIRECTION-CHECK/review/A47/a47_recompute.py。另以子进程跑 c3_freeze.py check。未跑 t11e2 主程序，未调用 setup_episode / generate_episode，未训练
验证结果：预登记发生器下 verdict.json 逐位相同（VERDICT_DIFF_N 0），四条 pass 都是 true。自己的 Random(20261130) 最大端点差 0.002222222222222195。作者发生器 Random(20261129)×10000 的最大端点差 0.0011111111111111321，四位小数 0.0011。结论「有出入」：种子 1 的 MCV/MC 是 286/292=0.979452，三位 0.979，RESULT 写成 0.980；「点值更大」对有符号差值不成立。G4 点值只多 6 个成功，与作者一致。账本 10714s，盖子 179 条全开且接电。git diff 7890991c 1caeac51 对冻结五文件为空。c3_freeze check 输出「冻结一致」
产物：reports/V9-DIRECTION-CHECK/review/A47/REVIEW.md；evidence/recompute.stdout；evidence/citations.txt
失败与限制：look_frac / lag_frac / 位姿 / 速度误差只对 results.json 里各种子已汇总的数取平均。种子 0 与 T11d-2 的逐回合相同只核对了标记和日志，没有重跑抄写循环。小检查 G4 区间不在 reading.json
交回统筹：四条门可以按作者的判读接受。建议把 RESULT.md 各种子的 MCV/MC 改成 0.956、0.979、0.936；「点值更大」改成代价幅度更大或直接引用 −0.042 与 −0.030。不改门、不重跑
