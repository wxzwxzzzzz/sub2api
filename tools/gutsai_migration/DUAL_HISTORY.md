# 旧增强版与 Lite 双来源历史归档 v1

本地中间格式，Python 3.10+ 标准库。归档只保存历史关联与计量事实。New API 保持客户、钱包与实扣的唯一写入权。禁止连接业务库、直接覆盖原库、双写、重放订单、重算后补扣或导入可登录身份。只给本工具提供合成或已脱敏的专用导出。

## 对接契约

- 两个 UTF-8 JSONL 文件，各行必填 `source`（旧增强版 `legacy`、当前 Lite `lite`）、`kind` 和 `old_id`（正整数，涉及个人身份时使用已脱敏替代编号）。唯一键为三者，归档 ID 为 `source/kind/old_id`。关联只在本来源按实体类型解析。重号保留，禁止把不同来源的同号当作同一对象。输入顺序任意。
- 维表 `kind` 可取 `subject`、`key_ref`、`account`、`group`、`channel`，各多一个字段 `ref`，为脱敏后、跨源可核对的 64 位小写十六进制标识。每类维表在本来源内一对一。`key_ref` 只是匿名索引，另须给出 `subject_id`。禁止交付原始客户 ID 对照表、账号、密钥明文、可用令牌、密码、会话、原始请求 ID、IP、请求正文、支付单号或联系方式。
- 事实行 `kind` 取 `usage` 或 `payment`，另须给出 `at`（UTC 事件时间）、`subject_id`、`event_key`（独立脱敏且在两来源含义稳定的 64 位小写十六进制业务事件标识）。必须能证明标识来源。无可信身份时停止导出，不能用时间、金额或旧表 ID 推造。
- `usage` 另填 `key_ref_id`、`account_id`、`group_id`、`channel_id`、`model_ref`（64 位小写十六进制匿名模型标识）、`input_tokens`、`output_tokens`、`cache_read_tokens`、`cache_creation_tokens`、`total_cost_e10`、`actual_cost_e10`。计数用非负整数，金额按来源 decimal(20,10) 精确乘 10¹⁰ 得整数。保留各自统计口径，不在查询中叠加输入和缓存。关联不明或缺失时阻断。
- `payment` 为历史订单快照，另填 `status`、`currency`（本版本接受 USD、CNY）、`amount_e2`、`pay_amount_e2`、`bonus_amount_e2`、`refund_amount_e2`。按 decimal(20,2) 精确乘 100，不兑换、不将赠送再加到订单额度，也不把订单金额等同已到账金额。仅归档源值，币种或状态不明时阻断。
- 历史 `PENDING`、`RECHARGING` 和退款中状态可以原样归档，不触发订单履约或退款。活动结算任务是否排空由迁移预检另行核验，不能仅按历史订单状态推断，也不能为了导入而删除这些历史记录。
- 一份**独立核算**的 JSON 清单，字段为 `format="dual-history-v1"`、`classification="synthetic"|"redacted"`、`start`、`end`、`sources`、`links`、`canonical_days`。所有时间为 UTC `YYYY-MM-DDTHH:MM:SSZ`，可带 1–6 位小数秒。时间范围左闭右开。导入时从命令行单独提供预期总区间 `--start` 和 `--end`，两个来源的区间并集必须精确覆盖，包含跨日、日中切换和首尾。允许有重叠，不允许空洞。
- `redacted` 清单另有 `attestation`，包含布尔声明 `source_snapshot_verified`、`original_ids_verified`、`time_watermarks_verified`、`amount_usage_reconciled`、`settlements_resolved` 及 `watermarks`。前五项应反映独立盘点结果，`watermarks` 中的 `legacy`、`lite` 分别等于对应来源的结束水位。声明未核验或水位不符时拒绝使用该清单。`settlements_resolved` 指来源切换范围内的活动结算任务已明确处置，不要求所有历史订单状态都为完成。
- `sources` 仅含 `legacy` 与 `lite`，各含 `version`（旧版固定 `2.30.2`，Lite 填完整的 40 位提交号）、`start`、`end`、`sha256`（原始 JSONL 字节，含换行）、`inventory`（五类维表各自精确行数）、`days`。按 UTC 日逐一给出，零记录日也要有显式零值。
- 每条日清单含 `day`、`usage`、`payment`。其中 `day` 为 `YYYY-MM-DD`，`usage` 为 `count` 和上述六个计量字段的日总数，`payment` 按币种分桶，每桶为 `count` 和四个金额字段的日总数，无订单时为空对象。源日清单按原表计，`canonical_days` 按跨来源去重后的事实计。
- `links` 为独立复核的跨来源重复事件清单，每项含 `kind`、`legacy_id`、`lite_id`、`event_key`。仅当一对一关联、事件标识、时间、匿名维度及所有计量事实均一致时才合为一个展示事件。两端原始映射都保留。缺关联、额外关联、同源重复事件或事实冲突全部拒绝。时间相同的不同事件仍分别入档。

## 可复现的最小例子

在仓库根目录运行。示例清单独立列出每个来源和合并后的预期数值。全 `a` 的版本号是虚构夹具标识。运行时选用可信的本地私有工作目录，清单和 JSONL 必须保留原始字节及换行。

