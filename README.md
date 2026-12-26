# CrawlerTool

一个 Windows 下使用的 Python 命令行下载 / 爬虫工具，支持文件、图片、视频/音频和音乐的批量下载，内置多线程断点续传与 ffmpeg 处理。


## 下载即用版

到 [Releases](https://github.com/xiaoliou129/media-crawler-cli/releases) 下载对应版本即可直接运行，无需安装 Python：

- **全依赖版**（`CrawlerTool-1.9.0-full.exe`，推荐）：内置 Python 运行时、requests / Pillow / PyQt6 等依赖、静态 ffmpeg/ffprobe、yt-dlp、stealth TLS 客户端及其 DLL 和 CA 证书，下载后可直接使用全部功能。
- **基础版**（`CrawlerTool-1.9.0-basic.exe`）：只内置 Python 运行时与 requests / Pillow / PyQt6 等基础依赖，体积更小；需要视频/音乐下载时自行把 `ffmpeg.exe`、`ffprobe.exe`、`yt-dlp.exe` 放到 exe 同目录或 PATH 中。

单文件首次启动时会解压到临时目录，体积较大、启动稍慢属于正常现象。

```bat
CrawlerTool-full.exe --help
CrawlerTool-full.exe auto "https://www.bilibili.com/video/BV..."
CrawlerTool-full.exe scan "https://example.com/watch/12345"
```

## 功能

- **auto** 自动分析网址，判断是文件、图片、视频/音频还是网页媒体，自动选择下载策略
  - 抖音：直接粘贴分享口令或短链（`v.douyin.com/...`）即可；图片默认转为 JPG、视频默认转为 MP4，可用 `--image-format` / `--video-format` 指定其他格式
  - 抖音主页：加 `--douyin-limit N` 批量下载该用户作品（无头 Edge 注入 Cookie 并自动滚动加载，不弹窗、不占鼠标）
  - GitHub Releases：粘贴仓库或 Release 链接即可自动选择并下载当前系统/架构的安装包
- **releases** 通过 GitHub Releases 下载软件安装包：支持 `owner/repo`、仓库 / Release / 安装包链接，自动匹配 Windows / macOS / Linux / Android / iOS 与 x64 / arm64 / x86 安装包，支持 tag、预发布、资产名称正则、仅列出与私有仓库 Token
- **file** 多线程分块下载，支持断点续传、状态校验、限速、进度条、自定义 Header / Cookie / 代理
- **images** 解析网页中的图片链接并并发下载，支持扩展名和最小尺寸过滤
- **video** 视频/音频下载与处理（转码、转格式、合并由 C++ 引擎 `native/videoproc.exe` 调度 ffmpeg 完成）
  - `download` 下载（ffmpeg 直链 / m3u8，或 yt-dlp）
  - `merge` 合并多个视频（支持 `--reencode` 与 `--preset`）
  - `convert` / `transcode` 转码 / 转格式 / 缩放 / 调整帧率 / 去音频 / 设置音频码率
  - `audio` 提取音频（mp3 / m4a / wav / flac）
  - `info` 用 ffprobe 查看媒体信息
- **search** 通过 B 站、抖音、爱奇艺、网易云音乐、QQ 音乐、酷狗音乐搜索接口搜索视频、图片和音乐，通过 GitHub Releases 搜索仓库并列出可下载版本（`--source` 选择来源，`--kind` 选择视频/图片/音乐/软件，`--token` 提供 GitHub Token，`--json` 输出可解析结果）；抖音搜索需在设置中提供 Cookie，音乐结果可直接交给 `auto` / 音乐下载（QQ 音乐与酷狗音乐自动解析免费歌曲直链，VIP 或版权受限歌曲会回退到歌曲页）
- **music** 通过 yt-dlp 下载音乐，自动提取音频并写入标签和封面
- **config** 查看 / 设置 ffmpeg、ffprobe、ffplay 路径
- **deps** 检查第三方依赖是否齐全（只检查，不自动安装）
- **启动更新检查** 每次启动图形界面或交互式命令行时检查 yt-dlp 与 ffprobe 是否有新版（数据源为 GitHub Releases），发现新版会提示并询问是否下载到 `CrawlerTool_Data/bin` 文件夹；下载后的 `yt-dlp.exe` / `ffprobe.exe` 优先于内置版本生效，设置环境变量 `CRAWLER_NO_UPDATE_CHECK=1` 可关闭检查
- **图形界面** 不传参数运行时自动启动 PyQt6 桌面界面：左侧导航切换「爬取 / 搜索 / 视频 / 设置」，右侧详情区带自上而下切换动画；爬取页支持粘贴网址或分享口令、回车或点击确定开始，实时显示下载进度与日志，下载/分析在独立线程运行并可随时停止；输入抖音主页或 B 站合集 / 多 P 链接时先展示可下载作品列表，可全选、取消全选或自由勾选后仅下载所选视频，粘贴 GitHub 仓库或 Release 链接会自动下载当前系统安装包；搜索页可按关键词在 B 站 / 抖音 / 爱奇艺 / 网易云音乐 / QQ 音乐 / 酷狗音乐搜索视频、图片与音乐，也可选择 GitHub Releases / 软件搜索仓库并列出各个 Release 版本（显示版本号、预发布标记与当前系统推荐安装包，可勾选要下载的版本后直接下载）；支持停止搜索、搜索中禁止清空；右侧内置封面 / 图片预览面板（异步加载并缓存，选择结果即显示，图片结果优先展示原图并支持 WebP 兜底解码与上一张/下一张切换），支持全选/取消全选、在浏览器打开、双击预览、结果列表右键菜单（打开 / 复制链接 / 单条下载）以及将勾选结果直接加入并发下载；视频页可一次选择多个视频：转码 / 转格式时逐个批量处理并按输出目录与扩展名生成 `原名_processed` 文件，也可在「输出名称」中自定义文件名或使用 `{name}` / `{index}` 模板；合并时按列表顺序拼接；支持编码、CRF、预设、缩放宽高、帧率、去音轨、音频码率与合并前重新编码等选项；日志自动过滤 ffmpeg 进度与横幅避免刷屏，提前停止或失败会删除未完成的输出，并禁止输出覆盖输入视频；设置页可按网站管理 Cookie（一次导入多个 Cookie 文件并按域名自动识别网站，支持通用 / 抖音 / 哔哩哔哩 / 爱奇艺 / 网易云音乐 / QQ 音乐 / 酷狗音乐，可在网站下拉框或已配置列表中切换对应 Cookie）、下载线程数、分块连接数、输出目录、限速、超时、重试、视频/图片/音频格式、代理、UA、TLS 与设备指纹、自定义请求头及调试开关，配置自动保存；支持蓝白 / 纯白 / 深色主题即时切换与自定义无边框标题栏

## 环境要求

- Windows 10 / 11
- Python 3.10+
- ffmpeg、ffprobe（视频/音频/音乐功能需要）
- 可选：yt-dlp（下载视频站点、音乐时需要）

## 安装

```bash
git clone https://github.com/xiaoliou129/media-crawler-cli.git
cd media-crawler-cli
python -m pip install -r requirements.txt
```

也可以不传任何参数直接运行 `CrawlerTool.py` 打开 PyQt6 图形界面（依赖已包含在 `requirements.txt` 中）；传入命令行参数（如 `--help`、`--version` 或网址）时继续使用 CLI。

依赖清单（`requirements.txt`）：

```
requests
beautifulsoup4
tqdm
urllib3
pillow
yt-dlp
PyQt6
```

## 项目结构

`CrawlerTool.py` 只是入口，具体实现拆在 `crawler/` 包里，方便按功能维护：

```
crawler/
├── core.py        路径/常量、通用工具、ffmpeg 定位、DownloadOptions / download()
├── downloader.py  文件下载引擎（分块、续传、限速）与 file 子命令
├── images.py      网页图片提取、并发下载与 images 子命令
├── media.py       视频/音频（ffmpeg、yt-dlp）与 video / music 子命令
├── updater.py     启动时检查 yt-dlp / ffprobe 更新并下载安装
├── videoproc.py   C++ 视频处理引擎 (native/videoproc.exe) 的调用与命令构造
├── cookies.py     Cookie 文件转换与解析
├── headers.py     统一浏览器身份与请求头 (UA / Referer / sec-ch-ua)
├── douyin.py      抖音解析、图文/视频下载、主页无头浏览器枚举
├── iqiyi.py       爱奇艺 / qy.net 分享页与视频页播放接口解析
├── search.py      B 站 / 抖音 / 爱奇艺 / 网易云 / QQ 音乐 / 酷狗音乐搜索接口与统一结果解析
├── github.py      GitHub Releases 解析、安装包筛选与下载
├── scanner.py     通用网址扫描: 页面/JS 候选接口发现、媒体探测与类型识别
├── recipes.py     站点配方保存、URL 模板匹配与接口解析复用
├── web.py         网页类型探测与页面媒体提取
├── native.py      可选原生加速 (native/fastmedia.exe) 的调用与回退
├── wasm.py        通用 WASM 执行引擎 (发现/缓存/解析/调用 native/wasmrun.exe)
├── gui.py         PyQt6 图形界面（导航、爬取/搜索/视频/设置页、主题与独立工作线程）
└── cli.py         config / deps / auto / releases / scan / search 子命令、参数解析与 main()
```

`native/` 存放 C++ 加速与原生处理模块（`fastmedia.cpp`、`videoproc.cpp`、`build.bat`、生成的实体表）与可选的 WASM 运行时：

```
native/
├── fastmedia.cpp  单次扫描的 HTML 媒体提取、URL 去重、文件名清洗
├── videoproc.cpp  C++ 视频转码 / 转格式 / 合并引擎（调度 ffmpeg）
├── entities.h     由 gen_entities.py 从 Python 实体表生成
├── gen_entities.py
├── build.bat      msys2 g++ 静态编译 (产物 fastmedia.exe / videoproc.exe 不进 git)
├── wasmrun.cpp    WASM 模块加载/调用器 (wasm3 + 参数化 ABI)
├── build_wasm.bat 编译 wasm3 与 wasmrun.exe (产物不进 git)
└── third_party/
    └── wasm3/      MIT 许可的 WASM 解释器源码
```

`CrawlerTool.py` 会重导出所有符号，`import CrawlerTool as ct` 的旧用法仍然可用。

## 打包成 exe

不想装 Python 时，可以用 PyInstaller 打包成单文件 exe，分为基础版和全依赖版：

```bash
python -m pip install pyinstaller
# 基础版: 不内置 ffmpeg / ffprobe / yt-dlp
set CRAWLERTOOL_BUNDLE_ASSETS=0
set CRAWLERTOOL_EXE_NAME=CrawlerTool-basic
python -m PyInstaller --noconfirm --clean --distpath dist --workpath build\basic CrawlerTool.spec
# 全依赖版: 需要先把 ffmpeg.exe / ffprobe.exe / yt-dlp.exe 放到 build_assets\
set CRAWLERTOOL_BUNDLE_ASSETS=1
set CRAWLERTOOL_EXE_NAME=CrawlerTool-full
python -m PyInstaller --noconfirm --clean --distpath dist --workpath build\full CrawlerTool.spec
```

或直接运行 `打包.bat`（默认同时生成两版），也可指定 `打包.bat basic` / `打包.bat full`，完成后得到 `dist\CrawlerTool-basic.exe` 和 `dist\CrawlerTool-full.exe`。

打包版说明：

- 两版都不需要安装 Python，`requests` / `beautifulsoup4` / `tqdm` / `urllib3` / Pillow / PyQt6、stealth 组件与 CA 证书、原生加速模块均已内置；
- **基础版**不内置 `yt-dlp`、`ffmpeg`：需要时把 `yt-dlp.exe`、`ffmpeg.exe`（及 `ffprobe.exe`）放到 exe 同目录，或放在 PATH；
- **全依赖版**会把 `build_assets\` 下的 `ffmpeg.exe`、`ffprobe.exe`、`yt-dlp.exe` 一起打进 exe，下载后可直接使用；
- `native/fastmedia.exe` 若已编译会一起打包（提速 HTML 解析）；没有也不影响使用；
- `native/videoproc.exe` 若已编译会一起打包（C++ 视频转码 / 转格式 / 合并）；没有或运行失败时自动回退纯 Python ffmpeg 流程；
- `native/wasmrun.exe` 若已编译也会一起打包（通用 WASM 执行）；没有时相关功能自动跳过；
- 配置文件与版本信息生成在程序目录下的 `CrawlerTool_Data` 文件夹（`crawler_tool_config.json`、`version.json`、`.crawler_gui_state_v2.json`，Cookie 文件自动复制到其 `cookies` 子文件夹，下载的工具更新保存在 `bin` 子文件夹），启动时自动创建并迁移旧的 `crawler_tool_config.json` / GUI 状态文件与外部 Cookie 文件，换电脑拷贝整个 `dist` 目录即可；
- 双击运行时加 `--wait` 可避免窗口一闪而过，例如 `CrawlerTool-full.exe --help --wait`。

## 自动检查工具更新

程序每次启动都会在后台检查 yt-dlp 与 ffprobe 是否有新版：yt-dlp 从 `yt-dlp/yt-dlp` 获取最新 `yt-dlp.exe`，ffprobe 从 `GyanD/codexffmpeg` 获取最新 essentials 压缩包并提取 `bin/ffprobe.exe`。图形界面会在窗口打开后弹窗询问是否下载，交互式命令行会在启动后提示输入 `y` / `N`；下载采用临时文件原子替换，保存到程序目录下的 `CrawlerTool_Data/bin` 文件夹，并自动让配置中的旧 ffprobe 路径指向新文件。离线、超时或检查失败时静默跳过，不影响正常使用；设置环境变量 `CRAWLER_NO_UPDATE_CHECK=1` 可关闭启动检查。

## 配置 ffmpeg

首次使用建议先配置 ffmpeg 路径：

```bash
python CrawlerTool.py config --autodetect
```

也可以手动指定：

```bash
python CrawlerTool.py config --ffmpeg "C:\path\to\ffmpeg.exe" --ffprobe "C:\path\to\ffprobe.exe" --ffplay "C:\path\to\ffplay.exe"
```

查看当前配置：

```bash
python CrawlerTool.py config
```

## 下载失败自动回退

部分网络环境下系统 DNS 解析不了抖音 CDN（如 `*.douyinvod.com`、`*.ydycdn.cn`），ffmpeg 会报 `Failed to resolve hostname`。工具会自动改为：

1. 用 DNS over HTTPS 解析域名（默认 `223.5.5.5`，备用 `1.12.12.12` / `8.8.8.8` / `1.1.1.1`）；
2. 用 HTTP 客户端流式下载到临时文件；
3. 再交给 ffmpeg 转码，完成后删除临时文件。

只影响当前进程，不修改系统 hosts 或 DNS 设置。触发时日志会出现：

```text
[提示] ffmpeg 直连失败, 改用 HTTP 客户端 (DoH 解析) 下载后转码 ...
[下载] HTTP 回退完成 (31.0 MB)。
```

## 快速开始

```bash
# 自动分析网址（文件 / 图片 / 视频 / 网页媒体）
python CrawlerTool.py auto "https://example.com/xxx" -o D:\out

# 直接传网址，等价于 auto
python CrawlerTool.py "https://example.com/xxx"

# 只分析类型，不下载
python CrawlerTool.py "https://example.com/a.mp4" --dry-run

# 多线程下载大文件
python CrawlerTool.py file "https://example.com/big.zip" -n 16 --speed-limit 2M -o D:\down

# 批量下载网页图片
python CrawlerTool.py images "https://example.com/album" -o D:\pics -n 12

# 下载 m3u8 视频
python CrawlerTool.py video download "https://example.com/a.m3u8" -o D:\v --name movie

# 只提取音频
python CrawlerTool.py video download "URL" --audio-only --audio-format mp3

# 下载音乐（YouTube Music / SoundCloud / Bandcamp 等）
python CrawlerTool.py music "https://soundcloud.com/artist/track" -o D:\music

# 从 GitHub Releases 下载当前系统安装包
python CrawlerTool.py releases owner/repo -o D:\down

# 直接粘贴 GitHub Release 链接，等价于 auto
python CrawlerTool.py "https://github.com/owner/repo/releases/latest" -o D:\down

# 搜索 GitHub 仓库并列出所有可下载版本
python CrawlerTool.py search owner/repo --source github --kind software

# 转码 / 转换格式（输出扩展名决定目标格式）
python CrawlerTool.py video convert D:\v\a.mp4 -o D:\v\a.webm --codec libvpx-vp9 --crf 30 --preset fast --width 1280 --fps 30 --no-audio

# transcode 是 convert 的别名
python CrawlerTool.py video transcode D:\v\a.mkv -o D:\v\a.mp4 --codec libx264 --crf 23 --audio-bitrate 192k

# 合并视频
python CrawlerTool.py video merge a.mp4 b.mp4 -o D:\v\out.mp4 --reencode --preset fast

# 查看媒体信息
python CrawlerTool.py video info D:\v\movie.mp4
```

## GitHub Releases 下载软件安装包

`releases` 子命令会调用 GitHub Releases API，读取最新正式版或指定 tag 的资产列表，根据当前系统自动选择安装包并交给多线程断点续传下载器。`auto` 与直接粘贴链接也会识别 GitHub 仓库 / Release / 安装包地址：

```bat
# 直接给 owner/repo，自动选择当前系统与架构的安装包
python CrawlerTool.py releases owner/repo -o D:\down

# 仓库、Releases 页、指定 tag 或安装包直链都可识别
python CrawlerTool.py releases "https://github.com/owner/repo/releases" -o D:\down
python CrawlerTool.py auto "https://github.com/owner/repo/releases/tag/v1.2.3" -o D:\down
python CrawlerTool.py "https://github.com/owner/repo/releases/download/v1.2.3/App-Setup.exe" -o D:\down

# 列出资产而不下载，或只分析会选择哪个安装包
python CrawlerTool.py releases owner/repo --list
python CrawlerTool.py releases owner/repo --dry-run

# 筛选平台、架构、tag 与安装包名称（正则）
python CrawlerTool.py releases owner/repo --platform windows --arch x64 --tag v1.2.3
python CrawlerTool.py releases owner/repo --platform any --asset "\.(msi|zip)$" --all-assets
python CrawlerTool.py releases owner/repo --pre

# 私有仓库或触发 API 速率限制时提供 Token（也可设置 GITHUB_TOKEN / GH_TOKEN）
python CrawlerTool.py releases owner/repo --token ghp_xxx
```

说明：

- 支持目标格式：`owner/repo`、`github.com/owner/repo`、仓库 / Releases / `releases/latest` / `releases/tag/<tag>` / `releases/download/<tag>/<asset>` 链接；一次可传多个目标。
- 默认自动识别本机平台（windows / macos / linux / android / ios）与架构（x64 / arm64 / x86），优先选择 `.exe` / `.msi` / `.dmg` / `.pkg` / `.deb` / `.rpm` / `.AppImage` / `.apk` 等安装包，并跳过校验和、签名、SBOM 等元数据资产；找不到精确匹配时会回退到通用或当前平台未知的资产。可用 `--platform auto|windows|macos|linux|android|ios|any`、`--arch auto|x64|arm64|x86|any` 自定义。
- `--asset` 使用不区分大小写的正则筛选资产名称；`--all-assets` 下载所有匹配 / 符合平台架构的资产，否则只选评分最高的一个。`--pre` 在未指定 tag 时允许选择预发布版本。
- 下载复用现有文件下载器：支持 `-o`、`-n/--parts`、`--speed-limit`、`--proxy`、`--timeout`、`--retries`、`-H`、`--cookie`、`--keep-parts` 与断点续传。
- 图形界面爬取页可直接粘贴 GitHub 仓库或 Release 链接，后台会调用 `auto` 自动选择并下载当前系统安装包。
- 图形界面搜索页来源选择「GitHub Releases」、类型选择「软件」，可输入关键词搜索多个仓库，或输入 `owner/repo`、仓库 / Release 链接直接列出该仓库的全部版本（含预发布版），每个版本显示版本号与当前系统推荐安装包；勾选版本后点击下载即可只下载所选版本。
- 命令行搜索版本：`python CrawlerTool.py search owner/repo --source github --kind software`，支持 `--json` 循环处理结果，或通过 `GITHUB_TOKEN` / `GH_TOKEN` / `--token` 访问私有仓库。

## 抖音

```bash
# 视频 / 图文（可直接粘贴整段分享口令，会自动取出其中的短链）
# 单个作品不需要 Cookie：程序用匿名会话访问分享页，靠服务端下发的 ttwid 取数据
python CrawlerTool.py "7.48 复制打开抖音... https://v.douyin.com/xxxx/ ..." -o D:\douyin

# 也可以显式带上 Cookie（作品被风控时更稳）
python CrawlerTool.py "7.48 复制打开抖音... https://v.douyin.com/xxxx/ ..." --cookies-file douyin.json -o D:\douyin

# 已知作品链接（同样不需要 Cookie）
python CrawlerTool.py "https://www.douyin.com/video/7704881215769155441"

# 主页批量（0 或留空 = 全部）
python CrawlerTool.py auto "https://www.douyin.com/user/<sec_uid>" --cookies-file douyin.json --douyin-limit 40

# 只列出主页作品，不下载
python CrawlerTool.py auto "https://www.douyin.com/user/<sec_uid>" --cookies-file douyin.json --dry-run

# 只下载指定作品（逗号分隔的作品 ID；图形界面勾选后也使用此参数）
python CrawlerTool.py auto "https://www.douyin.com/user/<sec_uid>" --douyin-ids 7704881215769155441,7704881215769155442
```

说明：

- 单个作品默认无需 Cookie：先走匿名分享页（服务端下发 `ttwid`，同一会话重试即可拿数据）；分享页拿不到时，自动用无头 Edge 打开视频页，捕获页面**自己签名**的 `aweme/v1/web/aweme/detail` 接口（不复制/不逆向混淆的 `a_bogus` 代码）。`--stealth off` 时这两级都不可用，会回退到 Cookie / yt-dlp。
- 作品被风控或需要更高权限时，仍建议提供 Cookie（`--cookies-file` 或 `--cookie`）。
- 图文作品会按标题建目录，图片按 `001.jpg`、`002.jpg` 顺序命名并默认统一转为 JPG（用 Pillow 转换，透明区域补白底）；视频默认输出 MP4，必要时自动转码/重封装。可用 `--image-format jpg|png|webp|bmp`、`--video-format mp4|mkv|mov|webm|avi|flv|ts` 指定输出格式，例如 `--image-format png --video-format webm`；`images` 子命令也支持 `--image-format`，`video download` 支持 `--video-format`（`--container` 别名）。
- 主页批量不强制 Cookie：有 Cookie 先走接口；没有或接口失败时，用无头 Edge 渲染主页并滚动加载，不弹窗、不占用鼠标。被安全验证拦截时加 `--browser-visible` 手动过一次（结果保存在 `--browser-profile`）。`--douyin-limit` 控制数量，`--videos-only` / `--audio-only` 可跳过图文作品。
- 图形界面输入抖音主页后先获取作品列表并展示标题，默认全部勾选，可全选、取消全选或自由选择后点击「下载所选」；后台仅下载勾选的作品。
- 主页作品超过 8 个时自动开启多线程并行下载（默认 4 个，`--douyin-workers N` 可调，`0` 为串行）。
- 单个作品失败不会中断整批，最后会汇总成功数量。
- 视频下载时若系统 DNS 解析不了 CDN，会自动走 DoH + HTTP 回退（见「下载失败自动回退」）。

## Bilibili 合集

支持三种链接：单个视频、多 P 视频、UP 主合集，也能自动跟随 `b23.tv` 短链。

```bat
# 合集页（推荐，一次下载全部）
python CrawlerTool.py auto "https://space.bilibili.com/<mid>/channel/collectiondetail?sid=<sid>"

# 合集里的任意一集：默认只下这一集
python CrawlerTool.py auto "https://www.bilibili.com/video/BV1xxxxxxxxx"

# 想把合集一起下，加 --collection N（N 为下载数量，省略 N 或填 0 = 全部）
python CrawlerTool.py auto "https://www.bilibili.com/video/BV1xxxxxxxxx" --collection 10
python CrawlerTool.py auto "https://www.bilibili.com/video/BV1xxxxxxxxx" --collection 0

# 多 P 视频：默认只下第 1 P；?p=2 指定第 2 P；--collection 下载全部 P
python CrawlerTool.py auto "https://www.bilibili.com/video/BV1xxxxxxxxx?p=2"

# 先看会下哪些，不实际下载
python CrawlerTool.py auto "https://www.bilibili.com/video/BV1xxxxxxxxx" --dry-run

# 并发下载 3 个分集
python CrawlerTool.py auto "https://space.bilibili.com/<mid>/channel/collectiondetail?sid=<sid>" -n 3

# 只下载合集里指定的几集（逗号分隔的网址、BV 号或序号）
python CrawlerTool.py auto "https://space.bilibili.com/<mid>/channel/collectiondetail?sid=<sid>" --collection --bilibili-picks 1,3
```

说明：

- 输出目录为 `<合集标题>/01 - 分集标题.mp4`，按合集顺序编号。
- 只用公开接口读取列表（`view` / `seasons_archives_list`），不需要登录；清晰度受账号权限限制，未登录通常最高 720P。
- 默认只下载链接指向的那一个视频，即使它属于合集/多 P 也不自动展开。
- 加 `--collection N` 才按合集/多 P 下载，N 为下载数量：省略 N 或 `N=0` 表示全部。合集页链接本身总是展开。
- 单个视频（非合集、非多 P）保持原有行为，直接交给 yt-dlp。
- CDN 节点不可用（例如 PCDN 节点拒绝连接）导致 yt-dlp 失败时，会自动改用 `playurl` 接口返回的备用 CDN 地址下载并合并，不会因为某个节点失效就整体失败。
- `--limit N` 可只取前 N 个分集（未加 `--collection` 时生效），`--dry-run` 只打印列表。
- `--bilibili-picks` 可按网址、BV 号或序号仅下载选中的分集（需配合 `--collection`）；图形界面输入合集 / 多 P 链接后会先展示列表，默认全部勾选，可全选、取消全选或自由选择后点击「下载所选」。

## 爱奇艺 / qy.net 分享页

支持 `qy.net` 短链、`m.iqiyi.com/mp/sharePlay.html`、`www.iqiyi.com/playShare.html` 与 `www.iqiyi.com/v_*.html` 等爱奇艺分享页/视频页，`auto` 和 `video download` 会自动改用播放接口解析，不再依赖已失效的旧版 yt-dlp 提取器：

```bat
python CrawlerTool.py auto "https://qy.net/06KpGnu-37?vfrm=pcw_album_auto"

# 直接下载视频地址，或只提取音频
python CrawlerTool.py video download "https://www.iqiyi.com/v_1hlt1pm6aeg.html" --audio-only
```

说明：

- 新版规范页 `/v_<slug>.html` 的 tvid 按页面 qysdk `decodeTvId` 规则（base36 XOR）解码；播放器接口获取标题与 HLS 播放列表，临时 m3u8 交给 ffmpeg 下载后会自动清理；未指定 `--name` 时使用视频标题命名。
- 播放接口请求会临时清空 Cookie 以获取内联 m3u8；公开视频无需登录，VIP、付费或受地区/版权限制的内容可能解析失败。
- 解析失败时会自动回退到原有 ffmpeg/yt-dlp 下载流程。

## 通用网址扫描与站点配方

不想为每个新网站单独写解析代码时，可先用 `scan` 扫描页面和同站 JS，自动发现候选接口 / 媒体地址并验证响应是否为视频、流媒体、音频或文件；找到后会在程序目录 `sites/<host>/recipe.json` 保存一份可复用配方，后续 `auto` / `video download` 遇到匹配的新网址会自动复用：

```bat
python CrawlerTool.py scan "https://example.com/watch/12345"

# 只扫描验证，不保存配方；或指定配方根目录 / 限制抓取范围
python CrawlerTool.py scan "https://example.com/watch/12345" --no-save
python CrawlerTool.py scan "https://example.com/watch/12345" --recipe-dir D:\recipes --max-scripts 4 --max-candidates 20

# 之后直接 auto 新的同站视频页，会自动加载配方解析并下载
python CrawlerTool.py auto "https://example.com/watch/67890"
```

说明：

- 扫描器只做只读 GET 探测，不调用修改类接口；通过 Content-Type、扩展名、文件魔数和 JSON 递归查找识别媒体地址与内联 m3u8。
- 配方按站点 host 分文件夹保存，包含 URL 匹配规则、接口模板、JSON 提取路径和媒体类型，不保存 Cookie / Authorization 等凭据；复用时使用当前命令提供的会话与 `--cookie` / `-H`。
- 可用环境变量 `CRAWLER_RECIPES_DIR` 或 `--recipe-dir` 修改配方根目录；登录后才能访问的页面可配合 `--cookie` / `-H` 扫描。

## 常用参数

| 参数 | 说明 |
| :--- | :--- |
| `-o, --output` | 输出目录或文件 |
| `-H, --header` | 自定义 HTTP 头，可多次使用 |
| `--cookie` | Cookie 字符串（通用，未匹配到对应网站配置时使用） |
| `--cookies-file` | Cookie 文件（Netscape 或浏览器导出的 JSON） |
| `--cookie-profile SITE=COOKIE` | 按网站设置 Cookie 字符串，可多次使用，如 `--cookie-profile douyin="a=1; b=2"` |
| `--cookie-profile-file SITE=PATH` | 按网站指定 Cookie 文件，可多次使用，如 `--cookie-profile-file bilibili=bili.txt` |
| `--cookie-profile-browser SITE=BROWSER` | 按网站指定浏览器 Cookie 来源，可多次使用，如 `--cookie-profile-browser douyin=edge` |
| `--proxy` | 代理，如 `http://127.0.0.1:7890` |
| `--timeout` | 超时秒数，默认 30 |
| `--retries` | 失败重试次数，默认 3 |
| `--ua` | 自定义 User-Agent |
| `--speed-limit` | 限速，如 `500K` / `2M` / `1.5MB` |
| `--stealth` | TLS 指纹后端：`auto` / `curl_cffi` / `exe` / `off` |
| `--stealth-js` | 无头浏览器注入反检测 JS（默认关） |
| `--browser-visible` | 显示无头浏览器窗口，便于手动完成验证 |
| `--browser-profile DIR` | 浏览器配置目录（复用 Cookie/登录态，默认 `%LOCALAPPDATA%\CrawlerTool\browser-profile`） |
| `--fingerprint` | 设备指纹：`auto`（默认，跟随本机系统）/ `windows` / `macos` / `linux` / `off`；开启时包含按 seed 稳定的 Canvas 指纹扰动 |
| `--dry-run` | 只分析，不下载 |

## 统一请求头

`crawler/headers.py` 是 UA / Referer / Accept / `sec-ch-ua` 的统一出处：

- 桌面默认 Chrome 140，与 `stealth/fingerprint.py`、`stealth/profiles.py` 的浏览器身份一致，并附带 client hints；
- 抖音等移动页面使用移动 Safari UA，不附带桌面 client hints；
- `--ua` 自定义 UA 时不再附加 Chrome client hints，避免身份矛盾；
- 请求头行为以 Chromium 150.0.7871.181 源码为准：`Accept-Language` 按 `net/http/http_util.cc` 规则生成（首项无 q，后续 `q=0.9`、`0.8` 递减，无重复 q）；`Sec-Fetch-*` 仅对 potentially trustworthy 目标发送（https/wss、localhost 等），`Sec-Fetch-User: ?1` 仅在用户激活导航时发送，`Sec-Fetch-Site` 由目标与 referer/origin 的 URL chain 关系计算（none/same-origin/same-site/cross-site）；普通 http 目标不发送 `Sec-Fetch-*` / `sec-ch-*`；`Upgrade-Insecure-Requests` 仅导航请求添加；`same_site` 按 SchemefulSite 比较（scheme 敏感、端口不参与），使用 `crawler/effective_tld_names.dat` 的 Chromium 150 Public Suffix List（含 private 段，已加入 `CrawlerTool.spec` 打包 datas）；
- `Accept` 按资源类型构造（document/image/style/script/Fetch/media），其中精确字符串因裁剪后的 Chromium 150 源码树缺少实现文件而标记为“待验证”，目前沿用现有客户端值；
- `fetch_headers(mode=...)` 支持 `cors`（默认）/ `no-cors` / `same-origin`：CORS 请求按 `SetCrossOriginAccessControl` 即使在 GET/HEAD 也带 `Origin`（可由 `origin` 或 `referer` 推导，支持 `null`），非 CORS GET/HEAD 按 `NeedsHTTPOrigin` 不发 `Origin`，POST/PUT 等带 `Origin`；页面导航（`images`、网页解析、`wasm discover`）使用 `navigation_headers()`；
- `Referer` 按 Chromium 150 `ComputeReferrerForPolicy` / `ReferrerPolicyFromHeader` 裁剪：去除凭据与 fragment、超过 4096 字节裁剪为 origin-only、支持 8 种策略（默认 `strict-origin-when-cross-origin`），各请求头构造函数支持 `referrer_policy=` 覆盖；`recompute_redirect_headers()` 按 `redirect_info.cc` / `redirect_util.cc` / `url_loader.cc` 重算跨源或跨 scheme 重定向后的方法相关 body 头、`Origin: null`、`Referer`、`Sec-Fetch-*` 与 `sec-ch-*`；
- 下载器保持 `Accept-Encoding: identity` 以便续传，且 `browser_headers=False` 不附加 `Accept-Language` / `sec-ch-ua` / `Sec-Fetch-*` 等浏览器伪装头；
- `Accept-Encoding` 与解码能力一致：普通 `requests` 仅声明 `gzip, deflate`（未安装 `brotli` / `zstandard` 时不会声明 `br/zstd`）；`curl_cffi` / 自编译 `stealth/tls_client.exe` 按内置 libcurl 能力声明并可解压 `br/zstd`；`Range` 请求使用 `identity`；
- `stealth/tls_client.exe` 的 `chrome` profile 自动附加 `sec-ch-ua` / `sec-ch-ua-mobile` / `sec-ch-ua-platform`（`-H` 可覆盖），并按 Chrome 顺序 `kChromeHeaderOrder` 输出请求头；HTTP/1.1 下 curl 自动生成的 `Host` 位于首位，HTTP/2 下 `:authority` 位于第三个伪头（`:method`、`:scheme` 之后）；
- 站点差异只通过 `referer` / `origin` / `extra` 传入，模块本身不含站点逻辑。

## TLS 指纹与反检测（可选）

主程序内置 stealth 桥接，默认 `--stealth auto`：

| 取值 | 行为 |
|---|---|
| `auto`（默认） | 装了 `curl_cffi` 就用它（BoringSSL，JA3/JA4 与 Chrome 一致）；否则用自编译的 `stealth/tls_client.exe`；都不可用时回退普通 `requests` |
| `curl_cffi` | 强制用 curl_cffi |
| `exe` | 强制用 `stealth/tls_client.exe` |
| `off` | 完全关闭，行为与旧版一致 |

```bat
CrawlerTool.py auto "https://..." --stealth curl_cffi
CrawlerTool.py auto "https://..." --stealth off
```

生效范围：抖音分享页解析、网页图片抓取、图片下载、ffmpeg 失败后的 HTTP 回退。
任何一步失败都会自动回退 `requests`，不会让原本能下的任务失败。

抖音主页枚举使用内置无头浏览器（`stealth/browser.py`，纯 CDP，无需 Playwright）：
优先拦截页面自己的 `/aweme/post` JSON，失败回退 DOM 解析。
`--stealth-js` 可注入 `stealth/stealth.js` 增强反检测（默认关闭）。
无头浏览器默认 `--fingerprint auto`，按宿主系统生成前后一致的 UA/UA-CH、屏幕、时区、
WebGL 与 Canvas 指纹；Canvas 的 2D 读取/导出扰动由指纹 seed 决定（同一身份稳定、
不同 seed 不同），`--fingerprint off` 时整体关闭。

被抖音要求安全验证时，可加 `--browser-visible` 弹出窗口手动完成一次验证，
登录态与验证结果会保存在 `--browser-profile` 目录里供后续复用。

设置环境变量 `CRAWLER_STEALTH=off` 可全局强制关闭，测试即用此方式避免联网。

## 原生加速模块（可选）

`native/fastmedia.exe` 用 C++ 重写了两个 CPU 热点，纯 Python 路径始终保留：

- 网页图片/视频地址提取：一次扫描取代 BeautifulSoup + 全页正则的重复解析；
- 批量 URL 去重与文件名清洗（`name_from_url` / `safe_name`），仅在大批量时启用。

编译（需要 msys2 ucrt64 的 g++，与 `stealth/build.bat` 相同）：

```bat
native\build.bat
```

产物 `native/fastmedia.exe` 是纯静态单文件，无 DLL 依赖，不进 git。打包时若存在会自动打进
`CrawlerTool.exe`；缺失、超时或运行出错时自动回退纯 Python，功能不受影响。

实测 544 KB 合成页面：图片提取约 1.5 s → 0.1 s，视频提取约 1.6 s → 0.05 s（机器不同会有差异）。

## 通用 WASM 执行（可选）

有些站点把签名/解密逻辑编译成 WebAssembly，由页面在运行时加载。`crawler/wasm.py` +
`native/wasmrun.exe` 提供站点无关的执行能力：

- 从页面/脚本中发现 `.wasm` 地址（含 `https:\/\/` 转义与相对路径）；
- 用现有会话下载，按内容 SHA256 缓存到 `%LOCALAPPDATA%\CrawlerTool\wasm`；
- 纯 Python 解析导入/导出/函数签名，按名字给出候选签名函数；
- 在独立进程中调用导出函数：支持 `ptr+len` 或自定义参数、C 字符串 / 定长内存 /
  i32/i64 返回、模块自己的 `malloc`、初始化函数；
- 运行时缺失、模块不兼容、导入无法解析、执行崩溃或超时都会返回 `None`，调用方可回退
  到无头浏览器等既有方案。

编译（wasm3 源码已放在 `native/third_party/wasm3`，MIT 许可）：

```bat
native\build_wasm.bat
```

产物 `native/wasmrun.exe` 同样是纯静态单文件，不进 git，打包时存在即自动打入。

Python 用法示例：

```python
from crawler import wasm

urls = wasm.discover(page_html, page_url)
module = wasm.fetch_module(urls[0], session)
desc = wasm.describe(module)
print(wasm.candidate_exports(desc))

sig = wasm.run_text(
    module, "sign", "input",
    args="bytes", ret="cstr", malloc_export="malloc",
)
```

命令行用法（模块可以是本地 `.wasm`，也可以是 http(s) 地址）：

```bat
CrawlerTool.py wasm inspect app.wasm
CrawlerTool.py wasm inspect https://example.com/app.wasm
CrawlerTool.py wasm discover https://example.com/page --describe
CrawlerTool.py wasm run app.wasm --export sign --data "hello" --ret cstr
CrawlerTool.py wasm run app.wasm --export hash --data-hex 00ff --ret i32
```

WASM 相关功能通过命令行 `wasm` 子命令使用（`inspect` / `run` / `discover`）。

模块的调用约定因站而异，`run()` 只负责执行、不猜参数语义；站点适配通过
`export` / `args` / `ret` / `malloc_export` / `input_ptr` / `init` 描述，不需要改 C++。
下载的模块按不可信代码处理：独立进程、硬超时，wasm3 环境不暴露文件/网络等宿主能力。
仅用于公开内容的请求签名，不用于 DRM 或付费内容解密。


## 关于 Cookie

部分站点（例如需要登录才能访问的内容）需要用户自己提供 Cookie。本工具不内置任何账号信息，也不会自动上传 Cookie。

- 图形界面设置页支持一次导入多个 Cookie 文件并按 Cookie 域名 / 文件名自动识别站点（通用 / 抖音 / 哔哩哔哩 / 爱奇艺 / 网易云音乐 / QQ 音乐 / 酷狗音乐），在「已配置网站」列表中切换即可编辑对应网站的 Cookie 字符串、文件或浏览器来源；爬取与搜索时会按网址 / 搜索来源自动使用匹配网站的 Cookie，未配置对应网站时回退通用 Cookie。
- 命令行可用 `--cookie-profile SITE=COOKIE`、`--cookie-profile-file SITE=PATH`、`--cookie-profile-browser SITE=BROWSER` 为不同网站分别配置 Cookie（可重复多次）；`auto` 按网址域名、`search` 按搜索来源自动选取对应配置，未匹配时回退 `--cookie` / `--cookies-file` 通用配置。
- 抖音等自研解析的站点：单个作品会先尝试匿名解析（分享页自动下发 `ttwid`）；失败时可用 `--cookies-file`（浏览器导出的 JSON 或 `cookies.txt`）或 `--cookie "name=value; ..."`；主页批量仍需 Cookie
- yt-dlp 相关命令（视频站 / 音乐）：可用 `--cookies-from-browser edge`（需先完全退出浏览器），或同样用 `--cookies-file`
- QQ 音乐歌曲页：登录后可下载的歌曲需要包含 `y.qq.com` / `qq.com` 的登录 Cookie（如 `uin`、`fqm_pvqid`）；仅含抖音等其他站点的 Cookie 文件无法用于 QQ 音乐。VIP / 付费单曲还需要账号具备对应会员权限或已购买；程序检测到 Cookie 文件缺少 QQ 音乐登录信息时会自动尝试浏览器 Cookie 并输出中文排查提示


## 注意事项

- 本工具不处理 DRM 内容（如 Spotify、Apple Music、Tidal）。
- 平台接口和页面结构可能变化，相关功能可能随时失效，属于正常现象。
- 请遵守目标网站的服务条款和当地法律法规，仅下载你有权访问和保存的内容。

> **免责声明**：本项目仅供个人学习网络协议、研究 HTTP 与媒体处理技术使用。请勿用于商业用途、批量抓取或侵犯他人版权。使用本工具产生的任何后果由使用者自行承担，作者不对任何滥用行为负责。

## License

MIT
