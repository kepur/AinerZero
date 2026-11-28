# ainerzero.V9.A46 执行报告
角色：executor；负责人：grok-v7q2；时间：2026-11-28
任务状态：reported；实验状态：未执行
任务依据：参数 v0；review_commit 175b174c，base 2cbd0389；只读复核，不改判据和结果
输入身份：代码清单 290bbebf3b805bcff3770bc63a03e743d8844e19b536d54f80046df0691d520b，55 个文件；探索 results 以 e7297491bae9d519 开头
修改文件：只新增 reports/V9-DIRECTION-CHECK/review/A46/（REVIEW.md、复算脚本、静态脚本、evidence、metrics.json）
实际执行：.venv/bin/python a46_recompute.py、a46_static.py、c3_freeze.py manifest（两进程）、c3_freeze.py artifacts、C3R/boundary_check.py；未跑 t11e2 主程序，未生成回合
验证结果：独立复算与 judge_c3 逐位差 0；探索读数与 reading.json 差 ≤ 1e-9；防呆 9/9 非零退出；边界核对 104 种都对；静态测试无失败项；两次 manifest SHA 相同
产物：reports/V9-DIRECTION-CHECK/review/A46/REVIEW.md；metrics.json；evidence/
失败与限制：未跑 final，未写 FREEZE.json。种子不在 0–2 时 judge 先 KeyError，退出码 1。守卫 20 例之外的开关只做了静态对照，没有再跑主程序
交回统筹：结论有条件。冻结前把 PREREG 第 93–94 行两条结构化参照从 5 米改成 7 米。四条门、臂、回合、预算、G4 门槛不用改。改预登记不改变 55 文件的代码清单 SHA。
