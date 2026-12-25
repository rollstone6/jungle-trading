# 在 Jungle 专用的 HTTPS server {} 中引入。替换原代理 location，保留证书配置。
access_log logs/jungle-access.log jungle_summary;
limit_req_status 429;
limit_conn_status 429;
limit_req_log_level info;
limit_conn_log_level info;
limit_conn jungle_conn_ip 24;
limit_conn jungle_conn_site 256;

client_header_timeout 10s;
client_body_timeout 10s;
send_timeout 30s;
keepalive_timeout 20s;
client_max_body_size 1m;
proxy_connect_timeout 3s;
proxy_send_timeout 30s;
proxy_read_timeout 300s;

# 本配置假定公网 HTTPS 443，Nginx 直连 Uvicorn。丢弃客户端提供的转发链。
proxy_http_version 1.1;
proxy_set_header Connection "";
proxy_set_header Host $host;
proxy_set_header X-Real-IP $remote_addr;
proxy_set_header X-Forwarded-For $remote_addr;
proxy_set_header X-Forwarded-Proto $scheme;
proxy_set_header X-Forwarded-Host "";
proxy_set_header Forwarded "";
proxy_request_buffering on;
proxy_cache off;

location ~ ^/(login|register)/?$ {
    client_max_body_size 8k;
    proxy_read_timeout 30s;
    limit_req zone=jungle_forms_ip burst=5 nodelay;
    limit_req zone=jungle_forms_site burst=10 nodelay;
    limit_req zone=jungle_pages_ip burst=24 nodelay;
    limit_req zone=jungle_pages_site burst=80 nodelay;
    proxy_pass http://jungle_app;
}

location ^~ /static/ {
    limit_req zone=jungle_files_ip burst=80 nodelay;
    limit_req zone=jungle_files_site burst=200 nodelay;
    proxy_pass http://jungle_app;
}

# API、管理页及耗时较长的图表和回测请求。原样传递响应及应用的私有缓存策略。
location / {
    limit_req zone=jungle_pages_ip burst=24 nodelay;
    limit_req zone=jungle_pages_site burst=80 nodelay;
    proxy_pass http://jungle_app;
}
