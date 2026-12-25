# Lite → Core 离线迁移预检

使用 Python 3.10+ 标准库。输入为本机两套**源码迁移目录**和可选的合成或脱敏汇总 JSON。命令只读文件并向标准输出打印 JSON，不连接数据库、Redis 或网络，不执行 SQL，不改迁移记录，也不切流量。请在稳定的本地源码快照上运行。

## 本地运行

在仓库根目录执行。下面两个目录变量分别指向两个版本的 `backend/migrations`。

```sh
python3 -IB tools/gutsai_migration/preflight.py --lite "$LITE_SQL" --core "$CORE_SQL" --summary
```

省略 `--summary` 可查看逐文件清单。完整输出包含文件名和摘要，不含绝对路径、SQL 正文和输入快照的数值。仅向工具提供可公开的迁移文件名，其他情况用 `--summary`。

用随附夹具核对 CLI。第一个命令有意触发同号不同名，退出码为 1。第二个命令运行合成回归。

```sh
python3 -IB tools/gutsai_migration/preflight.py \
  --lite tools/gutsai_migration/fixtures/lite \
  --core tools/gutsai_migration/fixtures/core \
  --snapshot tools/gutsai_migration/fixtures/synthetic.json
python3 -IB -m unittest discover -v -s tools/gutsai_migration
```

| 退出码 | 含义 |
| --- | --- |
| 0 | `no_static_findings`，两个源码目录的迁移文件名与原始字节摘要一致，已提供的汇总没有触发拒绝项。缺少快照时明确标为 `not_provided`。 |
| 1 | `blocked`，源码清单有差异或汇总存在风险。逐项人工核对，保留原编号及文件。 |
| 2 | `invalid_input`，参数、目录、SQL 文件或快照不合法，不能得出结论。 |

**任何退出码均保持 `static_only: true`、`migration_ready: false`。** 实际迁移还需核对两端迁移账本、数据库结构及约束、身份映射、账务单位和去重历史，在隔离副本上完成迁移与回退演练。

## 源码比对口径

- 只匹配目录第一层的 `*.sql`，忽略说明文档和子目录。文件名限 ASCII 字母、数字、点、下划线和短横线，首字符不能是点或短横线，扩展名须为小写。拒绝空目录、空白 SQL、符号链接目录或文件、非普通文件。输入路径的上级目录须可信。
- 完整文件名是唯一匹配键。`identical` 为同名同 SHA-256，`different` 为同名异 SHA-256，`lite_only` 和 `core_only` 分别为两侧独有。按文件原始字节计算，换行或末尾空白变化也会报告。实际迁移执行器可能先去首尾空白或规范化换行，源码摘要不可写入数据库迁移表。每侧目录摘要来自按文件名排序、逐行拼接的 `SHA256  文件名`，每行以 LF 结束。
- `same_number_different_names` 只提示可能的同号异义。以开头连续数字分组，忽略前导零，保留 `001a`、`001b` 等全部文件。两侧均有此编号且文件名集合不等时列出一组。`both_have_unmatched_names` 只统计双方在该编号下各有独有文件的组。其余可能只是某一侧追加文件。无数字前缀的文件仍参与完整文件名比对。
- `possible_renames` 列出仅 Lite 有的文件及其仅 Core 有的同摘要候选。以上提示不参与四类文件总数相加，也不会自动判定迁移语义等价、合并、放行或改名。

## 可选汇总

合成汇总使用 [synthetic.json](fixtures/synthetic.json) 中的字段。UTF-8，最大 16 KiB。版本为整数 `1`，`kind` 仅允许 `synthetic` 或 `redacted`。计数须为非负 64 位有符号整数，核验结果须为 JSON 布尔值。拒绝缺字段、额外字段、重复键、类型错误及唯一数高于总数。不得输入连接串、请求 ID、API Key、账户、原始日志、备份或明细数据。

`redacted` 汇总另需 `attestation` 对象，其中 `source_snapshot_verified`、`original_ids_verified`、`time_watermarks_verified`、`amount_usage_reconciled`、`settlements_resolved` 均为布尔值。分别声明来源快照、原编号映射、时间水位、金额用量和活动结算任务是否已经独立核验，任一未核验都在汇总检查中报告。声明无法替代对真实数据的验证。源码目录检查可以独立运行，其成功结果仍不具备迁移授权。

| 字段 | 生产汇总前应先明确的口径 | 触发拒绝 |
| --- | --- | --- |
| `billing_events` 和 `distinct_billing_events` | 同一批已落账事件，先保留跨两端可比的业务事件身份，再算去重数。只传计数。不要把原始请求数或同一事件的多条合法分录当作重复扣款。 | 无样本或唯一数小于总数 |
| `fingerprint_conflicts`、`pending_settlements` | 相同业务键但计量指纹不同的冲突数，及未完成或提交结果未知的结算数 | 任一非零 |
| `lite_writers`、`core_writers` | 同一全局后台职责、同一观测时刻各侧实际有写权的实例数。网关副本数另计。 | 合计不为 1 |
| `writer_fencing_verified` | 旧写者失去所有权后无法继续提交的隔离验证 | 未通过 |
| `rollback_read_verified`、`rollback_write_verified` | 回退旧版本后可安全读取并继续写入迁移后的数据 | 任一未通过 |

汇总由调用方声明。对同一业务事件重新生成不同请求 ID、未保留去重记录、漏采后台写者等情况，单靠计数无法发现。一次快照也不能证明整个交接期和每类后台任务都只有一个写者。