```sh
tool=tools/gutsai_migration/dual_history.py
sample=tools/gutsai_migration/fixtures/dual
dest="$(mktemp -d)/history.sqlite"
python3 -IB "$tool" build --archive "$dest" \
  --legacy "$sample/legacy.jsonl" --lite "$sample/lite.jsonl" \
  --manifest "$sample/manifest.json" \
  --lite-revision aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa \
  --start 2024-01-01T00:00:00Z --end 2024-01-05T00:00:00Z

python3 -IB "$tool" verify --archive "$dest" --manifest "$sample/manifest.json"
python3 -IB "$tool" query --archive "$dest" --manifest "$sample/manifest.json" \
  --kind usage --limit 2 --offset 0
python3 -IB "$tool" query --archive "$dest" --manifest "$sample/manifest.json" \
  --kind usage --source lite --old-id 9
python3 -IB "$tool" query --archive "$dest" --manifest "$sample/manifest.json" \
  --kind payment --start 2024-01-02T00:00:00Z --end 2024-01-03T00:00:00Z
python3 -IB -m unittest discover -v -s tools/gutsai_migration -p 'test_dual_history.py'
```

- `build` 把整对数据及清单摘要放入一次事务。核对成功并只读回验后，在同目录以硬链接创建新路径，文件系统不支持时拒绝交付。用同一输出路径重复执行会重读全部输入并重新核对已有归档，结果为 `unchanged`。其他内容、已损坏的归档或外来文件都会被拒绝，不替换当前路径。失败时撤销事务并清理暂存文件。
- `verify` 只读检查文件标识、结构、完整性、清单摘要、来源原始字节摘要、逐条映射、对照关系与每日总量，输出重新汇总的去重日清单。归档保留通过白名单检查的 JSONL 行，足以复算本合同中的计量与订单字段合计。离线核验不加载实时价表，无法据此独立证明源系统当时选用了正确的价格。
- `query` 先做同样核对。无来源过滤时，使用量和订单各按去重视图返回，关联对选择旧版记录作展示代表，`linked_archive_id` 指向另一侧，`references` 可回查同来源维表。加 `--source` 则显示该来源原始行。指定 `--old-id` 时必须同时给来源。事实可按 UTC 范围过滤。按时间、来源、旧编号稳定排序，页长范围 1–100，默认 20，下一页用 `next_offset`，为 null 表示结束。每次查询都重新审查全档，适合离线核对。
- 合成示例中两端各 4 条历史事件，1 对用量和 1 对订单有独立交叉证明。最终保留全部 8 条来源事实，去重后 4 条用量、2 条订单。另有相同时间、计数、金额的不同业务事件同时保留。1 月 3 日有明确的零值清单。重复来源事件、同标识但无双方证明、错误关联、汇总差一单位、缺日或缺一微秒都拒绝。
- 退出码 0 表示本次操作成功，1 表示合同或核对拒绝，2 表示文件或数据库读取等异常。错误只输出固定代码。JSONL 每行不超过 8192 字节，清单不超过 32 MiB。旧编号为 1 至 2⁶³−1，来源金额为 0 至 10²⁰−1 的整数。聚合用整数累加，读取端需支持大整数。所有键均严格校验，拒绝重复字段和额外字段。时间只接受带大写 Z 的 UTC 格式。
- 订单状态沿用 [状态枚举](../../backend/internal/payment/types.go#L32) 的大写值。币种是支付金额的计价币种，订单额度、赠送、实付和退款分列核算，禁止把不同单位的列相加。预检不承认自由文本、支付链接、客户资料或活跃权益。导出方必须独立确认匿名标识的含义和来源。工具无法仅由字符串外形辨别是否泄露了真实标识，也无法证明导出文件与清单是否由同一份残缺数据生成。独立清单须从批准的来源快照按统一水位另算，并在受控环境保管，不能靠重算文件摘要清除冲突。

## PostgreSQL 对接边界

按 [usage_log.go](../../backend/ent/schema/usage_log.go#L37) 与 [payment_order.go](../../backend/ent/schema/payment_order.go#L35) 选择有限字段。使用量按源 `created_at`，历史订单按源 `created_at` 所在日统计快照。支付日、退款日现金流应另建契约。源库允许部分分组或渠道为空，v1 缺映射会明确阻断。先核对当时的关联证据，不能以当前组、默认账号或时间近似补齐。实际付款币种和单位也必须有来源依据。未覆盖的表、媒体、成本细分、原始费率、余额、订阅授权及账户状态不能声称已经迁入。

后续 PG 转换需在独立历史 schema 里保留来源主键、映射和两个层次的清单，时间使用含时区列，金额用精确 decimal，不经浮点或不安全的大整数转换。逐笔关联与汇总确认通过后才发布只读历史视图。任何映射缺失、凭据字段、时间空洞、重复扣费风险、来源变化或未知提交状态都需先审查。不得将本工具产生的 SQLite 文件覆盖或附加到业务库，不新建可登录客户、授权令牌、活跃钱包和支付履约任务。PG 的导入、校验回退、并发写者交接和实际数据完整性仍需独立验收。
