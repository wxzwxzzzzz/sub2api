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
