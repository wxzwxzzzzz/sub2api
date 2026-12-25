# 双来源历史连续性清单核对

从仓库根目录运行，使用 Python 3.10+ 标准库。工具只读两份本地匿名 JSON 清单，无数据库、网络、导出、迁移或写入操作。请勿输入原始表、真实账号、客户资料、凭据、请求正文或日志文本。

```sh
d=tools/gutsai_continuity
python3 -IB "$d/check.py" --plan "$d/fixtures/plan.json" --evidence "$d/fixtures/evidence.json" \
  --start 2024-02-01T00:00:00Z --end 2024-02-04T00:00:00Z \
  --lite-revision aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
python3 -IB -m unittest discover -v -s "$d" -p 'test_check.py'
```

上述版本号与数据均为合成示例。每个域各有一对已明确关联的记录。用量域旧版 2 行、Lite 3 行，经 1 对关联核算为 4 个不同事件。同行为、同时间但不同业务标识的记录仍分别计数。工具不删除或合并来源行。

## 必备来源与数据域

两源都要提交下表的九个域。表名为证据来源标记，必须与域匹配。旧版已确认没有行情表时，允许在计划和证据中一致显式声明 `legacy.market` 无表，详见下文。无需创建旧版原本不存在的行情归档。

| 域 | legacy | lite | 匿名引用 |
|---|---|---|---|
| accounts | accounts | accounts | proxy，直连可显式为 null |
| channels | channels | channels | 定价渠道，独立于调度组 |
| groups | groups | groups | 独立分组 |
| proxies | proxies | proxies | 独立代理 |
| quota_samples | channel_monitor_histories 中的额度观察 | lite_quota_samples | account |
| market | 已确认无表时为 null，确有独立归档时为 independent_market_archive | procurement_prices | 商品序列与采样身份须在上游确认 |
| ops_logs | ops_system_logs | ops_system_logs | account，无关联可显式为 null |
| usage | usage_logs | usage_logs | account、group、channel、subject、key_ref |
| payment | payment_orders | payment_orders | subject，仅历史快照，不代表到账或扣费 |

## 两份清单的职责

- [计划样例](fixtures/plan.json) 采用 `continuity-plan-v1`。按批准水位**独立核算**各源版本、覆盖窗口、匿名主体与键归属、每个分段的行数和 SHA-256，以及每域的跨源关联 `links` 和预期唯一数 `distinct`。`count` 和 `distinct` 均允许真实的 0，须为小于 2⁶³ 的非负整数，拒绝布尔值、浮点数和字符串。禁止用待核文件反向生成验收基准。总起止和 Lite 完整版本由调用者另行指定。
- [证据样例](fixtures/evidence.json) 采用 `continuity-evidence-v1`。每个分段只允许 `start,end,rows`。每行只允许匿名本地正整数 `id`、UTC 时间 `at`、跨源稳定业务标识 `key`、规范化事实摘要 `digest`、分类型引用 `refs`。标识、摘要和引用须为非全零的 64 位小写十六进制。排除可用令牌、私有字段和自由文本。仅凭格式无法证明已完成匿名化。
- 各分段先按整数 `id` 升序，再以 Python `json.dumps(rows, sort_keys=True, separators=(",", ":"))` 序列化，取无末尾换行的 ASCII 字节 SHA-256。金额、数量、缓存三态等业务字段应由独立核算方按同一单位、精度和字段语义计入事实摘要。工具只复核摘要和行级索引，无法重建价格或验证原始业务采集是否完整。
- 时间使用大写 Z 的 UTC 时间戳，最多六位小数，窗口左闭右开。维度按版本观察时点，采样、行情和日志按事件时点，用量与订单按创建时点。每源每个有表的域必须按顺序完整覆盖该源窗口，分段不得有空洞或重叠。可提交经过独立计划验证的零行分段，即使整个域均无记录，也须保留完整时间分段。应按实际需要核对的时间粒度切段，清单无法证明段内未上报的空窗。两源交接可重叠，不能有缺口。
- 同源同域的 `id` 和 `key` 分别唯一。引用必须匹配本源、正确类型和键归属。跨源只按同域 `key` 识别相交项，必须与独立关联清单精确一致，且时间、事实摘要、引用全部相同。变更过的资源应按已核实的历史版本标识，禁止用当前绑定推断旧归属。不得按相似时间、相同编号或相同金额自行配对。
- 两份文件必须同为 `synthetic` 或 `redacted`，每份最多 16 MiB，使用本地普通文件的物理路径。拒绝重复 JSON 键、未知字段和符号链接。退出值 0 仅表示清单相符，1 表示规则拒绝，2 表示输入读取或解析异常。遇错返回首个原因及可定位的固定字段位置，不打印行内容。

## 可验证的零行分段

独立计划必须明确给出 `count=0`，证据必须给出 `rows=[]`，双方时间范围须相同且连续覆盖源窗口。空数组按上述规范序列化后为 ASCII 字节 `[]`，其 SHA-256 固定为 `4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945`。

计划中的一个零行分段可写为

```json
{
  "start": "2024-02-01T00:00:00Z",
  "end": "2024-02-02T00:00:00Z",
  "count": 0,
  "sha256": "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"
}
```

证据中的对应分段可写为

```json
{
  "start": "2024-02-01T00:00:00Z",
  "end": "2024-02-02T00:00:00Z",
  "rows": []
}
```

仅清空证据、保留旧的非零计划或旧摘要，均会拒绝。省略分段、遗漏来源或域也会拒绝。有表域的 `segments=[]` 不能表达整个窗口零行。空的引用目标仍会使相关引用拒绝，同源唯一性、跨源关联与冲突检查保持生效。每域 `distinct` 必须等于核实后的不同事件数，两源都为空时应为 0，`links` 应为空。

## 旧版行情表确实不存在

仅对已经确认没有行情表的 `legacy.market`，计划与证据的 `sources.legacy.domains.market` 可同时写为

```json
{"table": null, "segments": []}
```

两份声明一致时，该域的旧版状态为 `not_present`，旧版计数为 0。该状态不要求旧版行情时间分段，源窗口和其他域仍须通过全部覆盖检查。Lite 行情仍须提供 `procurement_prices` 的完整分段，可包含按独立计划核实的零行段。跨源行情的 `links` 此时应为空，`distinct` 必须准确等于 Lite 行情计数。

工具只验证这两份离线声明的一致性，无表事实须由独立核算方事先确认。仅一方声明 null、null 下仍带分段、遗漏 table 或 segments、删去 market 域或来源，均会拒绝。其他源或域使用 null，以及双方同时写错表名，也会拒绝。已有合成样例保留了 `independent_market_archive`，用于演示确有独立行情归档时的核对方式。该标记不能用模型价目表或采购实付替代。

## 输出状态

每域继续输出 `legacy`、`lite`、`linked`、`distinct` 计数，并通过 `status.legacy` 和 `status.lite` 分别给出状态。

| 状态 | 含义 |
|---|---|
| present | 有表且至少有一行，所有分段和引用已通过核对 |
| empty | 有表且整个窗口为可验证空集，完整分段的 count 均为 0 |
| not_present | 仅限双方一致显式声明无表的 legacy.market |

因此，计数为 0 时仍可区分有表空集与已声明无表。

核对只覆盖上述指定证据，未检查其他运维表、库存分摊、凭据、原始账务、全量历史定价或真实迁移。输出始终带 `manifest_only=true`、`migration_ready=false` 和 `deployment_authorized=false`。
