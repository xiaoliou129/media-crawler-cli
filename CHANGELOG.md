# 更新日志

## 2026-12-26

### 新增
- Cookie 管理支持按网站保存多份配置：新增 `crawler/cookies.py` 站点定义与辅助函数（`COOKIE_SITE_LABELS` / `COOKIE_SITE_DOMAINS`、`cookie_site_for_url`、`cookie_site_for_source`、`detect_cookie_site`、`merge_cookie_profiles`），支持通用 / 抖音 / 哔哩哔哩 / 爱奇艺 / 网易云音乐 / QQ 音乐 / 酷狗音乐。
- 图形界面设置页新增 Cookie 网站下拉框、「已配置网站」列表与「导入多个 Cookie…」按钮：一次选择多个 Netscape / JSON Cookie 文件后按域名与文件名自动识别网站，切换网站即可分别编辑 Cookie 字符串、文件或浏览器来源，配置随设置持久化。
- CLI 公共参数新增 `--cookie-profile SITE=COOKIE`、`--cookie-profile-file SITE=PATH`、`--cookie-profile-browser SITE=BROWSER`（可重复）；`DownloadOptions` 新增 `cookie_profiles` 与 `for_site` / `for_url`，`auto` 按网址域名、`search` 按搜索来源自动选取对应网站的 Cookie，未配置时回退通用 Cookie；B 站搜索同步支持从 Cookie 文件合并 Cookie。
- 补充多 Cookie 站点映射、自动识别、命令行参数与按网站选择 Cookie 的回归用例。
- 图形界面导入或选择 Cookie 文件时自动复制到 `CrawlerTool_Data/cookies` 目录（重名文件自动追加序号，内容相同复用已有文件），启动时迁移状态中引用的外部 Cookie 文件。
- 程序每次启动自动检查 yt-dlp 与 ffprobe 是否有新版：新增 `crawler/updater.py` 解析本地版本并对比 GitHub 最新 Release（yt-dlp 下载 `yt-dlp.exe`，ffprobe 从 `GyanD/codexffmpeg` essentials 压缩包提取 `bin/ffprobe.exe`），发现新版时 GUI 弹窗询问、交互式 CLI 提示输入是否下载；下载以临时文件原子替换到 `CrawlerTool_Data/bin` 文件夹，自动更新配置中的旧 ffprobe 路径，下载后的工具优先于内置版本生效；离线或失败时静默跳过，可用 `CRAWLER_NO_UPDATE_CHECK=1` 关闭检查。
- 补充版本解析与比较、Release 资产选择、离线跳过、原子下载、ffprobe 解压与配置切换、CLI / GUI 启动检查交互及打包版外部 yt-dlp 优先的回归用例（352 → 367）。

### 修复
- 修复 Cookie 管理中的「已配置网站」列表在深色等主题下仍显示默认白底的问题，统一复用视频列表的输入框样式。
- 将下载输出目录选项从设置页移到爬取页，便于配置下载路径。
- 程序启动时自动在程序目录下创建 `CrawlerTool_Data` 文件夹，将配置、GUI 设置状态与版本信息（`version.json`）保存其中，并自动迁移旧的配置与状态文件。

## 2026-12-25

### 新增
- 新增 C++ 视频处理引擎 `native/videoproc.cpp`（编译为 `native/videoproc.exe`），调度 ffmpeg 完成视频转码、转换格式与合并：`convert` / `transcode` 支持指定编码、CRF、预设、缩放宽高、帧率、音频码率与去除音轨，`merge` 支持按顺序合并多个视频、`--reencode` 与 `--preset`，并在输出 `.mp4` / `.mov` / `.m4a` 时自动附加 AAC 与 faststart 参数；合并时自动解析绝对路径与 UTF-8 concat 列表，临时目录通过 RAII 清理。
- 新增 `crawler/videoproc.py` 负责定位 `native/videoproc.exe` 与构造命令；`crawler/media.py` 的 `video convert` / `transcode` / `merge` 优先调用 C++ 引擎，exe 缺失或启动失败时自动回退原有纯 Python ffmpeg 流程。
- CLI `video` 扩展 `transcode` 子命令，并为 `convert` / `merge` 增加 `--preset` 与 `--audio-bitrate` 选项；图形界面新增「视频」页（导航顺序「爬取 / 搜索 / 视频 / 设置」），支持添加 / 移除视频、选择输出路径、设置处理参数、开始 / 停止与实时日志。
- 图形界面视频页支持一次选择多个视频进行批量转码 / 转格式：按列表顺序逐个处理，输出文件按输出目录与扩展名生成为 `原名_processed`，自动避免重名与覆盖源文件；单个任务失败后继续处理剩余视频并汇总成功 / 失败数量，停止时终止当前任务并跳过队列。
- 图形界面视频页新增「输出名称」：可自定义输出文件名（不含扩展名，或直接带视频扩展名覆盖输出格式），批量转码支持 `{name}`（原文件名）与 `{index}`（序号）模板，未使用模板时自动追加 `_1`、`_2` 等序号；重名与源文件冲突仍自动避让。
- 视频处理日志自动过滤 ffmpeg 版本横幅与 `frame=` / `size=` 进度行，C++ 引擎与 Python 回退统一使用 `-hide_banner -loglevel error -nostats` 调用 ffmpeg，避免日志刷屏；GUI 按行缓冲输出并在任务结束时刷新剩余内容。
- `native/build.bat` 同步编译 `videoproc.exe`，`CrawlerTool.spec` 自动打包已编译的 `videoproc.exe`；补充 C++ 命令构造、媒体层原生优先与回退、CLI 参数、GUI 视频页及真实转码合并回归用例。

