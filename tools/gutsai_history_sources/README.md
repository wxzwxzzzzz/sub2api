# 双来源历史消耗离线映射

把旧增强版和 Lite 的两份**已匿名化白名单投影**映射成 [dual-history-v1](../gutsai_migration/DUAL_HISTORY.md) 的两份 JSONL。仅处理本机普通文件，依赖 Python 3.10+ 标准库和同仓 `tools/gutsai_migration/dual_history.py`。使用全新的内存 SQLite 调用 v1 校验器。无业务库连接、备份读取、凭据处理、网络请求、账务写入或部署动作。

输入必须在上游完成匿名替换。请勿提供源表导出、客户资料、真实标识、授权、原始日志或支付凭证。调用者须独立证明代号、事件身份、版本、覆盖范围和清单的来源。数字和摘要的格式检查无法证明内容已经匿名。New API 独占客户与钱包，历史订单只供交叉核对。

## 运行合成示例

从仓库根目录执行。输出使用可信的本地私有临时目录，使用物理路径。下列全 `a` 版本号及两个补充文件摘要仅用于随附合成样本。省略 `--out` 可只做核验。不要将任何生成物提交到源码库。

```sh
s=tools/gutsai_history_sources
v=tools/gutsai_migration
m="$v/fixtures/dual/manifest.json"
dest="$(cd "$(mktemp -d)" && pwd -P)"
rev=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
start=2024-01-01T00:00:00Z
end=2024-01-05T00:00:00Z
python3 -IB "$s/map_sources.py" \
  --legacy "$s/fixtures/legacy.source.jsonl" --lite "$s/fixtures/lite.source.jsonl" \
  --manifest "$m" --lite-revision "$rev" --start "$start" --end "$end" \
  --legacy-details-sha256 d63f19462833da6bbc1826f75c2a55079f73df48626faf9d63ae1e97f8cd6a80 \
  --lite-details-sha256 4970b20af2e52494d7df050ff6e730fd0315610ef613ed5255f05180056bb7c1 \
  --out "$dest/pair"
python3 -IB "$v/dual_history.py" build \
  --legacy "$dest/pair/legacy.jsonl" --lite "$dest/pair/lite.jsonl" \
  --manifest "$m" --lite-revision "$rev" --start "$start" --end "$end" \
  --archive "$dest/example.sqlite"
python3 -IB "$v/dual_history.py" verify --manifest "$m" --archive "$dest/example.sqlite"
python3 -IB "$v/dual_history.py" query --manifest "$m" --archive "$dest/example.sqlite" \
  --kind usage --source lite --old-id 9
python3 -IB -m unittest discover -v -s "$s" -p 'test_*.py'
```

样本应保留旧版 2 条用量、2 条历史订单，以及 Lite 3 条用量、1 条历史订单。两份主文件与 v1 既有合成样本应逐字节一致。清单独立指定一对用量和一对订单关联。输出保留所有 8 条来源事实，v1 按证明展示 4 条用量和 2 条订单。按来源查询 Lite 的用量 9 可追溯至旧版用量 1。没有订单时也可用仅含用量及维度的独立清单。

## 输入契约

使用 [旧版样本](fixtures/legacy.source.jsonl) 和 [Lite 样本](fixtures/lite.source.jsonl) 所示字段。UTF-8 JSONL 每行一个对象，含换行最多 8192 字节。首行必须是精确六字段的元信息，`format="history-source-v1"`、`source="legacy"|"lite"`、`classification="synthetic"|"redacted"`、`version`、`start`、`end`。按 v1 匹配旧版 2.30.2 或指定的完整 Lite 提交、分类及各源 UTC 左闭右开区间。命令行总区间与 Lite 版本从独立依据提供。

其余每行都有 `source,table,id`，编号是预先分配的匿名替代整数，范围 1 到 2⁶³−1。以下各行按源表列名选取，所有列必须出现，允许为 null 的列亦须显式给出。拒绝多余字段、重复 JSON 键、非白名单表和任意文本。缺列时返回固定来源、行号和缺失的白名单字段名，错误不回显文件路径、原值或未知字段名。

| 匿名输入表 | 额外字段 | 主文件映射 |
|---|---|---|
| `users,accounts,groups,channels` | `ref` | 分别为 `subject,account,group,channel`。只允许匿名编号和关联代号 |
| `api_keys` | `ref,user_id` | `key_ref`，按 `subject_id` 校验所有权。不能输入任何密钥值 |
| `usage_logs` | `user_id,api_key_id,account_id,group_id,channel_id,model_ref,event_key,created_at`，四桶 `input_tokens,output_tokens,cache_read_tokens,cache_creation_tokens`，`total_cost,actual_cost`，以及下表补充列 | `usage`，`id → old_id`，`user_id → subject_id`，`api_key_id → key_ref_id`，其余维度分别引用同源同类型编号。各金额转成 `*_e10`，四桶原样保留 |
| `payment_orders`，可无此类记录 | `user_id,event_key,created_at,status,payment_currency,amount,pay_amount,bonus_amount,refund_amount` | `payment`，状态按 v1 枚举，支付币种仅接受有独立证据的 CNY/USD，金额分别转成 `*_e2`。赠送已含于额度。禁止合计额度与实付，禁止自动推断币种或混入 Lite 采购订单 |

