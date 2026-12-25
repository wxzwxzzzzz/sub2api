# 公开分支审查

这个工具只检查当前工作树中的已修改文件新增行和未跟踪文件。它不会访问网络，不会读取 Git 历史，也不会修改文件。

从仓库根目录运行：

```sh
python3 -B tools/gutsai_public_audit/audit.py
python3 -B -m unittest discover -s tools/gutsai_public_audit -p 'test_audit.py' -v
```

审查会报告以下内容，供提交前人工复核。

- 真实 URL、裸域名或可路由 IP 地址
- 绝对本机路径
- 访问令牌、Bearer 值和密钥赋值
- 非合成邮箱地址
- 图片、日志、二进制和 Python 缓存生成物

`example.invalid`、`example.com`、`example.org` 和 `example.net` 作为合成占位符放行。测试文件仍需人工确认没有客户姓名、账号、手机号或自由文本日志。疑似真实令牌会得到 blocked 和退出值 1。其他命中只标记 review，退出值仍为 0。公开参考链接、设计资源、示例 IP 和必要的配置模板经人工复核后可以保留，工具不为项目增加一律禁止提交的规则。

常见公开依赖导入中的 `github.com`、`golang.org` 和 `npmjs.com` 不作为泄露项。网页 URL 仍会被检查。

符号链接只报告位置，不读取目标。每份文件最多扫描 2 MiB，超限文件需要另行复核。clear 只表示本次新增内容没有匹配自动规则，不能证明不存在敏感信息，也不覆盖之前的 Git 历史。
