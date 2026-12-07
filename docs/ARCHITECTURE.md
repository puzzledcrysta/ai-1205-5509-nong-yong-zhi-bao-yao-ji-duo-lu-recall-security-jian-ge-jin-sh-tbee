# 架构与核心设计 · pesticide_agri_recall

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）
- **核心机制**：联合病虫害词法 BM25、有效成分并查集别名规范化与作物气候区三路召回，经 PHI 安全间隔及禁限作物确定性规则门禁拦截后，执行 Welford Z-Score 校准、分位数/RRF 融合、稳定 Softmax 与 IPS 位置曝光纠偏，并通过 SQLite WAL 乐观锁与 `config_hash` 实现跨模块缓存失效与审计落盘。
- **业务场景**：合作社农资配药检索与合规拦截校验，确保高毒/禁限用及采收安全期不足药剂不进入推荐列表。

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| `pest_symptom_recall` | 中英混合切词与 Okapi BM25 病虫害/症状词法召回 | `src/pesticide_agri_recall/pest_symptom_recall/contracts.py` `src/pesticide_agri_recall/pest_symptom_recall/symptom_bm25.py` `src/pesticide_agri_recall/pest_symptom_recall/service.py` | `tests/test_pest_symptom_recall.py` |
| `active_chem_recall` | 有效成分/剂型别名并查集等价合并与化学三元组余弦召回 | `src/pesticide_agri_recall/active_chem_recall/contracts.py` `src/pesticide_agri_recall/active_chem_recall/chem_canonical.py` `src/pesticide_agri_recall/active_chem_recall/service.py` | `tests/test_active_chem_recall.py` |
| `crop_zone_recall` | 作物科属、气候邻域、省域准入与 PHI 安全余量匹配 | `src/pesticide_agri_recall/crop_zone_recall/contracts.py` `src/pesticide_agri_recall/crop_zone_recall/zone_matcher.py` `src/pesticide_agri_recall/crop_zone_recall/service.py` | `tests/test_crop_zone_recall.py` |
| `phi_ban_compliance` | PHI 安全间隔与禁限作物门禁、冲突仲裁及 SQLite WAL 乐观锁版本管理 | `src/pesticide_agri_recall/phi_ban_compliance/contracts.py` `src/pesticide_agri_recall/phi_ban_compliance/compliance_gate.py` `src/pesticide_agri_recall/phi_ban_compliance/service.py` | `tests/test_phi_ban_compliance.py` |
| `agro_rank_calibrator` | Welford Z-Score 校准、分位数/RRF 融合、稳定 Softmax 与哈希失效缓存 | `src/pesticide_agri_recall/agro_rank_calibrator/contracts.py` `src/pesticide_agri_recall/agro_rank_calibrator/calibrator_fusion.py` `src/pesticide_agri_recall/agro_rank_calibrator/service.py` | `tests/test_agro_rank_calibrator.py` |
| `spray_exposure_ips` | 历史曝光位置 IPS 逆倾向纠偏与空池/零正例指标安全守护 | `src/pesticide_agri_recall/spray_exposure_ips/contracts.py` `src/pesticide_agri_recall/spray_exposure_ips/ips_debiaser.py` `src/pesticide_agri_recall/spray_exposure_ips/service.py` | `tests/test_spray_exposure_ips.py` |
| `agro_recall_audit` | 拦截回执、渠道消融统计、SQLite WAL 审计落盘与原子 JSON 快照导出 | `src/pesticide_agri_recall/agro_recall_audit/contracts.py` `src/pesticide_agri_recall/agro_recall_audit/audit_reporter.py` `src/pesticide_agri_recall/agro_recall_audit/service.py` | `tests/test_agro_recall_audit.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | `phi_ban_compliance`：国标禁令、省域限用与 PHI 窗口规则同时命中同一药剂：按显式作用域优先级 `(scope_rank, -min_phi_days, rule_id)` 排序仲裁并输出冲突记录 | `src/pesticide_agri_recall/phi_ban_compliance/compliance_gate.py:31` | `tests/test_phi_ban_compliance.py::TestPhiBanCompliance::test_rule_precedence_order_invariance` |
| INV-02 | `active_chem_recall`：同一有效成分存在中英文、浓度与商品名别名（如阿维菌素1.8%EC / abamectin-18g/L）：并查集合并等价类并以核心分子字典序确定代表元，保证输入乱序结果一致 | `src/pesticide_agri_recall/active_chem_recall/chem_canonical.py:86` | `tests/test_active_chem_recall.py::TestActiveChemRecall::test_alias_order_invariance` |
| INV-03 | `phi_ban_compliance`：并发更新禁限名录时陈旧版本覆盖最新生效规则：SQLite WAL `BEGIN IMMEDIATE` 校验 `expected_version`，不匹配即回滚并抛出 `StaleCatalogVersionError` | `src/pesticide_agri_recall/phi_ban_compliance/service.py:52` | `tests/test_phi_ban_compliance.py::TestPhiBanCompliance::test_optimistic_lock_rejects_stale_edition` |
| INV-04 | `agro_rank_calibrator`：融合 logits 跨越 `±500` 极端区间：减去局部最大值 `max(scaled)` 并用 `math.fsum` 求和，与 60 位 Decimal 参考误差 `<1e-6` | `src/pesticide_agri_recall/agro_rank_calibrator/calibrator_fusion.py:72` | `tests/test_agro_rank_calibrator.py::TestAgroRankCalibrator::test_extreme_logits_softmax_parity` |
| INV-05 | `agro_rank_calibrator`：大常量偏置 `1e5 + delta` 与零方差同分通道：Welford 单趟在线归约并将 `eps` 置于 `sqrt(var + eps)` 内，零方差通道安全归零 | `src/pesticide_agri_recall/agro_rank_calibrator/calibrator_fusion.py:29` | `tests/test_agro_rank_calibrator.py::TestAgroRankCalibrator::test_welford_large_offset_and_zero_variance` |
| INV-06 | `spray_exposure_ips`：禁售拦截后候选池为空，或离线测试集正例数为零：显式返回 `EMPTY_POST_VETO` / `NO_RELEVANT_HITS` 并标记 `zero_div_guarded=True` | `src/pesticide_agri_recall/spray_exposure_ips/ips_debiaser.py:19` | `tests/test_spray_exposure_ips.py::TestSprayExposureIps::test_empty_post_veto_and_zero_relevant_metric_guard` |
| INV-07 | `spray_exposure_ips`：BM25 与余弦分数尺度悬殊及首屏高曝光位垄断尾部高质药剂：Welford Z-Score + 分位数/RRF 融合消弭量纲差异，结合截断 IPS 权重恢复尾部高质药剂排名 | `src/pesticide_agri_recall/spray_exposure_ips/ips_debiaser.py:67` | `tests/test_spray_exposure_ips.py::TestSprayExposureIps::test_ips_position_debiasing_lifts_tail_high_ctr_item` |
| INV-08 | `agro_rank_calibrator`：禁限名录版本更新后下游融合/IPS 仍命中旧缓存结果：上游 `config_hash` 变更时主动清空 `agro_rank_calibrator`、`spray_exposure_ips` 与 `agro_recall_audit` 缓存并重算 | `src/pesticide_agri_recall/agro_rank_calibrator/service.py:50` | `tests/test_agro_rank_calibrator.py::TestAgroRankCalibrator::test_config_hash_change_invalidates_cache` |
