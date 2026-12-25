# 隔离双槽测试

## 无 Docker 的默认路径

在 backend 目录运行下列测试。测试在临时目录创建状态库，启动两个临时回环假服务。在蓝槽收到 SSE 首帧后，让状态机将新请求送到绿槽，再核对蓝槽仍在输出。只有蓝槽尾帧完整、在途计数回零后才允许模拟退役。最后从文件回读状态。

~~~sh
GOPROXY=off go test -count=1 -race ./cmd/gutsai-rehearsal ./internal/gutsai/rollout
~~~

## 已有隔离 Docker 环境时可选的 Compose 测试

只在一次性、本机隔离的 Docker 上下文中使用。没有可用环境时停留在上面的回环测试。请勿连接远端引擎、引入现有服务或复用一个已占用的项目名或测试镜像名。

[Compose](compose.rehearsal.yaml) 仅含 blue、green 与 check。三个容器只运行测试二进制。blue 禁用外部网络，另外两个共享其仅含回环的网络命名空间。发现非回环接口立即拒绝。未发布端口、无宿主目录或控制套接字挂载、无环境文件、无镜像拉取。镜像从 scratch 创建，使用非特权 UID、只读根和临时内存目录。测试入口仅在 Linux 且指定编译标签时存在。应用的正式构建不会包含这些服务。测试入口 TestComposeSlots 和 TestComposeSlotHealth 位于 backend/cmd/gutsai-rehearsal 的 compose_test.go，仅 Linux 加 gutsai_rehearsal_compose 标签时编译。普通回环测试名为 TestLoopbackSlots，属于同一命令包。

以下从仓库根目录开始。先运行配置检查。它本身不建立容器。

~~~sh
docker compose --env-file /dev/null -f deploy/gutsai/compose.rehearsal.yaml --profile rehearsal config --quiet
~~~

只有在已明确选择本机隔离引擎、且本地 Go 工具链和缓存完整时才进行以下可选测试。临时构建目录只含测试二进制、Compose 文件、测试 Dockerfile 及对应忽略清单。Linux 目标架构应与本地隔离引擎一致。

~~~sh
set -eu
fixture="$(mktemp -d)"
project="core-demo-$(date +%s)-$$"
cp deploy/gutsai/compose.rehearsal.yaml deploy/gutsai/Dockerfile.rehearsal deploy/gutsai/Dockerfile.rehearsal.dockerignore "$fixture/"
(
  cd backend
  GOPROXY=off CGO_ENABLED=0 GOOS=linux GOARCH="$(go env GOARCH)" go test -c -tags=gutsai_rehearsal_compose -o "$fixture/rollout-fixture.test" ./cmd/gutsai-rehearsal
)
(
  cd "$fixture"
  docker compose --env-file /dev/null -p "$project" -f compose.rehearsal.yaml --profile rehearsal build --pull=false blue
  docker compose --env-file /dev/null -p "$project" -f compose.rehearsal.yaml --profile rehearsal up --no-build --pull never --exit-code-from check --abort-on-container-exit
)
~~~

check 日志必须出现 TestComposeSlots 的运行和通过记录，且退出码为 0。若出现 no tests to run 或没有执行记录，验收失败。结束后仅对本次测试项目执行清理，保留其他项目和镜像。若有失败也沿用原 fixture、project 变量清理。

~~~sh
docker compose --env-file /dev/null -p "$project" -f "$fixture/compose.rehearsal.yaml" --profile rehearsal down
~~~

本测试验证合成 SSE 生命周期和文件回读，接单选择仍由内存适配器模拟。未测试真实代理切换、WS 连接迁移、数据库迁移或扣账。没有提供任何生产执行入口。