### 修复
- 修复图形界面视频页在窗口较矮时表单控件被压缩重叠的问题：视频页改为滚动区域，各控件保持正常高度并可滚动查看。
- C++ 视频转码 / 合并失败时自动回退到 ffmpeg 重试（`copy` 编码回退时不再附加 `-crf` / `-preset`），并补充失败回退与视频页滚动布局回归用例。
- 视频提前停止或处理失败时删除当前任务未完成的输出文件（关闭窗口停止时同样清理），GUI、媒体层与 C++ 引擎均禁止输出路径与输入视频相同，避免替换覆盖原视频；补充自定义命名、日志过滤、未完成输出清理与防覆盖回归用例。
- `stealth/stealth.js`：删除 `navigator.webdriver` 的自有 getter 伪造，仅删除原型属性，确保 `'webdriver' in navigator` 为 `false`；移除现代 Chrome 140 已不存在的 `chrome.csi` / `chrome.loadTimes` 补丁。
- `stealth/tls_client.cpp`：移除 `Profile` 中未使用的 `accept` / `language` / `chromium` 字段；`Profile` 新增 `sec_ch_ua` / `sec_ch_ua_platform` / `sec_ch_ua_mobile`，`profile` 非空时自动注入并允许 `-H` 覆盖（仅 `chrome` 设置值）；新增 `kChromeHeaderOrder` 按 Chrome 顺序输出请求头，HTTP/1.1 `Host` 由 curl 自动置于首位，HTTP/2 `:authority` 位于第三个伪头。

## 2026-12-24

### 新增
- 图形界面搜索页新增「GitHub Releases」来源与「软件」类型，可搜索 GitHub 仓库并列出各个 Release 版本（显示版本号、预发布标记和当前系统推荐安装包），勾选要下载的版本后直接下载；支持输入 `owner/repo` 或 GitHub Release 链接直接列出所有版本，命令行 `search` 同步支持 `--source github --kind software` 与 `--token`。
- 新增 GitHub Releases 安装包下载：新增 `crawler/github.py` 解析 `owner/repo`、仓库 / Release / tag / 安装包链接，调用 GitHub Releases API 并按系统与架构自动选择安装包（优先 `.exe` / `.msi` / `.dmg` / `.pkg` / `.deb` / `.rpm` / `.AppImage` / `.apk` 等，过滤校验和、签名与 SBOM 等元数据）。
- CLI 新增 `releases` 子命令，支持 `--tag`、`--pre`、`--platform`、`--arch`、`--asset` 正则、`--all-assets`、`--token`（或 `GITHUB_TOKEN` / `GH_TOKEN`）、`--list` 与 `--dry-run`；`auto` 与直接粘贴的 GitHub 仓库 / Release / 安装包链接自动走 GitHub Releases 下载，图形界面爬取页同样支持粘贴 GitHub 链接下载当前系统安装包。
- 补充 GitHub URL 解析、API 请求与错误处理、平台/架构识别与筛选、Token、下载流程、CLI 参数与 `auto` 分流等 20 个回归用例（299 → 319）。

### 修复
- 音乐下载增强 QQ 音乐 Cookie 诊断：新增 Cookie 域名解析，识别 Cookie 文件仅含抖音等其他域名或缺少 `uin` / `fqm_pvqid` 登录字段的情况；Cookie 文件不含 QQ 音乐登录信息时自动尝试浏览器 Cookie 重试，并在失败时提示重新导出 `y.qq.com` Cookie 或检查 VIP / 付费权限；补充域名解析与 QQ 音乐失败提示回归用例。

## 2026-12-23

### 新增
- 搜索页结果列表新增右键菜单：支持打开结果链接、复制链接与单条下载（B 站图文仍使用图片直链下载）；补充右键菜单打开、复制与单条下载回归用例。
- 搜索新增音乐功能：接入网易云音乐搜索，支持搜索歌曲并返回歌名、歌手、专辑、时长、封面与歌曲链接；音乐结果可由图形界面或 `auto` 直接调用现有 yt-dlp 音乐下载流程（含标签与封面）。
- CLI `search` 新增 `--source netease` 与 `--kind music`，并补充音乐类型的中文输出；图形界面搜索页新增「网易云音乐」来源与「音乐」类型筛选、封面预览与下载条目支持。
- 补充网易云音乐搜索解析、错误处理、混合来源搜索、CLI 参数与界面音乐搜索回归用例。
- 音乐搜索新增 QQ 音乐与酷狗音乐：QQ 音乐通过签名接口搜索并批量获取免费歌曲直链，酷狗音乐通过搜索接口获取歌曲并并发解析免费播放直链；结果统一返回歌名、歌手、专辑、时长、封面、歌曲页与音频直链，免费歌曲可直接下载，VIP 或版权受限歌曲保留歌曲页。
- CLI `search` 新增 `--source qq|kugou` 并同步更新帮助文本；图形界面搜索页新增「QQ 音乐」「酷狗音乐」来源、封面预览与直链优先下载，`auto` 对音频响应按音乐流程处理并将 `y.qq.com` 纳入音乐站点识别。
- 补充 QQ 音乐签名与搜索解析、酷狗音乐搜索与直链解析、错误回退、CLI 参数、界面音乐来源与音频直链下载回归用例。

