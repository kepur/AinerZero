# ainerzero.V9.A42 执行报告
角色：executor；负责人：grok-q4n8；时间：2026-11-25
任务状态：reported；实验状态：completed
任务依据：Relay ainerzero.V9.A42 参数 v0；只读复核 83323c3f..7a3b0c72，不改判据和结果
输入身份：t11e2.py 与 7a3b0c72 一致；results 用 r4-confirm、r7-confirm、r7-smoke、r7b-smoke、r4-smoke-bc、r7-check、r7b-check、t11d2
修改文件：只新增 reports/V9-DIRECTION-CHECK/review/A42/；未改 t11e2.py、读数脚本和结果
实际执行：.venv/bin/python a42_rules.py；a42_recompute.py；r7_gaze_test.py；r7b_neck_test.py。未跑 t11e2 主程序，未调用 setup_episode / generate_episode，未碰 m0-worker.lock
验证结果：建议通过。作者检查 13/13、10/10；自写 68/68。R4、R7 确认与 R7/R7-b 冒烟选档与 reading.json 逐位相同。R7-b 确认还没有 results.json
产物：reports/V9-DIRECTION-CHECK/review/A42/REVIEW.md、recompute_metrics.json、evidence/
失败与限制：L<180 在停步且相机已偏离身体时，锥相对当前相机而不是身体；L=180 候选不受影响。r7-check 日志「struct90m 与 T11d-2 不同」是 20 对 100 的长度比较，前 20 个结局相同
交回统筹：建议通过。若以后并入 L<180，先改 fwd 的参考
