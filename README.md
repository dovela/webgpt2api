# webgpt2api

基于 `Playwright + FastAPI` 的本地服务：自动操作 `chatgpt.com`，对外提供 OpenAI 兼容接口，便于浏览器插件或本地工具接入。

## 项目定位

- 目标：用本地 API 复用 Chat Completions 调用方式。
- 方式：后端接收请求后，驱动浏览器页面发送问题并抓取回答。
- 兼容：支持 `stream=false/true`，接口路径与 OpenAI 常见客户端保持一致。

## 功能清单

- `GET /healthz`：健康检查
- `GET /v1/models`：模型列表
- `POST /v1/chat/completions`：对话接口（支持 SSE 输出）
- `POST /v1/sessions/clear`：重置浏览器会话

## 环境要求

- Python `>=3.10`
- 本机可用的 Chrome（或 Chromium）
- 首次运行前可访问 `chatgpt.com`

## 快速开始（10 分钟）

1. 创建虚拟环境并安装依赖

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
playwright install chromium
```

2. 准备配置

```bash
cp config/.env.example config/.env
```

默认建议保持有头模式（`CHATGPT_HEADLESS=0`），在真实桌面环境下更稳定。

3. 手动准备 ChatGPT Cookie（必须）

- 在可视化浏览器登录 `https://chatgpt.com` 并通过验证。
- 用 Cookie-Editor 导出 `chatgpt.com` 的 JSON。
- 保存为：`config/.chatgpt_cookies.json`

4. 启动服务

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

## 云服务器有头部署（Ubuntu 24.04）

适用于“无头不稳定、必须有头”的场景。推荐链路：`XFCE + TigerVNC + systemd + Nginx HTTPS`。

1. 安装基础依赖

```bash
sudo apt update
sudo apt install -y python3-venv python3-pip xfce4 xfce4-goodies tigervnc-standalone-server dbus-x11 nginx
```

2. Python 环境（避免 PEP 668 报错）

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
PLAYWRIGHT_BROWSERS_PATH=.playwright-browsers playwright install chromium
```

3. 启动 VNC 桌面（显示 `:1`）并确认可连

- `vncpasswd` 初始化密码
- 配置 `~/.vnc/xstartup` 用 `dbus-launch --exit-with-session startxfce4`
- `vncserver :1`

4. 配置 systemd 服务（使用仓库内模板文件）

- 模板文件位于项目根目录：
  - `systemd.vncserver@.service`
  - `systemd.webgpt2api.service`
- 先复制到 systemd 目录，再按你的服务器用户/路径修改（例如 `ubuntu`、`/home/ubuntu/webgpt2api`）：

```bash
sudo cp systemd.vncserver@.service /etc/systemd/system/vncserver@.service
sudo cp systemd.webgpt2api.service /etc/systemd/system/webgpt2api.service
sudo vim /etc/systemd/system/vncserver@.service
sudo vim /etc/systemd/system/webgpt2api.service
```

- 启动服务：

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now vncserver@1
sudo systemctl enable --now webgpt2api
sudo systemctl status vncserver@1 --no-pager
sudo systemctl status webgpt2api --no-pager
```

5. Nginx 反代 + HTTPS

- `443` 反代到 `127.0.0.1:8000`
- 域名示例：`https://webgpt2api.mytsuki.cn`
- 放行 UFW：`80/443`，并关闭公网 `8000`

## 调用示例

### 1) 健康检查

```bash
curl http://127.0.0.1:8000/healthz
```

### 2) 模型列表

```bash
curl http://127.0.0.1:8000/v1/models \
  -H "Authorization: Bearer change-me"
```

### 3) 非流式对话

```bash
curl http://127.0.0.1:8000/v1/chat/completions \
  -H "Authorization: Bearer change-me" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "chatgpt-web",
    "stream": false,
    "messages": [
      {"role": "user", "content": "请用三句话介绍 FastAPI"}
    ]
  }'
```

### 4) 流式对话（SSE）

```bash
curl http://127.0.0.1:8000/v1/chat/completions \
  -H "Authorization: Bearer change-me" \
  -H "Content-Type: application/json" \
  -N \
  -d '{
    "model": "chatgpt-web",
    "stream": true,
    "messages": [
      {"role": "user", "content": "简述 Python 协程"}
    ]
  }'
```

## 关键配置项

位于 `config/.env`：

