# 系统设计文档 · 农用植保药剂多路召回与安全间隔禁售联动（`pesticide_agri_recall`）

## 1. 系统定位与架构概览

- **领域**：AI/ML - 搜索与推荐
- **核心机制**：联合病虫害词法 BM25、有效成分并查集别名规范化与作物气候区三路召回，经 PHI 安全间隔及禁限作物确定性规则门禁拦截后，执行 Welford Z-Score 校准、分位数/RRF 融合、稳定 Softmax 与 IPS 位置曝光纠偏，并通过 SQLite WAL 乐观锁与 `config_hash` 实现跨模块缓存失效与审计落盘。
- **使用场景**：合作社农资配药检索与合规拦截校验，确保高毒/禁限用及采收安全期不足药剂不进入推荐列表。
- **业务对象与输出**：对象：合作社病虫害用药检索词与作物安全间隔禁限名录；结果：多路校准合规植保药剂召回集与禁限用作物拦截单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| `pest_symptom_recall` | 中英混合切词与 Okapi BM25 病虫害/症状词法召回 | 模块门面 `service.py` | `src/pesticide_agri_recall/pest_symptom_recall/contracts.py` `src/pesticide_agri_recall/pest_symptom_recall/symptom_bm25.py` `src/pesticide_agri_recall/pest_symptom_recall/service.py` | `tests/test_pest_symptom_recall.py` |
| `active_chem_recall` | 有效成分/剂型别名并查集等价合并与化学三元组余弦召回 | 模块门面 `service.py` | `src/pesticide_agri_recall/active_chem_recall/contracts.py` `src/pesticide_agri_recall/active_chem_recall/chem_canonical.py` `src/pesticide_agri_recall/active_chem_recall/service.py` | `tests/test_active_chem_recall.py` |
| `crop_zone_recall` | 作物科属、气候邻域、省域准入与 PHI 安全余量匹配 | 模块门面 `service.py` | `src/pesticide_agri_recall/crop_zone_recall/contracts.py` `src/pesticide_agri_recall/crop_zone_recall/zone_matcher.py` `src/pesticide_agri_recall/crop_zone_recall/service.py` | `tests/test_crop_zone_recall.py` |
| `phi_ban_compliance` | PHI 安全间隔与禁限作物门禁、冲突仲裁及 SQLite WAL 乐观锁版本管理 | 模块门面 `service.py` | `src/pesticide_agri_recall/phi_ban_compliance/contracts.py` `src/pesticide_agri_recall/phi_ban_compliance/compliance_gate.py` `src/pesticide_agri_recall/phi_ban_compliance/service.py` | `tests/test_phi_ban_compliance.py` |
| `agro_rank_calibrator` | Welford Z-Score 校准、分位数/RRF 融合、稳定 Softmax 与哈希失效缓存 | 模块门面 `service.py` | `src/pesticide_agri_recall/agro_rank_calibrator/contracts.py` `src/pesticide_agri_recall/agro_rank_calibrator/calibrator_fusion.py` `src/pesticide_agri_recall/agro_rank_calibrator/service.py` | `tests/test_agro_rank_calibrator.py` |
| `spray_exposure_ips` | 历史曝光位置 IPS 逆倾向纠偏与空池/零正例指标安全守护 | 模块门面 `service.py` | `src/pesticide_agri_recall/spray_exposure_ips/contracts.py` `src/pesticide_agri_recall/spray_exposure_ips/ips_debiaser.py` `src/pesticide_agri_recall/spray_exposure_ips/service.py` | `tests/test_spray_exposure_ips.py` |
| `agro_recall_audit` | 拦截回执、渠道消融统计、SQLite WAL 审计落盘与原子 JSON 快照导出 | 模块门面 `service.py` | `src/pesticide_agri_recall/agro_recall_audit/contracts.py` `src/pesticide_agri_recall/agro_recall_audit/audit_reporter.py` `src/pesticide_agri_recall/agro_recall_audit/service.py` | `tests/test_agro_recall_audit.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 规则优先级冲突仲裁 (`phi_ban_compliance`) | 国标禁令、省域限用与 PHI 窗口规则同时命中同一药剂；常见误区：按遍历顺序覆盖，调换规则顺序导致主拦截码漂移 | 按显式作用域优先级 `(scope_rank, -min_phi_days, rule_id)` 排序仲裁并输出冲突记录 | `src/pesticide_agri_recall/phi_ban_compliance/compliance_gate.py:31` | `tests/test_phi_ban_compliance.py::TestPhiBanCompliance::test_rule_precedence_order_invariance` |
| 实体等价类归并一致性 (`active_chem_recall`) | 同一有效成分存在中英文、浓度与商品名别名（如阿维菌素1.8%EC / abamectin-18g/L）；常见误区：按写入顺序取先到别名为主键，乱序输入结果不同 | 并查集合并等价类并以核心分子字典序确定代表元，保证输入乱序结果一致 | `src/pesticide_agri_recall/active_chem_recall/chem_canonical.py:86` | `tests/test_active_chem_recall.py::TestActiveChemRecall::test_alias_order_invariance` |
| 并发更新乐观锁冲突拦截 (`phi_ban_compliance`) | 并发更新禁限名录时陈旧版本覆盖最新生效规则；常见误区：无版本校验直接 `UPDATE/INSERT`，引发规则回退丢失 | SQLite WAL `BEGIN IMMEDIATE` 校验 `expected_version`，不匹配即回滚并抛出 `StaleCatalogVersionError` | `src/pesticide_agri_recall/phi_ban_compliance/service.py:52` | `tests/test_phi_ban_compliance.py::TestPhiBanCompliance::test_optimistic_lock_rejects_stale_edition` |
| 极端得分数值溢出稳定性 (`agro_rank_calibrator`) | 融合 logits 跨越 `±500` 极端区间；常见误区：直接 `math.exp(x)` 触发上溢 `OverflowError` 或 `0/0` NaN | 减去局部最大值 `max(scaled)` 并用 `math.fsum` 求和，与 60 位 Decimal 参考误差 `<1e-6` | `src/pesticide_agri_recall/agro_rank_calibrator/calibrator_fusion.py:72` | `tests/test_agro_rank_calibrator.py::TestAgroRankCalibrator::test_extreme_logits_softmax_parity` |
| 单趟方差归约与零方差保护 (`agro_rank_calibrator`) | 大常量偏置 `1e5 + delta` 与零方差同分通道；常见误区：朴素 `E[x^2]-E[x]^2` 负方差开方 NaN 或常数方差除零 | Welford 单趟在线归约并将 `eps` 置于 `sqrt(var + eps)` 内，零方差通道安全归零 | `src/pesticide_agri_recall/agro_rank_calibrator/calibrator_fusion.py:29` | `tests/test_agro_rank_calibrator.py::TestAgroRankCalibrator::test_welford_large_offset_and_zero_variance` |
| 空集与零正样本安全评测 (`spray_exposure_ips`) | 禁售拦截后候选池为空，或离线测试集正例数为零；常见误区：计算 `DCG / IDCG` 或 MRR 时分母为零抛出 `ZeroDivisionError` | 显式返回 `EMPTY_POST_VETO` / `NO_RELEVANT_HITS` 并标记 `zero_div_guarded=True` | `src/pesticide_agri_recall/spray_exposure_ips/ips_debiaser.py:19` | `tests/test_spray_exposure_ips.py::TestSprayExposureIps::test_empty_post_veto_and_zero_relevant_metric_guard` |
| 多路异构分数融合与位置纠偏 (`spray_exposure_ips`) | BM25 与余弦分数尺度悬殊及首屏高曝光位垄断尾部高质药剂；常见误区：异构分数直接相加且忽略曝光位置偏置 | Welford Z-Score + 分位数/RRF 融合消弭量纲差异，结合截断 IPS 权重恢复尾部高质药剂排名 | `src/pesticide_agri_recall/spray_exposure_ips/ips_debiaser.py:67` | `tests/test_spray_exposure_ips.py::TestSprayExposureIps::test_ips_position_debiasing_lifts_tail_high_ctr_item` |
| 版本与参数变更缓存自动失效 (`agro_rank_calibrator`) | 禁限名录版本更新后下游融合/IPS 仍命中旧缓存结果；常见误区：缓存键未绑定规则配置哈希导致陈旧命中 | 上游 `config_hash` 变更时主动清空 `agro_rank_calibrator`、`spray_exposure_ips` 与 `agro_recall_audit` 缓存并重算 | `src/pesticide_agri_recall/agro_rank_calibrator/service.py:50` | `tests/test_agro_rank_calibrator.py::TestAgroRankCalibrator::test_config_hash_change_invalidates_cache` |

## 4. 核心不变式与一致性约束

- **版本与缓存一致性**：每次策略、词典、特征契约或权限配置发生发布或回滚，均生成确定性配置指纹并同步失效关联子系统缓存。
- **并发写原子性**：所有状态切换均在 SQLite WAL 事务内执行版本校验与原子落盘，过期提交直接拒绝并保留错误码。
- **数值与边界稳定性**：概率归一化、方差归约与空集指标计算均经过极端值保护，确保无 `NaN` / `Inf` 或除零异常。

## 5. 运行边界与非目标范围

- 本系统定位为单机离线自足的检索/推荐核心引擎（CLI + 标准库 HTTP 服务），不依赖外部消息队列、分布式向量库或第三方 Python 运行时包。
- 持久化状态默认写入本地 SQLite WAL 数据库与原子 JSON 快照文件；容器部署支持纯标准库跨架构（`arm64` / `amd64`）无网运行。
