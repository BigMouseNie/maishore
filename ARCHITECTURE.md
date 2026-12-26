# MaiShore 架构

```mermaid
flowchart TD
    Browser[本机浏览器] --> Admin[管理页 19352]
    Browser --> Chat[聊天页 19351]
    Admin --> DB[(SQLite)]
    Chat --> DB
    Chat --> Router[按永久房间 ID 分发]
    Router --> A[麦麦 A]
    Router --> B[麦麦 B]
    A --> DA[(A 的人物和记忆)]
    B --> DBot[(B 的人物和记忆)]
    A --> Gateway[本地网关 19354]
    B --> Gateway
    Gateway --> DeepSeek
    Gateway --> Qwen[千问向量服务]
```

## 组件

- `__main__.py` 加载本机凭据，启动管理、聊天和模型网关。MaiBot 宿主监听 19353，管理按需启动的机器人进程。
- `admin.py` 处理房间、用户、实例和设置请求。管理接口检查本机来源、Host 和当前进程生成的管理令牌。
- `chat.py` 与 `accounts.py` 处理登录、邀请、房间历史和 HTTP 长轮询。聊天请求需要有效登录会话与对应房间的邀请码。
- `rooms.py` 登记永久房间 ID 和实例，管理每间房的独立队列、WebSocket 与回复路由。只有来自当前实例且群组 ID 正确的回复能写回房间。
- `gateway.py` 将对话和向量请求分发给不同服务商。`settings.py` 写入各实例的配置并管理本机向量服务设置。

## 数据归属

以下路径相对于 `.local/mai/`。

| 位置 | 数据 |
| --- | --- |
| pc/rooms.sqlite3 | 登录账号、会话、已退役 ID、房间、消息及 AI 映射 |
| pc/vector.json | 共用向量服务设置及 DPAPI 加密后的密钥 |
| isolated/host/ | 机器人实例注册表、宿主和模型路由配置 |
| isolated/bots/实例ID/config/ | 该房间的人格、聊天和学习参数 |
| isolated/bots/实例ID/data/MaiBot.db | 麦麦会话、消息、人物、表达及黑话 |
| isolated/bots/实例ID/data/a-memorix/ | A-Memorix 长期记忆元数据和向量索引 |
| template/ | 初始化新房间所需的空白配置 |
| stable/ 和 env/ | 固定版本的 MaiBot 源码和 Python 环境 |

## 一条消息的路径

1. 服务端从会话获取真实用户 ID，按邀请码找到房间。消息写入 messages，主键为房间 ID 和房内序号，房内 nonce 用于去重。
2. room_ai.room 指向 rooms.id。room_ai.uuid 标识固定房间，room_ai.bot 标识可替换的实例。邀请码不参与 AI 会话身份计算。
3. 适配器将消息放入该房间的内存队列，通过本地 WebSocket 发给对应麦麦。麦麦按房间设置决定是否回复，回复经校验后写回 messages。
4. 浏览器每页拉取 30 条，按账号和邀请码缓存最近 120 条。聊天历史与 AI 记忆各自保存。进程退出时，内存队列中还未交付的消息不会自动补送。

重置记忆时，旧实例停止，旧连接的迟到回复会被丢弃。新实例继承该房间的配置，使用新的凭据和空白数据目录。房间 UUID 保持不变。
