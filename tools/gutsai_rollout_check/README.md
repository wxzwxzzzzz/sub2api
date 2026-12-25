# 本机 Docker 演练前置检查

使用 Python 3.8+ 标准库，从 sub2api 仓库根目录运行。命令只向标准输出写一份 JSON，不创建报告文件，不读取 `.env` 或业务配置，不执行 Compose，不启动 Docker Desktop、Colima 或其他引擎。

```sh
python3 -IB tools/gutsai_rollout_check/check.py
python3 -IB tools/gutsai_rollout_check/check.py --timeout 3
```

仅调用以下只读 Docker CLI 命令，使用参数数组，无 shell。上下文检查完成前不查询 daemon。

```text
docker --version
docker context show
docker context inspect --format '{{json .}}' <当前上下文>
docker --host <已核验的 Unix socket> info --format '{{json .}}'
```

工具不会执行 `build`、`up`、`down`、`load`、`pull`、容器启动、上下文切换或清理，不连接业务服务、生产地址、数据库和注册表。CLI 自身会读取已有 Docker 客户端配置以识别上下文，因此应使用可信的 Docker CLI 和本机配置。

## 端点与结果

- 仅接受 `unix:///绝对路径`，拒绝 TCP、SSH、HTTP、HTTPS、npipe、相对路径、URI authority、查询参数、片段、编码路径、空白和路径歧义。未检查文件是否确为 socket，由 daemon 查询验证可用性。
- `DOCKER_HOST` 非空时必须也是合法 Unix URI，并与上下文端点完全一致。即使 `DOCKER_CONTEXT` 会覆盖它，也拒绝远端 `DOCKER_HOST`。不自动改换上下文或尝试其他引擎。
- daemon 查询显式固定 `--host`，移除继承的 `DOCKER_*` 覆盖项及代理变量，仅保留 `DOCKER_CONFIG` 以使用同一客户端配置目录。发现上下文后，即使默认上下文发生变化也不跟随。
- 返回 0 只表示 `status=local_engine_available` 和 `local_engine_available=true`。输出始终包含 `production_ready=false`、未验证项目和下一步清单。没有成功、已验收或可上线的其他含义。
- 缺少 Docker、daemon 未运行或拒绝访问、超时、命令失败、无效 JSON、缺少服务端字段或服务端报告错误时，返回 1，输出结构化 `status=unavailable`，失败阶段在 `checks` 中标明。后续阶段保持 `not_checked`。参数错误返回 2，同样输出 JSON。`--help` 为普通帮助文本。
- 每个子进程默认超时 5 秒，可设为大于 0 且不超过 30 秒。不自动重试超时、失败退出码或解析错误。仅在子进程结果缺少退出码时，对原只读命令重试一次。没有明确的整数零退出码就不会解析该次输出或据此通过。`attempts` 保留每次尝试与退出码，不使用上次运行的结果。
- 输出只保留 CLI 版本、上下文名称、已核验的本机端点及 daemon 版本、操作系统和架构。不会回显完整上下文元数据、完整 daemon 信息、标准错误或异常正文。输出可能包含本机 socket 路径中的用户名，分享前仍需检查。

成功结构的关键字段如下，其他字段记录具体阶段和待办。

```json
{
  "status": "local_engine_available",
  "local_engine_available": true,
  "production_ready": false,
  "read_only": true
}
```

## 后续隔离演练与局限

本机 Unix socket 不能证明引擎是一次性的，也不能证明 socket 后面没有转发器或生产工作负载。工具无法识别这类拓扑，使用者需要事先确认目标为本机非生产引擎。工具仅查询该端点的引擎元数据，不检查容器、镜像、卷、端口、Compose 插件、Go 缓存、网络隔离或剩余资源。当前步骤不需要真实 Docker 演练结果。

后续遵循 `deploy/gutsai/rehearsal.md`，这些操作均不会由本工具自动执行。

1. 人工确认独立的本机非生产引擎，单独核验 `deploy/gutsai/compose.rehearsal.yaml`，显式指定空环境文件以避免读取 `.env`。
2. 准备匹配 Linux 架构的测试二进制、独立临时 fixture、唯一项目名和未占用的测试镜像名，保持无宿主挂载、无发布端口及回环网络隔离。
3. 另行执行合成双槽测试，必须取得 `TestComposeSlots` 实际运行和通过日志以及明确的零退出码。`no tests to run` 不算验收。
4. 仅清理该次隔离项目并保留证据。

既有 Compose 测试仅覆盖合成 SSE 生命周期和文件状态回读，接单选择使用内存适配器。它没有验证真实代理切流、WS 连接迁移、数据库迁移或扣账。本工具也不会给出真实双槽验收结论。生产操作仍由④在站长明确说“上线”后执行。

## 无 Docker 单测

所有 Docker 子进程都被 `unittest.mock` 替代。测试不会调用真实 Docker、启动 Colima、读 `.env` 或访问生产。

```sh
python3 -IB -m unittest discover -v -s tools/gutsai_rollout_check -p 'test_*.py'
```