### 修复
- 修复 QQ 音乐歌曲页跳转到 `/n/ryqq_v2/songDetail/` 后 yt-dlp 无法识别的问题：下载前自动规范化回 `/n/ryqq/songDetail/`，并补充回归用例。

## 2026-12-22

### 新增
- 新增搜索功能：通过 B 站、抖音、爱奇艺搜索接口搜索视频与图片，统一返回来源、类型、标题、作者、链接、封面、时长与图片直链等字段；抖音搜索需要登录 Cookie，并给出明确的中文提示。
- CLI 新增 `search` 子命令：支持 `--source all|bilibili|douyin|iqiyi`、`--kind all|video|image`、`--page`、`--limit`、`--json`，以及公共网络参数与 Cookie 文件。
- 图形界面新增「搜索」页：支持关键词与来源/类型筛选、后台线程搜索、结果勾选、全选/取消全选、在线预览（按钮与双击）、清空结果，以及将所选结果直接提交为并发下载任务；B 站图文使用图片直链下载。
- 补充搜索解析、命令行、图形界面搜索与预览下载等回归用例，并同步更新 README。

### 改进
- 搜索页新增右侧封面 / 图片预览面板：随所选项异步加载封面或图片并缩放显示，带内存缓存、请求去重、来源 Referer、失败提示，支持在浏览器打开；补充内联预览加载、缓存、切换与错误处理回归用例。
- 搜索页完善 worker 信号与停止控制：输出与结束处理按 `sender()` 对齐当前 `search_worker`，以 `search_worker is not None` 作为忙碌准入，忽略陈旧信号并避免误删新线程；新增「停止搜索」按钮并纳入 `_stop_crawl`，搜索期间禁用清空结果。
- 图片结果预览优先使用 `image_urls[0]`，支持 WebP 通过 Pillow 兜底解码、加载或解码失败时回退下一候选，以及多图「上一张 / 下一张」分页切换。

### 发布
- 发布 v1.9.0 Windows 双版本：`CrawlerTool-1.9.0-basic.exe`（63,973,746 字节，61.0 MB，SHA256 `B5088814120C2FEDBE937FA0E84A341799C1D0A19CE3B94FEAF8CD90191616A2`；内置 Python 运行时、requests / Pillow / PyQt6 等基础依赖、stealth 组件与原生加速模块，需自行提供 ffmpeg / ffprobe / yt-dlp）与 `CrawlerTool-1.9.0-full.exe`（222,251,378 字节，212.0 MB，SHA256 `C88FEB2CC1F9388ED9FE6727C3B043927BC99734B9A17FE8C58CE747361060FB`；额外内置静态 ffmpeg / ffprobe、yt-dlp，开箱即用）。
- 回归结果：`test_crawler.py` 284 例通过，stealth 82 例通过；两版 exe 均验证 `--version` 输出 1.9.0，且无参数启动后保持运行；基础版 CLI 实测 `search` 搜索返回结果。

## 2026-12-20

### 新增
- 图形界面支持抖音主页作品选择：输入抖音用户主页后先异步获取可下载作品列表，默认全部勾选，可全选、取消全选或自由勾选后仅下载所选作品；`auto` 新增 `--douyin-ids` 指定作品 ID 并跳过主页枚举。
- 图形界面支持 B 站合集 / 多 P 选择：输入合集、多 P 或短链后先展示分集列表，支持全选、取消全选与自由勾选；`auto` 新增 `--bilibili-picks`，可按网址、BV 号或序号仅下载所选分集（配合 `--collection`）。
- 图形界面列表获取与下载均在独立线程中执行，复用现有进度、日志与停止能力；新增抖音与 B 站列表解析、勾选下载、指定作品参数等回归用例。

## 2026-12-20

### 修复
- 打包版无参数启动图形界面时由 PyInstaller `hide_console='hide-early'` 自动隐藏控制台窗口；从已有命令行窗口带参数调用时仍保留该窗口并正常输出 CLI 内容。
- 修复打包版设置目录：冻结环境下 `crawler/gui.py` 将程序目录、任务入口与设置文件统一定位到 exe 同目录，设置保存为同目录 `.crawler_gui_state_v2.json` 并可被下次启动正常读取；后台任务直接调用当前 exe。
- 补充冻结环境路径、子进程命令与打包隐藏控制台配置回归用例。

### 发布
- 发布 v1.8.1 Windows 双版本：`CrawlerTool-1.8.1-basic.exe`（63,909,365 字节，61.0 MB，SHA256 `D0CAEE9B006AE5B62EA5E2C4384CF8970C5203FD3348F0DC827693E9CFF8DA7E`；内置 Python 运行时、requests / Pillow / PyQt6 等基础依赖、stealth 组件与原生加速模块，需自行提供 ffmpeg / ffprobe / yt-dlp）与 `CrawlerTool-1.8.1-full.exe`（222,187,035 字节，211.9 MB，SHA256 `A7921ECA1EA8C33FD0AE5615AAE25381E5227950BEB4093F1C0B8A9E398BD9EF`；额外内置静态 ffmpeg / ffprobe、yt-dlp，开箱即用）。
- 回归结果：`test_crawler.py` 259 例通过，stealth 82 例通过；两版 exe 均验证 `--version` 输出 1.8.1，且无参数启动后在 offscreen 下保持运行；基础版 CLI 在 exe 同目录生成并读取 `crawler_tool_config.json`。