- `API_KEY`：接口鉴权密钥（Bearer）
- `WEBGPT_MODEL`：对外暴露模型名（默认 `chatgpt-web`）
- `CHATGPT_COOKIE_FILE`：Cookie 文件路径（默认 `config/.chatgpt_cookies.json`）
- `CHATGPT_HEADLESS`：`1/0`，默认建议 `0`（有头模式）
- `CHATGPT_TIMEOUT_SECONDS`：单次请求最大等待秒数
- `REQUEST_DEDUPE_WINDOW_SECONDS`：短时重复请求去重窗口（秒）
- `CHATGPT_RESET_TO_HOME_EACH_REQUEST`：每次请求前是否回到首页

## 日志与排障

- API 日志：`logs/api.log`
- 自动化日志：`logs/automator.log`

常见问题：

1. `401 Unauthorized`
- `Authorization` 未携带或 `API_KEY` 不匹配。

2. `502` 且提示登录态无效
- `config/.chatgpt_cookies.json` 过期或格式错误，重新导出覆盖。
- 可参考 `config/.chatgpt_cookies.json.example` 的字段结构（示例已脱敏）。

3. `504` 超时
- 页面验证未通过、网络波动、选择器变化，先看 `logs/automator.log`。

4. 插件无响应且后端无日志
- 请求没到后端（浏览器权限/插件配置问题），优先检查本地网络访问权限与 API Base URL。

## 已踩坑总结（务必先看）

1. `HEADLESS=1` 更容易触发 Cloudflare 挑战  
- 现象：`502`，日志里出现 `title='Just a moment...'`，输入框选择器全为 0。  
- 建议：优先使用有头模式 `CHATGPT_HEADLESS=0`。

2. Cookie 不是一次性配置  
- 现象：同样请求之前可用，之后突然 `502` 或登录态无效。  
- 原因：`config/.chatgpt_cookies.json` 过期或挑战态 cookie 失效。  
- 建议：在可视化浏览器重新登录后，用 Cookie-Editor 重新导出覆盖。

3. `401 Unauthorized` 与 ChatGPT 无关  
- 现象：接口立即返回 401。  
- 原因：本地 API 鉴权失败（`Authorization: Bearer <API_KEY>` 不匹配）。  
- 建议：先对齐 `config/.env` 里的 `API_KEY`，再测网页链路。

4. 用户目录（profile）锁冲突  
- 现象：报错 `The profile appears to be in use...`。  
- 原因：同一个 `CHATGPT_USER_DATA_DIR` 被其他 Chromium 进程占用。  
- 建议：关闭残留进程并清理 `Singleton*` 锁文件，或换新目录（例如 `.playwright-profile-local`）。

5. Playwright 版本升级后缺浏览器二进制  
- 现象：`Executable doesn't exist`。  
- 建议：执行 `playwright install chromium`（本项目会优先使用仓库内 `.playwright-browsers`）。

6. Docker 路线已明确放弃  
- 原因：浏览器环境、指纹与挑战行为在容器内不稳定，历史问题多且排障成本高。  
- 当前方案：仅支持主机本地运行（WSL/Linux 本地启动）。

7. 云服务器上 `xstartup` 早退导致 VNC 服务循环重启  
- 现象：`Session startup ... exited too early (< 3 seconds)`。  
- 建议：改用 `exec dbus-launch --exit-with-session startxfce4`，并先手动 `vncserver :1` 验证再接 systemd。

8. systemd 常见错误码  
- `217/USER`：`User=` 填错（用户不存在）。  
- `203/EXEC`：`ExecStart` 路径不对或不可执行。  
- `bad unit file setting`：漏写 `[Service]` 段。

9. HTTPS 已通但外网仍不可访问  
- 常见原因：UFW/云安全组未放行 `443`。  
- 现象：本机 `curl https://127.0.0.1 -H 'Host: 域名'` 正常，公网失败。

10. `curl -I /healthz` 返回 405 是正常现象  
- `-I` 发送的是 `HEAD`，而接口只允许 `GET`。  
- 用 `curl https://域名/healthz` 验证。

## 测试

```bash
.venv/bin/pytest -q
```

## 安全与隐私建议

- 不要把 `config/.env`、`config/.chatgpt_cookies.json`、`logs/` 提交到仓库。
- `API_KEY` 仅用于本地/受控网络。
- 运行自动化前确认账号与使用条款风险。

## 许可证

本项目采用 `GNU General Public License v3.0 (GPL-3.0-only)`，详见 `LICENSE`。
