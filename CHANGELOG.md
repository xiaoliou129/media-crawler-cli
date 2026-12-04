# 更新日志

## 2026-12-04

### 新增
- `stealth/` 独立工具目录：用 msys2 g++ 编译的 TLS 指纹客户端（`tls_client.cpp` / `build.bat` / `tls_fetch.py`），对齐 Chrome 的 TLS 1.2 套件、曲线顺序与 HTTP/2 头，并附 `stealth.js` 无头浏览器反检测脚本。

### 说明
- TLS 客户端增强：新增 `-D`（只写最终响应头）、`--meta`（机器可读结果）、`--head`、`--retry`、`--connect-timeout`、`--no-compress`；`-o` 改为流式落盘，大文件不进内存；TLS 版本/套件改为在响应头回调中捕获，修复传输结束后取不到 `SSL*` 的问题。
- `tls_fetch.py` 重写：`fetch()` / `download()` / `Response.text/.json()`，按 `--meta` 与 `-D` 解析状态、URL、响应头；新增 10 个离线用例。
- OpenSSL 无法发送 GREASE、也不能调整扩展顺序，JA3/JA4 哈希与 Chrome 不完全一致；需要逐字节一致时得换 BoringSSL（如 curl-impersonate）。
- **暂未接入主程序**：`crawler/` 与 `CrawlerTool.py` 保持拆分后的可用版本，不使用 `stealth/` 的任何代码。

### 测试
- `stealth/test_tls_fetch.py` 10 个离线用例通过；主程序 80 个用例全部通过。

## 2026-12-03

### 改进
- 代码拆分：`CrawlerTool.py` 由 3200 多行拆为 `crawler/` 包（core / downloader / images / media / cookies / douyin / web / cli），入口只保留 CLI 与符号重导出，便于后续维护；版本号升至 `1.4.0`。
- `_app_dir()` 按新目录结构定位项目根目录，打包后的行为不变。

### 测试
- 测试改为按调用方模块打补丁（`crawler.*`），80 个用例全部通过。
- 实测 `file` 下载与抖音图文（5/5）均正常。

## 2026-12-02

### 新增
- 抖音主页批量下载支持多线程：作品数超过 8 个时自动并行下载不同作品，新增 `--douyin-workers N`（默认 4，`0` 为串行）；版本号升至 `1.3.0`。

### 改进
- 并行下载时给 ffmpeg 加 `-nostats -hide_banner`，避免多路进度输出互相覆盖。
- 主页批量下载逻辑抽为 `douyin_download_item` / `douyin_download_batch`，单个作品异常不影响其他作品。

### 测试
- 新增 4 个离线用例（并行阈值、串行、任务异常、图文/视频分派），测试数量 80 个，全部通过。
- 实测 9 个作品以 4 线程并行下载，成功 9/9。

## 2026-12-01

### 新增
- 支持打包为单文件 exe：新增 `CrawlerTool.spec` 与 `打包.bat`，输出 `dist\CrawlerTool.exe`（PyInstaller，无需 Python 环境）。
- 新增 `--version`，当前版本 `1.2.0`。

### 改进
- 打包后路径自适应：`_app_dir()` / `_bundle_dir()` 区分 exe 目录与解包目录，配置文件写到 exe 同目录。
- `ffmpeg` / `ffprobe` / `ffplay` 查找顺序改为：手动配置 → exe 同目录（含 `bin`）→ 随包目录 → 桌面 ffmpeg 文件夹 → PATH。
- 打包后 `yt-dlp` 只使用外部 `yt-dlp.exe`（exe 同目录或 PATH），不再回退到 `sys.executable`（否则会重新启动自身），并在缺失时提示下载地址。
- `deps` 与启动依赖检查兼容打包环境；`--help` / 报错提示中的程序名在打包后显示为 exe 名称。
- README 新增“打包成 exe”章节。

### 测试
- 新增 `TestPackaging` 等 4 个离线用例，测试数量 76 个，全部通过。
- 实测 `dist\CrawlerTool.exe`：`--version`、`deps`、`file` 下载、抖音分享口令图文下载（5/5）、`config --autodetect` 写配置均正常。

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
