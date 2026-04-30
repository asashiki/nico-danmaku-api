# Nico Danmaku API

自托管的 NicoNico 日语弹幕代理服务。播放器只要支持填写“弹弹play API 基础地址”，就可以把 API 指向本服务，加载 NicoNico 日语评论/弹幕。

当前版本：`v0.16.0-minimax-resolver`

## v0.16 设计变化

v0.16 不再把弹弹play开放平台作为主依赖。默认主线变成：

```text
播放器 fileName / 搜索标题
  -> MiniMax 归一化日文标题、季数、集数、总集数候选
  -> NicoNico Snapshot 搜索
  -> MiniMax 从候选中选择最可能的官方正片
  -> 抓取 nvcomment
  -> 返回 Dandanplay JSON 或 Bilibili XML
```

这样不同 Emby/不同片源的 hash 不一致也没关系。缓存键主要围绕“标准化后的作品/季/集”和 NicoNico ID，而不是 fileHash。

## 必填配置

复制配置文件：

```bash
cp .env.example .env
nano .env
```

至少修改：

```env
ADMIN_TOKEN=换成一个很长的随机字符串
MINIMAX_API_KEY=你的MiniMax Token Plan Key
BANGUMI_USER_AGENT=nico-danmaku-api/0.16 (self-hosted; contact: 你的邮箱)
```

如果 VPS 不在日本，还需要配置 NicoNico 日本出口代理：

```env
NICO_PROXY_URL=http://mihomo:7890
```

## Docker 部署

不需要代理，或服务器本身就在日本：

```bash
docker compose up -d --build
```

需要同时启动项目专用 mihomo 日本代理：

```bash
cp mihomo/config.example.yaml mihomo/config.yaml
# 编辑 mihomo/config.yaml，填入你的日本节点
docker compose -f docker-compose.yml -f docker-compose.mihomo.yml up -d --build
```

健康检查：

```bash
curl http://127.0.0.1:9321/health
```

如果使用 Nginx Proxy Manager 反代，播放器 API 基础地址填：

```text
https://nico-api.example.com/v16
```

本机测试可填：

```text
http://127.0.0.1:9321/v16
```

## 测试 NicoNico 直链

```bash
curl "http://127.0.0.1:9321/v16/api/v2/comment?url=https://www.nicovideo.jp/watch/so46209323&format=xml" -o test.xml
head -n 20 test.xml
```

## 调试接口

所有 `/admin/*` 在公网部署时都要带 `admin_token`。

```text
/v16/admin/debug/config?admin_token=...
/v16/admin/debug/raw?admin_token=...
/v16/admin/debug/last?admin_token=...
/v16/admin/debug/ai?admin_token=...
/v16/admin/debug/simple/{episodeId}?admin_token=...
```

最常看的是：

```text
/v16/admin/debug/last
```

里面有：

```text
lastNicoSearch    最后一次 NicoNico 搜索候选
lastAiResolver    最后一次 MiniMax metadata/rerank 输入输出
```

## mihomo 日本代理示例

如果使用 Docker Compose 里的 `mihomo` 服务，`mihomo/config.yaml` 可以只放一个日本节点。注意不要把真实节点密码提交到 GitHub。

```yaml
mixed-port: 7890
allow-lan: true
bind-address: 0.0.0.0
mode: rule
log-level: info
ipv6: false

proxies:
  - name: nico-jp
    type: ss
    server: your-server
    port: your-port
    cipher: aes-256-gcm
    password: your-password
    udp: true

proxy-groups:
  - name: PROXY
    type: select
    proxies:
      - nico-jp

rules:
  - MATCH,PROXY
```

`.env` 中填：

```env
NICO_PROXY_URL=http://mihomo:7890
```

## 安全注意

不要提交这些文件或密钥：

```text
.env
mihomo/config.yaml
MINIMAX_API_KEY
ADMIN_TOKEN
代理节点 server/password
```

`.gitignore` 已包含常见敏感文件规则。
