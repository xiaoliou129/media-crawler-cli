# 更新日志

## 2026-11-30

### 新增
- 抖音图文作品下载：单条分享链接/短链自动识别图文作品，按标题建目录，图片按 `001.webp` 顺序并发下载。
- 支持直接粘贴整段抖音分享口令：`python CrawlerTool.py "7.48 复制打开抖音... https://v.douyin.com/xxxx/ ..."`，自动提取其中的网址。
- 抖音主页批量支持图文作品：图集单独建目录，`--videos-only` / `--audio-only` 时自动跳过。
- 新增 `first_url`、`_image_suffix`、`douyin_save_images`、`_douyin_links_from_html` 等辅助函数与对应离线测试。

### 修复
- 抖音图文图片带抖音号水印：优先使用 `url_list` 中的无水印地址，并过滤含 `-water` / `watermark` 的链接。
- 抖音主页作品抓取不全（如 40 个只识别 26 个）：
  - 无头 Edge 启动后先注入 `--cookies-file` / `--cookie` 中的 Cookie，未登录只返回首屏约 26 个；
  - 改为滚动抖音主页内部滚动容器（原先滚 `window` 无效），并设置 1400×1000 视口；
  - 连续 4 次没有新增作品才停止，`--douyin-limit` 仍然生效。
- 主页作品链接同时匹配 `/video/` 与 `/note/`（图文作品）。

### 其他
- README 补充抖音视频 / 图文 / 主页批量用法与 Cookie 说明，修正克隆目录名。
- 测试数量：72 个离线用例全部通过。