## 2026-12-20

### 新增
- 新增 PyQt6 桌面图形界面（`crawler/gui.py`）：无参数启动 `CrawlerTool.py` 自动打开窗口，传入任意 CLI 参数仍按原命令行方式运行；左侧导航含「爬取 / 设置」分类，右侧详情区切换时带自上而下展开与淡入动画。
- 爬取页支持粘贴网址或整段分享口令（自动提取 URL），回车或点击「确定」提交，`Shift+Enter` 换行；下方实时显示进度条与日志，下载/分析在独立 `QThread` 中通过子进程执行并可随时停止（终止进程树），支持清空日志与打开输出目录。
- 设置页支持 Cookie 字符串 / 文件 / 浏览器来源管理与校验、下载线程数、分块连接数、输出目录、限速、超时、重试、视频/图片/音频格式、仅下载音频、只分析不下载、代理、UA、TLS 与设备指纹、反检测 JS、自定义请求头、调试开关及设置持久化保存。
- 支持蓝白 / 纯白 / 深色主题即时切换；隐藏 Windows 原生白色标题栏，提供可拖动、双击最大化、边缘缩放及最小化 / 最大化 / 关闭按钮的自定义标题栏。
- `test_crawler.py` 图形界面用例覆盖无参数路由到界面、`UrlInput` 回车提交 / `Shift+Enter` 换行、窗口设置与主题动画及状态保存恢复、独立线程执行与停止、无边框标题栏以及打包配置包含 `crawler.gui` 与 PyQt6。

### 变更
- 图形界面模块由根目录 `启动.py` 迁入 `crawler/gui.py`，`crawler/cli.py` 无参数时延迟导入启动；`requirements.txt`、`CrawlerTool.spec` 与 `打包.bat` 同步加入 PyQt6 依赖与检查。
- README 同步更新图形界面说明、依赖清单、项目结构与下载版本。

### 发布
- 发布 v1.8.0 Windows 双版本：`CrawlerTool-1.8.0-basic.exe`（63,907,339 字节，60.9 MB，SHA256 `C8088CD84C28655281B3CBA225E005111E4AB05F8041638ED25623770709C5FB`；内置 Python 运行时、requests / Pillow / PyQt6 等基础依赖、stealth 组件与原生加速模块，需自行提供 ffmpeg / ffprobe / yt-dlp）与 `CrawlerTool-1.8.0-full.exe`（222,186,358 字节，211.9 MB，SHA256 `09AED6C80F503643BA58EA6FDACAF37F698CC886E121F973B8D2F3C5D736543E`；额外内置静态 ffmpeg / ffprobe、yt-dlp，开箱即用）。
- 回归结果：`test_crawler.py` 258 例通过，stealth 82 例通过；两版 exe 均验证 `--version` 输出 1.8.0，且无参数启动后在 offscreen 下保持运行（图形界面正常启动）。

## 2026-12-18

### 新增
- 设备指纹新增 Canvas 指纹伪装：按指纹 seed 对 2D 画布的 `getImageData` / `toDataURL` / `toBlob` 结果加入确定性微弱扰动（每 173 个像素选一个颜色通道 ±1，不透明度不变），同一身份在会话内结果稳定、不同 seed 得到不同画布哈希；默认随 `--fingerprint auto|windows|macos|linux` 开启，`--fingerprint off` 时关闭，也可通过 `Fingerprint(canvas_noise=False, canvas_seed=...)` 单独控制。
- `stealth/test_fingerprint.py` 新增 Canvas 配置随 seed 确定/可关闭、注入脚本覆盖读取与导出路径的用例（67 → 68）。

## 2026-12-17

### 新增
- 抖音下载默认格式统一：图文图片默认转换为 JPG（按 `001.jpg`、`002.jpg` 顺序命名，透明图补白底），视频默认输出 MP4；`auto` 新增 `--image-format jpg|jpeg|png|webp|bmp` 与 `--video-format mp4|mkv|mov|webm|avi|flv|ts` 可自定义转换格式，`images` 支持 `--image-format`，`video download` 支持 `--video-format`（`--container` 别名）。
- 新增图片格式转换模块能力（`crawler/images.py` 的 `normalize_image_format` / `convert_image_file`，基于 Pillow 原子替换输出），视频自定义容器自动选择合适编码（WebM 使用 VP9/Opus，其他容器重编码 H.264/AAC；yt-dlp 分支自动添加合并/重封装或重编码参数）。
- 抖音主页枚举增强：接口检测 `has_more` 提前结束、滚动使用实际可滚动容器、拦截响应体读取失败可重试并兼容 `text/plain` JSON、接口结果不完整或仅有部分结果时自动用无头浏览器补充并合并去重，避免多作品主页识别不全。
- `test_crawler.py` 新增图片格式转换、自定义视频容器/yt-dlp 参数、抖音格式参数传递、主页补全/响应重试/滚动等用例（184 → 195）。