- `ref,model_ref,event_key` 是外部提供的非全零、64 位小写十六进制匿名代号。`model_ref` 对应 `usage_logs.model` 的匿名替代。`event_key` 必须跨源同义且有独立业务事件证据。`payment_currency` 是上游核实后投影的支付币种。以上不要求源表有同名物理列。映射器不根据旧 ID、请求号、时间、金额、模型或 token 数生成关联。
- 历史 `group_id` 和 `channel_id` 可为空，v1 要求明确的事件时关联。缺失即拒绝，禁止用当前成员关系、默认分组或零填补。Lite 调度渠道由组和网关键构成，不能拿组 ID 填定价渠道 `channel_id`。匿名代号即使跨来源相同，也必须各自有来源记录。
- `created_at` 为带 `T` 及 `Z` 或显式数字偏移的时间，最多六位小数。以原用量和订单创建时刻转 UTC，整秒不带小数，其余保留六位。订单快照不代表支付或退款发生日。版本与覆盖区间使用 v1 UTC 格式。
- 所有金额、倍率使用无符号定点**字符串**，整数部分除 0 外不得有前导零。按原列精度转换为整数，拒绝 JSON 浮点、科学计数法、负数、超长小数及溢出。用量费用 DECIMAL(20,10)，订单金额 DECIMAL(20,2)，倍率 DECIMAL(10,4)。不折算、不重定价。计数和毫秒数为 0 到 2³¹−1 的 JSON 整数，布尔值不能替代整数。

## 独立补充文件

`legacy.details.jsonl` 和 `lite.details.jsonl` 每条用量对应一行。用 `source,old_id,event_key` 回查主文件。补充文件不交给 v1 作为第三个来源，不能再次计入总量。

| 用量源字段 | 补充文件规则 |
|---|---|
| `cache_creation_5m_tokens,cache_creation_1h_tokens,cache_creation_30m_tokens,cache_creation_12h_tokens` | 保留各时长明细，不回填或叠加到写总量 |
| `image_input_tokens,image_output_tokens,image_count,video_count,video_duration_seconds,duration_ms,first_token_ms` | 原计数。`image_count,video_duration_seconds,duration_ms,first_token_ms` 可为 null |
| `input_cost,output_cost,cache_read_cost,cache_creation_cost,image_input_cost,image_output_cost,account_stats_cost` | 后缀 `_e10`，`account_stats_cost` 可为 null |
| `rate_multiplier,account_rate_multiplier` | 后缀 `_e4`，账号倍率可为 null。未知与显式零分开 |
| `request_type,billing_type,billing_mode` | 依次仅接受整数 0–5、整数 0–1、null 或空串或 `token/per_request/image/video` |
| `stream,openai_ws_mode,cache_ttl_overridden,long_context_billing_applied,native_compaction_v2` | 只接受布尔值 |
| 仅旧版 `queue_wait_ms,sla_excluded` | 前者可为 null，后者必须是布尔值 |
| 仅 Lite `cache_creation_reported` | 写桶为零时 true 为报告零，false 为未报告，null 为历史未知。正数与 false 冲突则拒绝。旧版不得伪造此列 |

## 核验与边界

1. 必须另备 v1 独立清单，包含两源版本、窗口、五类维度数量、逐 UTC 日原始合计（含空日）、主 JSONL 原始字节 SHA-256、经独立复核的 `links` 及 `canonical_days`。从同一批准水位独立核算，禁止由本次输出反向生成验收预期。主文件按输入行序去掉首行，键按字典序排列，紧凑 JSON，每行含 LF。清单摘要必须与这种序列化完全匹配。
2. 每源必须至少有一条用量。先在私有暂存区映射，再由 v1 对两份主文件整体核验。缺源、键归属错误、未映射、时间断档、同源重复、跨源缺关联或事实冲突均阻断。没有自动去重或自动生成清单。源清单无法单靠本工具证明实际系统没有漏采。
3. v1 清单不含补充字段。可同时传两个独立核算的补充文件 SHA-256，单边传入或摘要不符则拒绝。补充文件与主文件使用相同的序列化方式。未提供时 `details_pinned=false`，仅报告本次摘要，补充历史仍待独立核验。即使已提供，也需另核空窗、三态覆盖、载荷来源与批次完整性。
4. 输入只允许本地普通 `.jsonl` 和清单 `.json`，使用物理路径，拒绝符号链接。指定 `--out` 时要求新目录与支持硬链接的本地文件系统。成功返回后才能消费四个文件，不覆盖已有目录。退出码 0 表示核验或导出成功，1 表示契约拒绝，2 表示读写等异常。始终返回 `history_only=true,migration_ready=false`。核验器使用内存保存两份主投影，未做大规模容量验证。
5. 本映射不承接原始授权、用户资料、钱包、订阅、账务去重记录、运行状态、代理、各级汇总与额度采样、采购库存、行情、供应商结算或运维历史。用量不保留请求/会话/网络标识、模型转换链与上游响应、服务档位、复合排队明细、原生价格快照、媒体尺寸与分辨率等。可核所选原值及合计，无法还原全部上游原报、实际钱包扣款或完整历史定价。未提供 PostgreSQL 导入、生产切换或回退功能。
