# 演练状态 JSON

命令每次只向标准输出写一个 JSON 对象。下例是 status 返回的合成结果。每次新的 run 还会提供本次观察到的 steps 数组。持久化文件保留每个请求的最新状态，历史回查不伪造之前的步骤。

~~~json
{
  "mode": "rehearsal",
  "enabled": false,
  "scenario": "success",
  "request_id": "demo-success",
  "current_version": "demo-v1",
  "candidate_version": "demo-v2-success",
  "last_confirmed_version": "demo-v2-success",
  "state": "succeeded",
  "reason": "",
  "terminal": true,
  "remaining": {
    "known": true,
    "http": 0,
    "sse": 0,
    "ws": 0,
    "queued": 0,
    "settling": 0,
    "async": 0
  },
  "updated_at": "2030-01-01T00:00:00Z"
}
~~~

- mode 恒为 rehearsal，enabled 恒为 false。展示标题使用“更新演练”，成功显示“演练通过”。不将合成版本覆盖到当前应用版本，不开放发布按钮。当前 Core 管理状态接口和 not_configured 约定保持不变。这个对象只供本机预览及将来经授权的独立只读投影使用。
- current_version 是本轮起点，candidate_version 是候选。last_confirmed_version 是上次确认的接单实例版本，未确认时可为空。updated_at 是 UTC RFC 3339 时间。pending 可选，仅取 prepare、promote、revert、retire_blue 或 retire_green，表示动作可能已提交。不得据此重试。
- steps 内每项只含 state、reason、last_confirmed_version、remaining。remaining 描述待退役槽。known 为 false 时显示“尚未核实”，不能将数值零解释为已排空。各计数可能交叠，不相加推算独立请求数。
- 终态看 terminal。succeeded 表示演练通过，rolled_back 表示已演练回退，blocked 表示前提未满足，failed 表示失败且保留原接单槽。draining 显示 SSE、WS、队列、结算及其他未完数量。paused、未知状态或失联时只允许查询，不触发恢复。其余阶段见 [状态机契约](README.md)。
- 仅映射固定字段。禁止将状态目录、原始异常、浏览器会话、业务请求标识、配置或可执行载荷传入前端。request_id 只标识本轮合成更新。

## 管理端只读快照

Core 模式在已有管理认证、审计和合规检查后注册 `GET /api/v1/admin/gutsai-core/rehearsal`，再要求 AdminOnly。允许公共客户端附加一次 `timezone`，不转换时间、不选文件。未知参数、重复时区、非法编码或超过 512 字节的查询返回 400。成功和参数错误都设置 `Cache-Control: no-store`。不提供写入、运行、重试和清锁接口。

| data.state | data.report | 前端建议 |
| --- | --- | --- |
| not_configured | null | 未配置演练报告 |
| invalid | null | 报告不可用，请运维检查来源或格式 |
| ready | 上方示例的 status 对象 | 显示“历史演练”及 updated_at，再按 report.state 显示任务结果 |

三种状态都由标准成功响应包装，例如 `{"code":0,"message":"success","data":{"state":"not_configured","report":null}}`。只有内层报告表示模拟任务。外层 ready 表示这份静态文件可读取，不能据此判断当前运行版本、控制器在线或允许更新。原有应用状态的 update.enabled 仍为 false。

### 快照交接

运维在隔离目录用第一轮 CLI 的 **status** 子命令导出单个 UTF-8 JSON 对象。不要提供 run 输出、带 steps 的历史、原始状态库、账号或任何凭据。使用专用的合成请求 ID。仅通过启动环境 `GUTSAI_REHEARSAL_REPORT` 指向规范绝对路径的 .json 文件。Linux 和 macOS 接受 root 或服务进程属主、只读可访问、权限 0400 或 0600、单链接普通文件，最大 16 KiB。路径逐段禁止符号链接，父目录须由 root 或服务进程控制，公共临时父目录需具备粘滞位。其他平台对已配置文件返回 invalid。

注册时加载一次，之后修改文件或环境不会改变当前路由快照。校验模式、禁用标志、合成场景与版本、任务阶段、计数及 UTC 时间。未知字段、重复键、缺值、越界计数、非演练输入或状态不一致时整份拒绝，不返回路径、文件内容片段或底层错误。报告没有实时心跳和过期判定，必须显示样本时间。刷新页面只会取回同一份启动快照。

### 接独立控制器的后续设计，尚未实施

将来实时控制器应独立运行并独占写锁，Web 端只经受限只读通道获取脱敏状态，不向 Web 容器挂载运行时控制套接字、写权限或操作凭据。实时状态使用独立接口和数据模型，绑定部署标识、控制器启动代次、递增序号、操作 ID、目标镜像摘要、最近观测时间和失效时间。快照应由控制器原子发布并验证可信来源。

接收端校验部署和控制器身份、序号单调性、时间偏差、有效期及心跳。过期、重启换代未对账、观测冲突或来源失联时仅显示“上次确认时间，当前状态未知”，保留旧记录作历史，禁止依据缓存成功自动重发。只有实际接单槽、写者代次、排空与退役回执均对应同一任务，才可显示正式完成。此设计不会赋予演练接口任何生产能力。