### 发布
- 发布 v1.7.0 Windows 双版本：`CrawlerTool-1.7.0-basic.exe`（35,120,579 字节，33.5 MB，SHA256 `77191A811B0F89D798827DD8ABB0BFBB066DD9AEF724E1E472CBB8077805E13F`；内置 Python 运行时、requests / Pillow 等基础依赖、stealth 组件与原生加速模块，需自行提供 ffmpeg / ffprobe / yt-dlp）与 `CrawlerTool-1.7.0-full.exe`（193,395,395 字节，184.4 MB，SHA256 `59084BF81234B842EFB3B178CED0000D1EA1EFA2673E65A4B75C5C71F666A6C2`；额外内置静态 ffmpeg / ffprobe、yt-dlp，开箱即用）。
- `requirements.txt`、`CrawlerTool.spec` 与 `crawler/core.py` 依赖检查接入 Pillow，打包时自动收集 PIL 支持图片格式转换。

## 2026-12-16

### 新增
- 新增 `crawler/iqiyi.py`：支持 `qy.net` 短链与 `iqiyi.com` 分享页/视频页解析（含规范页 `/v_<slug>.html` 的 qysdk `decodeTvId` slug 解码），调用播放器接口解码 `ev` 获取标题与 HLS 播放列表；`auto` 与 `video download` 自动接入，通过临时 m3u8 交给 ffmpeg 下载并自动清理，支持按标题命名、音频提取与本地 HLS 协议白名单。
- `test_crawler.py` 新增爱奇艺 URL 识别、tvid 提取、`ev` 解码、码流选择、接口请求头（清空 Cookie / Referer）、错误路径、临时播放列表清理与 `auto` 自动分流用例（168 → 177）。
- 新增 `crawler/scanner.py` 与 `crawler/recipes.py`：通用网址扫描会抓取页面与同站 JS，发现候选接口/媒体地址，按 Content-Type、扩展名、文件魔数与 JSON 提取结果探测视频/流媒体/音频/文件，并生成可复用站点配方保存到 `sites/<host>/recipe.json`（支持 `CRAWLER_RECIPES_DIR` / `--recipe-dir`，不保存 Cookie / Authorization）。
- CLI 新增 `scan` 子命令（`--no-save` / `--no-scripts` / `--max-scripts` / `--max-candidates`）；`auto` 与 `video download` 会自动加载并复用匹配的站点配方，通过接口模板重新解析媒体地址/内联 m3u8 后交给 ffmpeg 下载。
- `test_crawler.py` 新增媒体类型识别、候选接口/脚本发现、JSON 媒体提取、扫描保存配方与模板复用、配方脱敏、下载器配方复用与 CLI `scan` / `auto` 配方分流等用例（177 → 184）。

### 发布
- 发布 v1.6.0 Windows 单文件双版本：`CrawlerTool-1.6.0-basic.exe`（28,738,394 字节，27.4 MB；内置 Python 运行时、requests 等基础依赖、stealth 组件与原生加速模块，需自行提供 ffmpeg / ffprobe / yt-dlp）与 `CrawlerTool-1.6.0-full.exe`（187,016,153 字节，178.4 MB；额外内置静态 ffmpeg / ffprobe、yt-dlp，开箱即用）。
- `打包.bat` 与 `CrawlerTool.spec` 支持按 `CRAWLERTOOL_BUNDLE_ASSETS` / `CRAWLERTOOL_EXE_NAME` 分别构建基础版与全依赖版；README 同步说明双版本下载与打包方式。

## 2026-12-15

### 新增
- `crawler/headers.py` 新增参考 Chromium 源码规则（默认身份 Chrome 140）的请求头构造：`accept_language_header` / `expand_language_list`（首项无 q、后续 `q=0.9/0.8` 递减）、`is_potentially_trustworthy`、`sec_fetch_site`、`accept_encoding_header`，以及 `navigation_headers` / `fetch_headers` / `image_headers` / `media_headers`；支持按目标 URL 与 referer/origin 计算 `Sec-Fetch-Site`、仅用户激活导航发送 `Sec-Fetch-User: ?1`、CORS 请求（含 GET/HEAD）带 `Origin` 而非 CORS GET/HEAD 不发 `Origin`、不可信 http 目标不发送 `Sec-Fetch-*` / `sec-ch-*`。
- `crawler/headers.py` 新增 `fetch_headers(mode=...)` 的 `cors` / `no-cors` / `same-origin` 模式；`same_site` 改为 SchemefulSite + Chromium Public Suffix List（含 private/wildcard/exception 规则），随仓库新增 `crawler/effective_tld_names.dat` 并在 `CrawlerTool.spec` 打包 datas；新增 `referrer_policy_from_header` / `compute_referrer`（8 种策略、凭据与 fragment 裁剪、>4096 字节 origin-only、默认 `strict-origin-when-cross-origin`）并接入各请求头构造函数；新增 `compute_method_for_redirect` / `recompute_redirect_headers` 重算跨源/降级重定向后的 `Origin`、body 头、`Referer`、`Sec-Fetch-*` 与 `sec-ch-*`。
- 页面导航（`images`、网页媒体解析、`wasm discover`）接入 `navigation_headers()`；下载器新增 `browser_headers=False` 的 identity 请求路径，不再附加 `Accept-Language` / `sec-ch-ua` / `Sec-Fetch-*` 浏览器伪装头。
- `tls_client.exe` 新增由调用方显式传入浏览器头的模式，不再自动注入 document 导航头；声明 `Accept-Encoding: gzip, deflate, br, zstd` 并可解码 `br/zstd`；`tls_fetch.Session` 头合并改为大小写不敏感去重。
- `test_crawler.py` 新增 `Accept-Language` 生成、`Sec-Fetch-*` 源码规则、可信 URL、`Accept-Encoding` 能力一致性、下载器 identity 不伪装浏览器头、PSL/SchemefulSite、打包数据路径、Referer 策略裁剪、CORS GET Origin 与重定向头重算等用例（158 → 168）；`stealth/test_tls_fetch.py` 新增最终线上请求头断言（curl_cffi/exe 的 `Accept-Encoding` 与解码能力、exe 不伪造导航头、Session 头去重），共 35 → 38。

