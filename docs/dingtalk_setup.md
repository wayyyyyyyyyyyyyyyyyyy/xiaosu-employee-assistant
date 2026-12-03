# 钉钉接入步骤（Stream 长连接加分项）

本项目基于共享的 `xiaosu/im/base.py` 收件箱抽象，只需填写钉钉凭据即可与飞书同时在线运行。

## 配置流程
1. 登录 [钉钉开放平台](https://open-dev.dingtalk.com/) 创建企业内部应用并启用「机器人」能力。
2. 在「机器人配置」中选择 **Stream 模式**（无需配置公网回调 URL）。
3. 复制应用的 `Client ID (AppKey)` 与 `Client Secret (AppSecret)`，填入 `.env`：
   ```env
   DINGTALK_CLIENT_ID=你的ClientID
   DINGTALK_CLIENT_SECRET=你的ClientSecret
   ```
4. 发布应用版本后，执行 `bash scripts/start.sh`。管理后台右上角「钉钉：在线」亮起后，即可在钉钉群 `@机器人` 或单聊测试。
