# Jungle 的 Nginx 入口保护

这两个配置片段供运维接入。合并代码不会更改线上 Nginx、CDN 或防火墙。默认拓扑是客户端通过 HTTPS 443 访问 Nginx，Nginx 在同一主机上转发给 Uvicorn。

## 接入

1. 备份现有站点配置。将 `http.inc` 和 `server.inc` 复制到单独的配置目录，例如 `/etc/nginx/jungle/`。在 `http.inc` 核对回环端口，在 `server.inc` 把 `logs/jungle-access.log` 改成 Nginx 可写的实际日志路径。
2. 对照下方结构合并配置。保留原有 TLS、证书验证与默认站点设置。替换已有的代理 `location /`，核对旧的前缀或正则规则是否会优先匹配。仅在 Jungle 专用的 HTTPS 站点中使用 `server.inc`，填写准确的 `server_name`，由默认站点拒绝陌生域名。使用非标准 HTTPS 端口时应将传给应用的 Host 改为固定的公开域名和端口，与浏览器的 Origin 一致。
3. 保留服务的原有环境和启动参数，确认 Uvicorn 仅监听回环地址，启用 `--proxy-headers --forwarded-allow-ips 127.0.0.1`，不要信任任意来源。拒绝外网直连应用端口。示例中 Nginx 会覆盖客户端提交的转发头，只向应用传递它确认的来源 IP。[Uvicorn 代理设置](https://uvicorn.dev/settings/) 和 [Nginx 转发请求头](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_set_header)
4. 在测试环境执行 `nginx -t` 并验证下方检查项。生产上再次通过配置检查后由运维平滑重载。若正常访问受到影响，恢复备份并重新检查、重载。

```nginx
http {
    include /etc/nginx/jungle/http.inc;
    server {
        # 沿用站点现有的 listen、server_name 和 TLS 配置
        include /etc/nginx/jungle/server.inc;
    }
}
```

## 限制和验证

| 范围 | 每个来源 IP | 同一站点合计 |
| --- | --- | --- |
| 登录和注册 POST 合并计数 | 每分钟 10 次，额外突发 5 次 | 每秒 4 次，额外突发 10 次 |
| 动态请求，含上述提交 | 每秒 10 次，额外突发 24 次 | 每秒 80 次，额外突发 80 次 |
| 静态资源 | 每秒 40 次，额外突发 80 次 | 每秒 200 次，额外突发 200 次 |
| 正在处理的并发请求 | 24 | 256 |

以上为初始值，按正常流量和机器容量调整。启用多台 Nginx 时每台分别计数，应用本身的限制也独立生效。共享出口的办公网络可能共用同一 IP 预算。可在预发布环境的 `server` 层用 `limit_req_dry_run on` 和 `limit_conn_dry_run on` 先观察，再关闭演练模式验证拦截。[Nginx 请求速率](https://nginx.org/en/docs/http/ngx_http_limit_req_module.html) 和 [并发连接限制](https://nginx.org/en/docs/http/ngx_http_limit_conn_module.html)

- 匿名首页应返回 303 并指向 `/login`。登录、注册页应返回 200。可使用 `python scripts/deploy_guard.py health --url https://站点域名` 验证登录入口。
- 用 `curl -I https://站点域名/login` 检查匿名探活，应返回 200 和 `X-Robots-Tag: noindex, nofollow`。保留登录表单的 GET 验活，以检查实际页面内容。
- 确保 `/robots.txt` 和 `/robot.txt` 均转发至应用，无需登录即可读取 `User-agent: *` 与 `Disallow: /`。上线时检查代理或 CDN 有无拦截这两个路径或缓存旧的 404 响应。
- 在隔离环境用模拟上游验证限流。超过突发额度后返回 429，打开表单不会消耗提交预算。登录、注册请求体超过 8 KiB 返回 413。其他请求上限 1 MiB，图表和回测上游读超时为 300 秒。
- 代理缓存关闭。确认管理员发码页面、登录注册页及私有 API 保留应用的 `Cache-Control: private, no-store`。CDN 仅缓存公开的 `/static/`，按完整静态资源版本区分缓存，其他路径及带会话的动态请求均绕过缓存。
- 访问日志仅记请求类别、状态、延时和限流结果。移除同一站点原有的完整请求行日志。邀请码、密码只通过 HTTPS 表单正文提交。Nginx 错误日志、应用访问日志和 CDN 日志可能独立保留原始地址，需同步脱敏并限制访问。Uvicorn 可用 `--no-access-log` 避免重复记录。不要记录请求正文、Cookie、来源页或含查询参数的地址。

## 大流量和上游代理

本机限流只能处理已到达源站的流量。带宽耗尽等风险需由运营商或支持 DDoS 清洗的 CDN 在上游缓解。启用 CDN 时在边缘限制登录与注册请求，并通过源站防火墙或认证回源限制直连，保留必要的证书验证和运维通道。[上游流量防护](https://developers.cloudflare.com/ddos-protection/) 和 [保护源站](https://developers.cloudflare.com/fundamentals/security/protect-your-origin-server/)

若 Nginx 前还有可信代理，使用 [Real IP 模块](https://nginx.org/en/docs/http/ngx_http_realip_module.html)，按提供商公布的实际回源网段配置 `set_real_ip_from`，指定上游会覆盖且已验证的 `real_ip_header` 并维护网段更新。未配置时所有用户可能被计入代理 IP。接入后应验证不同来源能独立计数，直连客户端无法通过自报转发头改变来源。