## 2026-12-14

### 变更
- 新增 `crawler/headers.py`：统一 UA / Referer / Accept / `sec-ch-ua` 的构造，抓取、探测、下载共用；桌面 UA 从 Chrome 131 对齐到 140（与 `stealth/fingerprint.py`、`stealth/profiles.py` 一致），默认请求附带 client hints。
- 自定义 `--ua` 时不再附加 Chrome client hints，避免 UA 与 `sec-ch-ua` 身份矛盾；移动端 UA 保持原值且不发 hints。
- `core.make_session`、`bilibili`、`douyin` 改用统一入口；抖音 6 处移动端请求头收敛为 `mobile_headers()`，Referer 行为不变。
- `test_crawler.py` 新增 `TestHeaders` 6 个用例（桌面/自定义/移动/session/与 stealth 身份一致），总数 149 → 155。

## 2026-12-13

### 新增
- 新增 `native/fastmedia.exe`（C++，纯静态单文件）：单次扫描完成网页图片/视频地址提取，取代 BeautifulSoup + 全页正则的重复解析；544 KB 合成页面实测图片提取约 1.5 s → 0.1 s、视频提取约 1.6 s → 0.05 s。
- 同一模块提供批量 URL 去重与文件名清洗（`name_from_url` / `safe_name`，含 `%XX` 百分号解码与 UTF-8），大批量时启用。
- 语义与 CPython `html.parser` / `urllib.parse` 对齐：属性实体解码（完整 HTML5 实体表，由 `native/gen_entities.py` 生成）、标签与 raw-text 扫描、`urljoin`、`urlparse` 的 `uses_params` 规则、`ntpath.basename`。
- `crawler/native.py` 负责定位 exe（打包后在 `_MEIPASS/native/`）并用 stdin/stdout base64 行协议调用；exe 缺失、超时、返回非零或输入无法保证一致时返回 `None`，调用方回退纯 Python。
- `native/build.bat` 用 msys2 ucrt64 g++ 静态编译；`CrawlerTool.spec` 在存在时自动打包；`.gitignore` 白名单补充 `native/`。
- `test_crawler.py` 新增 `TestNative` 10 个用例（原生/纯 Python 差分、exe 缺失回退、损坏 exe、非法输入），总数 127 → 137。

### 通用 WASM 执行
- 新增 `native/wasmrun.exe`（wasm3 + 自写加载器，纯静态单文件）：执行网页下发的 `.wasm` 导出函数，用于站点请求签名等计算；不在 Python 里重实现站点算法。
- 参数化 ABI：`ptr+len` / 自定义 i32/i64 参数（含 `time_ms`）、C 字符串 / 定长内存 / i32/i64 返回、模块 `malloc`、初始化导出；退出码区分用法错误、加载失败、导入失败。
- 新增 `crawler/wasm.py`：从 HTML/JS 发现 `.wasm`（含 `\/` 转义）、带会话下载并按 SHA256 缓存、纯 Python 解析导入/导出/函数签名、按名字猜候选签名函数、独立进程执行（20 s 硬超时）；任何失败返回 `None` 由调用方回退。
- vendor `native/third_party/wasm3`（MIT，28 个源文件）；`native/build_wasm.bat` 用 msys2 gcc/g++ 静态编译；`CrawlerTool.spec` 在存在时自动打包 `wasmrun.exe`；`.gitignore` 白名单补充 third_party。
- 新增 `wasm` 子命令（`inspect` / `run` / `discover`）与 GUI 入口：可检查本地或 http(s) 模块、列出导出与候选函数、从页面发现模块、按参数化 ABI 执行并格式化输出（`--data/--data-hex/--data-file`、`--args`、`--ret`、`--malloc`、`--ptr`、`--init`、`--exec-timeout`）。
- `test_crawler.py` 新增 `TestWasm` 12 个用例（发现、解析、导入、缓存、缺运行时/损坏模块回退、真实执行、CLI 解析/执行/本地发现），总数 137 → 149。

### 发布
- 发布 v1.5.2 Windows 单文件版 CrawlerTool.exe: 内置 Python 运行时与全部依赖，并打包 `native/fastmedia.exe` 原生加速模块；缺失该模块时仍可正常运行（自动回退纯 Python）。

## 2026-12-12

