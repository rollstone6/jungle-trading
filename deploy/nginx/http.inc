# 在 http {} 中引入一次。按实际监听地址修改上游。
upstream jungle_app {
    server 127.0.0.1:8090;
    keepalive 16;
}

# 登录和注册共用提交预算。空键不计入，浏览表单不会消耗提交次数。
map $request_method $jungle_post_ip {
    default "";
    POST $binary_remote_addr;
}
map $request_method $jungle_post_site {
    default "";
    POST $server_name;
}
limit_req_zone $jungle_post_ip   zone=jungle_forms_ip:5m    rate=10r/m;
limit_req_zone $jungle_post_site zone=jungle_forms_site:1m  rate=4r/s;

limit_req_zone $binary_remote_addr zone=jungle_pages_ip:5m   rate=10r/s;
limit_req_zone $server_name        zone=jungle_pages_site:1m rate=80r/s;
limit_req_zone $binary_remote_addr zone=jungle_files_ip:5m   rate=40r/s;
limit_req_zone $server_name        zone=jungle_files_site:1m rate=200r/s;
limit_conn_zone $binary_remote_addr zone=jungle_conn_ip:5m;
limit_conn_zone $server_name        zone=jungle_conn_site:1m;

# 仅记录请求类别和运行指标。无原始请求行、URL、来源页、Cookie 或请求正文。
map $uri $jungle_category {
    default page;
    ~^/static/ static;
    ~^/api/ api;
    ~^/admin/ admin;
    ~^/(login|logout|register)/?$ auth;
}
log_format jungle_summary '$time_iso8601 $request_method $jungle_category '
                          '$status $request_time $limit_req_status $limit_conn_status';
