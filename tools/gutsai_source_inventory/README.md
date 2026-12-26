# 双库只读来源盘点

`inventory.py` 只接受**合成**或**脱敏**的 JSONL 导出文件，生成一份完整的域清单和规范化记录文件。它不接收 DSN、主机、密码、密钥或 SQL，不连接任何数据库，也不会写入业务库。

本工具用于上线前盘点旧增强版 Sub2API 2.30.2 与当前 Lite 的来源覆盖，范围包括：

- 用户、API 密钥归属、账号、分组、渠道、代理；
- 用量、充值订单、采购记录、模型价格、额度快照。

每个域都必须在首行显式声明为 `present`、`empty` 或 `not_available`。不允许用“没有导出文件”推断为空。`not_available` 会保留在清单中并使 `migration_ready=false`。

## 输入格式

首行必须是唯一的头对象：

```json
{"format":"gutsai-source-inventory-v1","classification":"synthetic","source":"lite","version":"<40位提交>","start":"2026-01-01T00:00:00Z","end":"2026-01-02T00:00:00Z","exported_at":"2026-01-02T00:00:00Z","domain_status":{"users":"present","api_keys":"empty","accounts":"present","groups":"present","channels":"present","proxies":"present","usage_logs":"present","payment_orders":"empty","procurement":"present","pricing":"present","quota_samples":"present"}}
```

后续每行是一个已脱敏的记录。只允许匿名 64 位十六进制引用、受限标签和定点数字；邮箱、IP、密码、Cookie、Authorization、原始密钥、原始 SQL 等字段会被拒绝。具体字段白名单见脚本中的 `DOMAIN_FIELDS`。

## 运行

```sh
python3 -IB tools/gutsai_source_inventory/inventory.py \
  --input /absolute/path/lite.inventory.jsonl \
  --out /absolute/path/inventory-lite
```

输出目录只会新建一次，包含：

- `inventory.json`：版本、窗口、各域计数、引用摘要、缺失域和只读边界；
- `records.jsonl`：完整规范化脱敏记录，按域和匿名编号排序。

即使所有输入验证通过，输出仍明确标记 `migration_ready=false`。真正迁移前还必须用独立清单完成双源连续性、金额/用量核对、隔离副本导入、幂等和回滚验收。