### 新增
- 新增 `stealth/fingerprint.py`: 生成前后一致的 Windows/macOS/Linux 设备身份 (UA/UA-CH、屏幕、硬件、时区、locale、WebGL、plugins), 参考 Camoufox 的思路; Canvas/Audio 不做噪声、字体跟随宿主系统。
- 无头浏览器 `Browser` 默认 `fingerprint="auto"` (跟随本机系统), 通过 CDP 覆盖时区/locale/设备尺寸/UA, 并注入 `Page.addScriptToEvaluateOnNewDocument` 脚本; `--fingerprint auto|windows|macos|linux|off` 可切换, 图形界面新增"设备指纹"下拉框。
- 抖音单作品默认不再要求 Cookie: 新增 `stealth_bridge.session` (会保持 Cookie 的 stealth 会话), 分享页首次请求由服务端下发匿名 `ttwid`, 同一会话重试即可拿到 `_ROUTER_DATA` 里的作品数据, 无需逆向 `a_bogus`/`X-Bogus`; `tls_fetch.Session` 的 exe 后端会手动累积 `Set-Cookie`。
- 新增通用兜底: 分享页拿不到数据时, 用无头 Edge 打开视频页并捕获页面自己签名的 `aweme/v1/web/aweme/detail` 接口 (`_douyin_detail_headless`), 无需 Cookie、也无需复制/逆向 `a_bogus` 混淆代码; 单作品 CLI 已接线 `--browser-visible` / `--browser-profile` / `--fingerprint`。
- CLI 单作品解析失败前不再直接落入必然 403 的 yt-dlp; 主页批量不再强制 Cookie, 无 Cookie 时直接用无头 Edge 渲染, 被验证拦截时提示 `--browser-visible`。
- 单文件打包包含 `fingerprint.py`; 新增 `stealth/test_fingerprint.py` 12 个离线用例, `stealth/test_browser.py` 增 4 个指纹用例, `test_crawler.py` 增 6 个匿名分享页 + 4 个无头详情用例, `stealth/test_tls_fetch.py` 增 4 个 Cookie 用例 (stealth 合计 64, 主程序 127)。

### 发布
- 发布 v1.5.1 Windows 单文件版 CrawlerTool.exe: 内置 Python 运行时与全部依赖, 包含静态 ffmpeg/ffprobe、yt-dlp、stealth TLS 客户端及其 DLL 和 CA 证书、设备指纹与无头浏览器, 下载后可直接运行, 无需安装 Python 或其它组件。

## 2026-12-11

### 新增
- B 站 CDN 回退: yt-dlp 失败时改用 `playurl` 接口的 `baseUrl` + `backupUrl` 依次下载音视频, 再用 ffmpeg 合并; 绕开连接被拒绝的 PCDN 节点 (如 `mcdn.bilivideo.cn`)。
- `crawler/bilibili.py` 新增 `download_single`, 单视频也走同样的回退链路; `TestBilibiliFallback` 新增 5 个离线用例, 总数 112 → 117。
- 新增 `crawler/bilibili.py`: 解析 B 站单视频、多 P 视频与 UP 主合集, 支持 `b23.tv` 短链。
- `auto` 命令自动识别合集/多 P: 用公开接口展开列表后逐个下载, 输出到 `<合集标题>/01 - 分集标题.mp4`; `--dry-run` 只列清单, `-n` 可并发, `--limit` 可截断。
- 合集列表接口走 `stealth` 桥接 (优先 curl_cffi), 失败自动回退 requests; 无需登录即可读取列表。
- 默认只下载链接指向的那一个视频: 合集内的单集只下该集, 多 P 只下当前 P; 加 `--collection N` 才按合集/多 P 下载, N 为数量, 省略 N 或填 0 表示全部。
- `test_crawler.py` 新增 `TestBilibili` 13 个离线用例 (解析/展开/命名/统计/单视频默认/数量参数), 总数 99 → 112。
- 图形界面 `启动.py` 补齐新参数: 抖音并行数、B 站合集数量 (`--collection`, 留空只下当前视频)、Cookie/自定义头、TLS 指纹后端、无头浏览器反检测 JS、显示浏览器窗口、浏览器配置目录。

## 2026-12-06

### 修复
- `tls_fetch._run_curl_cffi` 重试时 `written` 不再跨次累加; `download()` 改为原子写 (`.part` + `os.replace`, 失败清理临时文件)。
- `tls_client.exe`: `--profile firefox/safari` 不再发送 Chrome 的 `sec-ch-ua*`; 未知 `--profile` 直接报错退出 (退出码 2)。
- `-H` 与内置头同名时只发送一次 (大小写不敏感覆盖); `-i` 跟随重定向时只输出最终响应的头与正文。
- `_http_version_name` 修正 `1 -> http/1.0`; `Response.json()` 兼容 UTF-8 BOM。
- curl_cffi 后端不再忽略 `http1` / `connect_timeout` / `no_compress`。
- `cookie` 参数同时接受 Mapping 与字符串; 多值响应头 (`Set-Cookie`) 不再被逗号合并。
- `--data` 传空字符串时现在会发送空 POST。
- 重试策略区分网络错误与状态码, 指数退避, 支持 `retry_statuses` 覆盖; `connect_timeout` 默认 `max(1, min(timeout, 10))`。

### 新增
- `stealth/profiles.py`: 指纹常量 (UA/请求头/impersonate/连接超时) 集中管理。
- `tls_fetch.Session`: 复用 curl_cffi 连接。
- `stealth/stealth.js`: 补全 `chrome.runtime` / `chrome.app` / `chrome.csi` / `chrome.loadTimes`, 伪造函数带 native `toString`。

