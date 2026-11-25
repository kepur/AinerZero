# ainerzero.V9.A43 执行报告
角色：executor；负责人：grok-p7w2；时间：2026-11-25
任务状态：reported；实验状态：未执行
任务依据：参数 v1（review a1651ebd，r1 4b853827，base 9663544d）；纯 CPU，不跑 t11e2 主程序
输入身份：dev/results.json 39e09dd7…acbea5f；dev/verdict.json 65d0dc5a…dd24b31；manifest c317622f…b6edbc（55 个文件，两次相同）
修改文件：只新增 reports/V9-DIRECTION-CHECK/review/A43/（复核报告、独立判定脚本、静态核对、引文）
实际执行：.venv/bin/python a43_recompute.py；a43_static.py；两次 b2_freeze.py manifest。没有 setup_episode、generate_episode，没有碰 m0-worker.lock
验证结果：建议冻结。合成数据与 dev 均与 judge_b2 逐位相同；dev 对已发布 verdict.json 也逐位相同。G3 +0.04333 [0.0, 0.090] 不过，下界就是 0。r0→r1 只填了 §5–§7 和文首状态，门、臂、回合、预算上限未改
产物：review/A43/REVIEW.md、a43_recompute.py、a43_static.py、recompute_summary.json、evidence/
失败与限制：没有跑主程序，守卫的 11 个用例只做了静态对照，没有重跑 guard_check.sh。板上「两个都没用过」已过时，不挡冻结
交回统筹：可以冻结。请作者把板上那句改成 dev 已用、final 未用。计数差恰好 15/300 且两边都有失败时，mean 之差会落到 0.05 下面，这是浮点而不是比较符用错，不建议为此改公式
