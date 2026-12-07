# SPEC · 农用植保药剂多路召回与安全间隔禁售联动契约规范

## 1. 数据结构与类型契约

| 模块 | 核心输入结构 | 核心输出结构 | 关键不变量 |
|---|---|---|---|
| M1 `pest_symptom_recall` | `PestSkuDoc`, `PestRecallQuery` | `PestRecallResponse` (`SymptomHit`) | BM25 分数非负；空查询返回空元组 `hits=()` |
| M2 `active_chem_recall` | `ChemProfile`, `ChemAliasEdge`, `ChemRecallQuery` | `ChemRecallResult` (`ChemRecallHit`) | 别名等价类代表元选取与输入顺序无关（``） |
| M3 `crop_zone_recall` | `CropZoneProfile`, `CropZoneQuery` | `CropZoneResult` (`CropZoneHit`) | `phi_margin_days = days_to_harvest - phi_days` |
| M4 `phi_ban_compliance` | `ComplianceContext`, `ComplianceRule`, `SkuComplianceCandidate` | `ComplianceEvaluation` (`VetoDecision`, `RuleConflictReport`) | 规则仲裁优先级 `national < provincial < phi_window < registration`（``） |
| M5 `agro_rank_calibrator` | `ChannelScoreTable` | `CalibrationFusionResult` (`CalibratedCandidate`) | 融合概率和 $\sum p_i = 1 \pm 10^{-6}$；跨版本 `config_hash` 触发缓存清空 |
| M6 `spray_exposure_ips` | `CalibrationFusionResult`, `ExposureRecord` | `IpsDebiasResponse` (`MetricSummary`) | 空池返回 `EMPTY_POST_VETO`；无正样本返回 `NO_RELEVANT_HITS` |
| M7 `agro_recall_audit` | `ComplianceEvaluation`, `IpsDebiasResponse` | `AuditReceipt` (`ChannelAblationRow`) | `receipt_id` 由 `query_id + version_id + config_hash + approved_skus` 的 SHA-256 生成 |

## 2. 核心数学公式与数值容限

1. **Welford 单趟均值方差标准化（``）**：
   $$\mu_t = \mu_{t-1} + \frac{x_t - \mu_{t-1}}{t}, \quad M_{2,t} = M_{2,t-1} + (x_t - \mu_{t-1})(x_t - \mu_t), \quad \sigma = \sqrt{\max(0, M_{2,n}/n) + \varepsilon}$$
   其中 $\varepsilon = 10^{-12}$。当通道方差 $\le 0.5\varepsilon$ 时，全体 Z-Score 归零，杜绝除零与大偏置下的灾难性抵消。

2. **异构通道融合与稳定 Softmax（``, ``）**：
   $$\text{RRF}_i = \sum_{c} w_c \frac{1}{k_{\text{rrf}} + r_{c,i}}, \quad p_i = \frac{\exp((z_i - m)/T)}{\sum_j \exp((z_j - m)/T)}, \quad m = \max_j z_j$$
   相对 60 位 `Decimal` 参考实现的绝对误差上界：`atol < 1e-6`。

3. **IPS 位置曝光纠偏（``）**：
   $$e(s) = \max\left(e_{\min}, \min\left(1.0, s^{-\alpha}\right)\right), \quad w_{\text{IPS}}(s) = \frac{1}{e(s)}$$
   默认 $\alpha = 0.65$，$e_{\min} = 0.08$，防止尾部低曝光高质药剂权重爆炸或被头部位置垄断。

## 3. 版本传播与持久化约定

- SQLite WAL（`PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;`）管理 `chem_ban_editions`、`agro_veto_events`、`recall_audit_receipts` 三张表。
- 每次发布或回滚使用 `BEGIN IMMEDIATE` 校验 `expected_version`，冲突抛出 `StaleCatalogVersionError`（HTTP 409）。
- 规范化规则 JSON 的 SHA-256 摘要 `config_hash` 经 `phi_ban_compliance` 传播至 `agro_rank_calibrator`、`spray_exposure_ips` 与 `agro_recall_audit`，自动失效旧缓存。

## 4. 退化状态码表

- `OK`：存在合规候选且存在有效相关性标注或正常执行
- `EMPTY_POST_VETO`：经 PHI 与禁限作物拦截后无合规药剂留存
- `NO_RELEVANT_HITS`：候选列表非空但离线标注相关正例数为 0，指标安全置 `0.0` 并标记 `zero_div_guarded=true`
