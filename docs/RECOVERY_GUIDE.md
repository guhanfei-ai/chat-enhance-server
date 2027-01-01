# 紧急救援指南：管理员密码与 MFA 重置（Recovery Guide）

当管理员 **同时忘记了后台密码且丢失了 MFA 认证设备与恢复码**，无法登录 Web 管理后台时，请登录部署服务器本机执行根目录下的紧急重置脚本 `reset_key.py`。

> **提示**：如果你**还记得密码**且当前已登录后台，只是丢了 MFA 手机，无需上服务器跑脚本——直接在 Web 后台 **「MFA绑定 → 重置并重新绑定 / 关闭 MFA」** 弹窗里切换到 **「设备丢失 · 粘贴 APP_SECRET 强制」** 即可完成解锁。

---

## 1. 安全边界：会改什么 / 绝不误伤什么

| 类别 | 执行 `reset_key.py` 后的结果 |
|---|---|
| 管理员账号 `admin` 密码 | **重置为默认密码 `123456`** |
| TOTP MFA 二次验证 | **强制关闭**，清空旧 TOTP 密钥与旧恢复码 |
| 已有后台登录会话 | **全部立即失效**（`session_version` 递增） |
| 原 `setting.json` | 写入前自动备份为同目录 `setting.json.bak.<timestamp>`（权限 `0600`） |
| 语音厂商 API Key（阿里云 / 火山 / MiniMax） | **完好无损，不触碰** |
| 懒人模式 MCP Server 与 Key | **完好无损，不触碰** |
| SQLite / MySQL 数据库（全部通道、Token、激活码、设备、同步记录） | **完好无损，不触碰** |
| `./data/objects/` 与腾讯云 COS 附件 | **完好无损，不触碰** |
| `.env` 与 `APP_SECRET` | **完好无损，不触碰** |

---

## 2. 执行步骤

### 方式一：原生 Python / Linux 服务器部署

SSH 登录到你的服务器后，进入项目根目录执行：

```bash
cd /opt/apps/chat-enhance-server

# 可选：先只读预览将要操作的 setting.json 路径与当前状态
.venv/bin/python reset_key.py --dry-run

# 执行重置（按提示输入 RESET 确认）
.venv/bin/python reset_key.py
```

如需跳过交互确认直接执行（例如通过脚本或单行 SSH 命令）：

```bash
cd /opt/apps/chat-enhance-server && .venv/bin/python reset_key.py --yes
```

### 方式二：Docker Compose 部署

在宿主机项目目录执行：

```bash
docker compose exec chat-enhance-server python reset_key.py --yes
```

---

## 3. 生效与后续必做事项

1. **即时热生效**：运行中的服务会自动监测 `setting.json` 的磁盘变更并热重载，通常**无需重启进程**即可直接登录（如需保险也可执行 `sudo systemctl restart chat-enhance-server`）。
2. 打开浏览器访问管理后台，使用初始凭据登录：
   - 账号：`admin`
   - 密码：`123456`
3. **登录后请第一时间完成以下两件事**：
   - 进入 **「MFA绑定 → 管理员密码」** 修改为新的强密码；
   - 进入 **「MFA绑定 → TOTP 动态验证」** 重新生成二维码扫码绑定，并点击 **「下载为 TXT 文件」** 离线保存新的 8 个一次性恢复码。
4. 确认恢复正常后，可按需删除同目录生成的临时备份文件 `setting.json.bak.*`。
