> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# pesticide_agri_recall

农用植保药剂多路召回与安全间隔禁售联动引擎（Python 3.11 纯标准库）。

## 领域定位与核心机制

- **所属方向**：`AI/ML - 搜索与推荐`（多路召回与履约禁售联动）
- **输入对象**：合作社病虫害用药检索词、作物/气候区/省域上下文、待采收天数及安全间隔禁限名录
- **输出产物**：多路校准融合后的合规植保药剂召回单、禁限用作物拦截凭证与 SQLite WAL 审计回执
- **技术栈**：Python 3.11 标准库（`sqlite3` WAL、`http.server.ThreadingHTTPServer`、`argparse`、`math`、`decimal`、`hashlib`、`unittest`），零第三方依赖

## 模块架构

- `pest_symptom_recall` (`M1`)：中英文混合切词与 Okapi BM25 病虫害/症状词法召回通道
- `active_chem_recall` (`M2`)：有效成分/剂型别名并查集规范化（``）与化学结构字符三元组余弦召回
- `crop_zone_recall` (`M3`)：作物科属、气候区邻域、省域准入与安全间隔余量匹配通道
- `phi_ban_compliance` (`M4`)：安全间隔期（PHI）与禁限作物硬拦截门禁，确定性规则优先级仲裁（``）与 SQLite WAL 乐观锁版本更新（``）
- `agro_rank_calibrator` (`M5`)：Welford 单趟 Z-Score 标准化（``）、分位数/RRF 异构分数融合（``）、数值稳定 Softmax（``）与基于 `config_hash` 的缓存失效（``）
- `spray_exposure_ips` (`M6`)：历史曝光槽位 IPS 逆倾向纠偏（``）与空候选池/零相关指标除零保护（``）
- `agro_recall_audit` (`M7`)：审计回执拼装、分路消融统计、SQLite WAL 落盘与原子 JSON 快照导出

## 快速运行

```bash
# 运行标准单元测试
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行合作社查询演示
PYTHONPATH=src python3 -m pesticide_agri_recall.cli demo

# 运行脏分布与合规边界退化自检
PYTHONPATH=src python3 -m pesticide_agri_recall.cli degraded

# 启动标准库 HTTP API 服务（默认端口 8000，Compose 映射 18509）
PYTHONPATH=src python3 -m pesticide_agri_recall.server
```

## HTTP API 路由

- `GET /healthz`：健康检查与当前生效禁限词典版本
- `GET /routes`：列出全部可用 JSON API 路由
- `POST /api/v1/recall/query`：执行三路召回、合规拦截、校准融合、IPS 纠偏与审计落盘
- `GET /api/v1/bans/current`：查询当前 SQLite WAL 生效的禁限名录版本
- `POST /api/v1/bans/publish`：基于 `expected_version` 乐观锁发布新禁限版本
- `POST /api/v1/bans/rollback`：回滚至历史禁限版本
- `POST /api/v1/compliance/screen`：对候选 SKU 列表执行独立合规拦截筛查
- `GET /api/v1/audit/receipts`：读取近期审计回执列表
