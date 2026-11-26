# ainerzero.V9.A45 执行报告
角色：executor；负责人：grok-q8n4；时间：2026-11-26
任务状态：reported；实验状态：completed
任务依据：接力台 ainerzero.V9.A45，参数 v0；复核提交 8c77ac3a，冻结提交 2cbd0389。纯 CPU 独立复算，文件范围 review/A45/
输入身份：final/results.json SHA-256 453870efbcef88f60736f526755f500ffcf6d3277d74c1910e4d0c2e4ce4ee24，与参数一致
修改文件：reports/V9-DIRECTION-CHECK/review/A45/（REVIEW.md、a45_recompute.py、stdout、citations、指标）
实际执行：.venv/bin/python reports/V9-DIRECTION-CHECK/review/A45/a45_recompute.py。未跑 t11e2，未调用 setup_episode / generate_episode，未训练
验证结果：预登记发生器下 verdict.json 逐位相同，五条 pass 都是 true。自己的 Random(20261126) 区间宽度差最大 0.0022222222222221255。结论「有出入」：种子 1 前七臂日志去掉墙钟后逐字相同，整行不相同（主臂 5314.4s 对 453.4s）。种子 0 结局完全相同。账本 10992s，盖子 184 条全开且接电。git diff 2cbd0389 8c77ac3a 对 FREEZE.json、PREREG.md、run_b2.sh 为空
产物：reports/V9-DIRECTION-CHECK/review/A45/REVIEW.md；evidence/recompute.stdout；evidence/citations.txt
失败与限制：look_frac / lag_frac 只对 results.json 里各种子已汇总的数取平均。中止运行没有 verdict.json，符合 ABORT
交回统筹：门可以按作者的判读接受。建议把 RESULT.md 那句「逐字相同」收成「去掉行末墙钟后读数逐字相同」。不改门、不重跑
