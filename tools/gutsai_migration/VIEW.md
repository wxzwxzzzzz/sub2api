# 后台历史只读投影

`export_view.py` 复用 [双来源归档](DUAL_HISTORY.md) 的清单解析、只读打开、全量核验和去重查询。它只读当前受信工作目录里的 `history.sqlite` 与独立的 `manifest.json`，不接受命令行参数、客户端路径或过滤条件，不联网。标准输出只有一份 UTF-8 JSON。任何拒绝均在输出之前完成，诊断只写固定错误码到标准错误。

## 离线复现

在仓库根目录执行。以下步骤仅处理随附的合成样本，两个输入文件都在私有的临时目录中。使用 Python 3.10+ 标准库。工作目录和归档应在导出期间保持不可变。

```sh
set -eu
umask 077
tools_dir="$PWD/tools/gutsai_migration"
samples="$tools_dir/fixtures/dual"
work_dir="$(mktemp -d)"
cp "$samples/manifest.json" "$work_dir/manifest.json"
(
  cd "$work_dir"
  python3 -IB "$tools_dir/dual_history.py" build \
    --legacy "$samples/legacy.jsonl" --lite "$samples/lite.jsonl" \
    --manifest manifest.json --archive history.sqlite \
    --lite-revision aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa \
    --start 2024-01-01T00:00:00Z --end 2024-01-05T00:00:00Z
  python3 -IB "$tools_dir/export_view.py" > view.tmp
  mv view.tmp view.json
)
python3 -IB -m unittest discover -s tools/gutsai_migration -p 'test_export_view.py' -v
```

只在命令成功时采用新文件，不要直接重定向到正在使用的文件。退出码 1 表示账本、清单或投影约束不符，2 表示多余参数或输入不可读。样本应有 6 条去重事件，其中 4 条用量、2 条订单。按任一来源筛选各命中 4 条，含 2 条双来源事件。

## 文件契约

顶层仅有 `schema`（固定 `gutsai-history-view-v1`）和 `items`。每条记录只含下列字段，缺项用空字符串，明确的零值用 `"0"`。

| 字段 | 含义 |
| --- | --- |
| `kind`、`at` | `usage` 或 `payment`，时间为 UTC RFC3339，固定六位小数秒，按时间降序 |
| `sources` | `["legacy"]`、`["lite"]` 或 `["legacy","lite"]`。关联双方只输出一次。仅时间、用量等公开字段相同的独立事件全部保留 |
| `model` | v1 只有匿名模型摘要，统一留空，不导出摘要或推断模型 |
| `input`、`output`、`cache_read`、`cache_write` | 用量的四个原始计数，非负十进制整数字符串。订单留空 |
| `amount`、`currency` | 用量采用两版历史计费的 USD 口径，`actual_cost_e10 / 10¹⁰`。订单取原币种的 `pay_amount_e2 / 100`，保留 USD 或 CNY。整数拆分，去除小数末尾零，不用浮点或汇率。订单状态需一同解读 |
| `status` | 订单的归档状态，用量留空 |

只对适用上述 USD 用量口径的预审归档使用 v1。历史订单金额不代表已到账或可用余额。客户、账号、分组、令牌、请求标识、去重键、关联 ID、哈希及维表都不交给后台。两来源须均有事实。导出逐页核对事件身份、两端笔数和关联笔数。去重后超过 10,000 条或序列化后超过 4 MiB（含结尾换行）均整批拒绝，不截断。

## 后台消费边界

后台只读取已生成的投影。管理端 `GET /api/v1/admin/gutsai-core/history` 的分页、来源和事件类型过滤在导出完成后执行。前端用 `apiClient` 的 `/admin/gutsai-core/history`，页码从 1 起，页长可取 10、20、50。来源过滤 `all/legacy/lite` 按集合成员匹配，类型过滤 `all/usage/payment`。兼容 `timezone` 参数，归档时刻始终为 UTC。响应的 `data` 包含 `state`、`scope=archive_only`、`page`、`page_size`、`total`、`items`。未配置或读取无效时不返回任何明细。投影不触发账单、余额、退款或调度操作。
