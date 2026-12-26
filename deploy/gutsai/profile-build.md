# Core 镜像与面板配置

仓库根目录的 `Dockerfile` 只需要一个构建参数。省略 `GUTSAI_PROFILE` 或留空会构建原版。只有精确的小写 `core` 会启用 Core。其他值（含空格、大写、`true` 和 `1`）会使构建失败。

| 镜像构建参数 | Vite 构建变量 | 镜像内默认环境 | 嵌入的管理面板 |
| --- | --- | --- | --- |
| 省略或空 | `VITE_GUTSAI_CORE=false` | `GUTSAI_PROFILE` 为空 | 原版 |
| `--build-arg GUTSAI_PROFILE=core` | `VITE_GUTSAI_CORE=true` | `GUTSAI_PROFILE=core` | Core |

在仓库根目录按需选择一种本机构建。构建需要已有的依赖缓存或可用的依赖源。

二开交付统一使用 `deploy/build_image.sh`，它会强制传入
`GUTSAI_PROFILE=core`，并默认生成本地镜像 `sub2api:core`：

~~~sh
./deploy/build_image.sh
./deploy/build_image.sh --image-repository sub2api --tag core-20261225
~~~

也可以用环境变量显式指定同一组参数：

~~~sh
SUB2API_IMAGE_REPOSITORY=sub2api SUB2API_IMAGE_TAG=core-20261225 \
  ./deploy/build_image.sh
~~~

`deploy/docker-compose.yml` 默认使用
`${SUB2API_IMAGE_REPOSITORY:-sub2api}:${SUB2API_IMAGE_TAG:-core}`，并设置
`pull_policy: never`。因此 Compose 不会悄悄拉取 `ghcr.io` 上游 `latest`；镜像
不存在时会直接失败，等待明确预载或手工导入，而不是换成未知版本。启动时还会
显式传入 `GUTSAI_PROFILE=core`，镜像和运行配置不匹配时由应用启动检查拒绝服务。

候选版本和回滚都使用明确的、已经构建为 Core 的 image/tag：

~~~sh
SUB2API_IMAGE_REPOSITORY=sub2api SUB2API_IMAGE_TAG=core-previous \
  docker compose -f deploy/docker-compose.yml config
~~~

确认镜像已在目标机本地存在后，再使用同样的两个参数启动。若镜像存放在远程
仓库，也必须先由运维人员按完整 tag 或 digest 明确执行 `docker pull`，然后再
启动 Compose；Compose 本身不会代为拉取。这样保留了可审计的候选版本与回滚点。

运行时沿用镜像默认值。运行时改变 Vite 变量无法重编前端。需要切换模式时重新构建对应的镜像。这个开关不改变 `runtime.role`、计费模式、调度策略或发布流程。

## 启动检查

- `full` 和省略角色的主服务在安装 HTTP 中间件前核对内嵌资源。两种方向的错配都会中止启动，不能回落到旧面板。
- Core 构建成功后才向 `dist/gutsai-profile` 写入 `core` 和一个 LF。Go 直接读取随二进制嵌入的文件。Core 还需要非空的 `dist/index.html`，以及 `dist/assets` 下各一个非空的 `GutsAiCoreView-*.js` 和 `GutsAiMarketView-*.js`。默认构建保留原有无标记格式，不能混入这两种页面脚本。修改路由分包或文件名时同步更新检查与测试。
- `gateway` 不提供管理面板，因此只校验运行配置的取值。无 `embed` 的开发二进制也没有可比对的前端，保留独立 API 和离线单测。分离开发时由前端进程设置相应的 Vite 变量，服务端无法核验外部托管的资源。
- 此检查在主服务组装路由时执行，依赖初始化可能已经开始。独立安装向导、外部缓存、静态文件覆盖和其他构建入口不由该参数管理。标记用于发现装配错误，不验证制品来源。

## 离线验证

在 `backend` 下使用符合 `go.mod` 的本机 Go 工具链。第一条只检查合成文件系统，第二条需要已有模块缓存。第三条仅在已经生成待验的嵌入资源时运行。

~~~sh
GOPROXY=off go test -count=1 ./internal/web/gutsai_build.go ./internal/web/gutsai_build_test.go
GOPROXY=off go test -tags unit -count=1 -run '^Test(GutsAIBuild|GutsAIProfile|GatewayRole|AdminRoutePolicyFullRouterParity)' ./internal/web ./internal/server
GOPROXY=off go test -tags embed,unit -count=1 -run '^TestGutsAIBuild' ./internal/web ./internal/server
~~~

嵌入版面板只应接受与自身匹配的一种配置。若启动报告 `embedded console does not match GUTSAI_PROFILE`，核对运行环境是否覆盖镜像默认值，并检查是否混入旧构建目录。不要手工补标记或跳过启动检查。
