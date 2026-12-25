# New API → Core 离线契约检查

在仓库根目录运行，需 Python 3.11+ 标准库。只读取本仓库的公开 Go 路由，其他输入均为内置合成样本。无监听、网络、密钥或模型调用。

~~~sh
python3 -IB tools/gutsai_gateway_check/gateway_check.py
python3 -IB -m unittest discover -s tools/gutsai_gateway_check -p 'test_*.py' -v
~~~

## 本地核验

- 已用独立、临时的内存探针调用对照版 Sub2API 适配器。9 组路径样本通过，包括两个标准 POST、查询串、末尾斜杠、重复版本及 Playground 的 Chat 路径。另在其中两个请求上验证流标志、缺省 SSE Accept 和两种响应处理器的增量、正常终态。未调用网络发送方法。公开脚本只重放固定行为样本，换版以后应另行对照实际适配器。
- 接入点使用无路径后缀的固定服务入口。适配器会在基址后直接接入站请求路径，预填 /v1 会得到 /v1/v1/...，追加斜杠会产生双斜杠。检测器显式拒绝这两类基址。Chat 转 Responses 的可选路径单独建模。
- 公开路由可查 [gateway.go](../../backend/internal/server/routes/gateway.go)。检查器要求 /v1 组同时声明 POST /responses 和 POST /chat/completions。GET 不能替代 POST。这里只验证源码中的字面路由，实际平台、模型和分组准入另验。
- 合成策略让已开始的流保留原目标，新请求走当前实例，第三方直连始终绕过 Core。SSE 夹具限定为文本样本，检查分片、终帧和截断，未覆盖全部事件类型。

## 归属边界

Core 的 HTTP 续接检查以分组和下游身份为依据，详见[会话归属说明](../../docs/multi-host-session-owner.md)。多个终端用户共享同一内部主体时，应由可信入口额外校验终端用户与响应的归属。合成策略还约束会话，缺少绑定直接拒绝。相同会话名或账号粘性不能证明授权。适配器缺省请求头也不能保证自定义会话头自动透传。

退出码 0 表示静态与合成契约通过。未验收实际代理、账号路由、共享状态、原生 WS 续接、双实例联调或结算。工具不修改服务配置。
