# B站视频总结 (AstrBot 插件)

精简自 [xiaowan138/astrbot_plugin_bilibili_media_parser](https://github.com/xiaowan138/astrbot_plugin_bilibili_media_parser)，移除了直播监控、音视频下载、专栏/动态/番剧/收藏夹/合集/UP 主名片及本地语音转写等附加功能，专注于 **B 站视频解析与 AI 字幕总结**。

## 核心功能

- **多入口视频识别**
  - 自动识别 `BV` / `av` 编号、`bilibili.com/video/...`、`b23.tv/...`、`bili2233.cn/...`、`bilibili://video/...` 及 QQ 小程序 JSON 卡片（支持 `?p=N` 分 P 高亮）。
  - 支持 **QQ 官方机器人（`qq_official`）无链接小程序卡片**：自动提取卡片标题并调用 B 站搜索精确匹配视频（`enable_qq_card_title_search`）。
  - 非视频类的 B 站链接（直播间、动态、专栏等）自动静默忽略，不刷屏报错。
- **AI 视频字幕总结**
  - 自动读取公开字幕与登录后才返回的 B 站 AI 字幕（支持 WBI 接口 `/x/player/wbi/v2` 与旧接口回退）。
  - 优先选用人工中文字幕，其次选用 `ai-zh` 中文字幕，再回退其他语言字幕。
  - 总结请求与热门评论并发获取，并通过 `AsyncTTLCache` 合并并发重复请求与缓存结果。
  - 支持全局自动总结（`enable_ai_summary`）或按需命令触发（`视频总结 <链接或BV号>`）。
- **B 站扫码登录与 Cookie 自动刷新**
  - 仅管理员可用：`B站登录 扫码`、`B站登录 状态`、`B站登录 刷新`、`B站登录 退出`。
  - 扫码登录凭证保存在插件数据目录 `bilibili_auth.json`（权限 `0600`），后台定时按 B 站官方 RSA-OAEP 流程检查并自动续期，无需频繁手动换 Cookie。
- **UP 主新视频监控（按 UID 识别）**
  - 支持命令：`UP监控 订阅 <UID>`、`UP监控 取消 <UID>`、`UP监控 列表`、`UP监控 清空`（也兼容直接贴 UP 主空间链接提取 UID）。
  - 检测到监控的 UP 主发布新视频后，自动抓取字幕并生成 AI 总结，推送卡片/概要并**必带视频链接**（订阅数据保存在 `up_subscriptions.json`）。
- **长图卡片 / 纯文本输出**
  - 展示视频信息、AI 概要、分 P 列表及可选随机热门评论（`featured_comment_count: 0` 可关闭）。
  - 支持渲染失败自动降级为纯文本。
  - 可选开启 `bypass_astrbot_reply`（默认关闭）：直接通过 `event.send` 发送结果，绕过 AstrBot 回复装饰流程，避免触发全局“回复引用消息”或“@回复”。
  - 可选开启 `send_video_url`（默认关闭）：是否在卡片或概要消息中附带发送 `B站视频源链接`。

## 运行测试

```bash
python -m unittest discover -s tests
```