### 新增（无头浏览器）
- `stealth/browser.py`: 纯标准库 CDP 无头浏览器, 支持 `goto/evaluate/html/scroll`、`wait_for`、`click/fill/type_text/press`、`screenshot`、Cookie 注入、网络响应拦截 (`capture`/`wait_capture`)、桌面 Chrome UA 覆盖与 `challenge()` 验证码检测。
- 抖音主页枚举优先拦截 `/aweme/post` 的 JSON 正文 (`_aweme_items_from_json`), 失败回退 DOM 解析; 命中验证码时直接提示, 不再长时间空等。
- 无头浏览器支持持久化 `profile_dir` (关闭不删除)、`disable_gpu=False` 与 `extra_args` 自定义 Chromium 参数。
- 注入抖音主页前过滤过期/环境相关的安全 Cookie (`bd_ticket*`、`UIFID*`、`s_v_web_id`、`web_sign_token`、`__ac_*` 等), 避免新 profile 与旧 Cookie 不匹配触发验证页。
- 新增 `--browser-visible` (显示窗口手动过验证) 与 `--browser-profile DIR` (持久配置目录)。
- `challenge()` 改为按元素可见性判断, 不可见的验证码容器不再误报。
- 新增 `stealth/test_browser.py` 13 个离线用例 (用 stub CDP 验证交互、验证码检测与启动选项)。

### 测试
- `stealth/test_tls_fetch.py` 重写为 31 个离线用例 (最后响应头、多值 Set-Cookie、原子下载、重试策略、Session)。

## 2026-12-05

### 新增
- 主程序接入 stealth: 新增 crawler/stealth.py 桥接层, 抖音分享页解析、网页图片抓取、图片下载、ffmpeg 失败后的 HTTP 回退均可走 curl_cffi / tls_client.exe, 失败自动回退 requests。
- 新增 --stealth {auto,curl_cffi,exe,off} (默认 auto) 与 --stealth-js (默认关); 环境变量 CRAWLER_STEALTH=off 可全局关闭。
- `stealth/tls_fetch.py` 增加 curl_cffi 后端：`fetch` / `download` 新增 `backend="auto" | "curl_cffi" | "exe"`，默认 `auto`（装了 curl_cffi 就用它，失败自动回退 exe）。
- curl_cffi 使用 BoringSSL，能发送 GREASE、扩展顺序与 HTTP/2 指纹与 Chrome 一致，可过严格的 JA3/JA4 校验；`impersonate` 默认 `chrome136` / `firefox135` / `safari184`，可显式覆盖。
- 自编译的 `tls_client.exe` 保留为无 Python 依赖的独立后端。

### 修复
- `stealth/tls_client.cpp`：`--meta` 与 `[tls]` 摘要改为在每次收到新响应块时重新读取 TLS 信息，跟随重定向后记录的是最终连接的版本/套件/ALPN，不再停留在第一次握手。
- `-i -o` 不再把正文全量读入内存：正文先流式写入临时文件，结束后按“响应头 + 正文”拼接；`--head` 配 `-o` 时不再生成 0 字节文件。
- `stealth/tls_fetch.py`：子进程超时按 `timeout * (retries + 1) + 15` 估算；`download()` 先把目标路径转成绝对路径。
- `build.bat` 链接参数精简为 `-lcurl -lssl -lcrypto`（去掉未直接使用的 nghttp2/ws2_32 等）。
- `build.bat` 编译后自动把 exe 依赖的 18 个 msys2 DLL 复制到同目录（约 14 MB），修复直接运行时报 `Could not use specified SSL cipher`：PATH 里其它软件自带的 `libcurl-4.dll` 基于 OpenSSL 3，不支持 `X25519MLKEM768`；复制后 Windows 优先加载同目录 DLL，无需设置 PATH。

### 测试
- `stealth/test_tls_fetch.py` 增至 19 个离线用例（超时余量、相对路径解析、curl_cffi 后端、impersonate 覆盖、auto 回退）。

## 2026-12-04

### 修复
- 抖音视频下载在系统 DNS 解析不了 CDN 域名（`*.douyinvod.com` / `*.ydycdn.cn` 等）时自动回退：新增 `crawler/dns.py`，用 DNS over HTTPS 解析后由 HTTP 客户端流式下载到临时文件，再交给 ffmpeg 转码，完成后清理临时文件；不修改系统 hosts/DNS。
- 回退只在 ffmpeg 直连失败且地址是 http(s) 直链时触发，m3u8 与 yt-dlp 流程不受影响。

### 新增
- `stealth/` 独立工具目录：用 msys2 g++ 编译的 TLS 指纹客户端（`tls_client.cpp` / `build.bat` / `tls_fetch.py`），对齐 Chrome 的 TLS 1.2 套件、曲线顺序与 HTTP/2 头，并附 `stealth.js` 无头浏览器反检测脚本。

### 说明
- TLS 客户端增强：新增 `-D`（只写最终响应头）、`--meta`（机器可读结果）、`--head`、`--retry`、`--connect-timeout`、`--no-compress`；`-o` 改为流式落盘，大文件不进内存；TLS 版本/套件改为在响应头回调中捕获，修复传输结束后取不到 `SSL*` 的问题。
- `tls_fetch.py` 重写：`fetch()` / `download()` / `Response.text/.json()`，按 `--meta` 与 `-D` 解析状态、URL、响应头；新增 10 个离线用例。
- OpenSSL 无法发送 GREASE、也不能调整扩展顺序，JA3/JA4 哈希与 Chrome 不完全一致；需要逐字节一致时得换 BoringSSL（如 curl-impersonate）。
- **暂未接入主程序**：`crawler/` 与 `CrawlerTool.py` 保持拆分后的可用版本，不使用 `stealth/` 的任何代码。

### 测试
- `stealth/test_tls_fetch.py` 10 个离线用例、主程序 85 个用例全部通过。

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
