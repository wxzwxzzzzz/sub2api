# GutsAi 蓝绿容量回归

使用 Python 3.11+ 标准库，所有流和两个版本的执行器都在内存中。工具不接受 URL、凭据或文件，不监听端口，不读取主机资源，也不会触发部署。结果只反映合成流和本机事件循环的表现。

在仓库根目录运行

```sh
python3 -IB tools/gutsai_capacity/capacity.py bench --concurrency 16 --repeats 4 --delay-ms 4
python3 -IB tools/gutsai_capacity/capacity.py gate \
  --cpu-p95-pct 40 --min-available-mib 4096 --candidate-limit-mib 1280 --extra-mib 256 \
  --db-peak-pct 55 --db-blocked 0 --old-sse 0 --old-ws 0
python3 -IB -m unittest discover -s tools/gutsai_capacity -p 'test_*.py' -v
```

## 读懂结果

- `bench` 在相同总并发下依次模拟蓝版单跑、蓝切绿、绿回蓝。每轮先启动一半请求，收到首段内容后保留原有 SSE 流和 WS 会话，再让余下请求进入目标版本。两个版本使用相同的合成负载。每轮主动取消一条流并等它释放，其余流必须按序收到完整内容及终帧。
- `first_delta_ms` 从创建任务前计到第一段内容到达，包含本机调度和人为延时。分位数采用最近秩。完整率分母扣除计划取消，`cancel_release_ms` 单列取消至回收的耗时。按每轮请求序号统计实际执行、重复、缺失、版本归属与残留。首段 P95 比基线多出 20% 的场景单独列作复核提示，计时波动不单独判为完整性失败。
- 并发 4–64，重复 1–10 轮，每段延时 1–50 毫秒。一次最多 1,920 条合成请求，总超时 20 秒。未覆盖真实 HTTP、SSE/WS 传输、应用、PG、Redis、模型或账单。不可用这些毫秒数推导线上吞吐或无损切换能力。

## 资源判定

`gate` 仅对传入的合成窗口值进行判定。建议取整机归一化 CPU 的 P95、物理可用内存最小值、包含两版连接池的数据库峰值占比、数据库阻塞数和旧版本尚未结束的 SSE/WS 数量。百分比范围 0–100，内存单位 MiB，不计 Swap。示例阈值仍需同规格实测校准。

| 决策 | 规则 |
| --- | --- |
| `preload_only` | CPU P95 > 50%，或可用内存 < 候选硬限 + 临时额外开销 + 1536 MiB，或 DB 峰值 ≥ 70%，或有 DB 阻塞 |
| `wait_for_drain` | 资源满足，旧 SSE 或 WS 仍有在途，保留原连接 |
| `within_limits` | 上述检查通过。正式切换还需独立核验就绪状态、迁移、异步任务和单次结算 |

退出码 0 表示合成完整性通过或资源条件满足，1 表示失败、超时或仍需等待，2 表示输入有误。正常输出为 JSON，工具只给判断，不执行任何切换或终止操作。
