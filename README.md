# CrawlerTool

一个 Windows 下使用的 Python 命令行下载 / 爬虫工具，支持文件、图片、视频/音频和音乐的批量下载，内置多线程断点续传与 ffmpeg 处理。

> **免责声明**：本项目仅供个人学习网络协议、研究 HTTP 与媒体处理技术使用。请勿用于商业用途、批量抓取或侵犯他人版权。使用本工具产生的任何后果由使用者自行承担，作者不对任何滥用行为负责。

## 功能

- **auto** 自动分析网址，判断是文件、图片、视频/音频还是网页媒体，自动选择下载策略
- **file** 多线程分块下载，支持断点续传、状态校验、限速、进度条、自定义 Header / Cookie / 代理
- **images** 解析网页中的图片链接并并发下载，支持扩展名和最小尺寸过滤
- **video** 视频/音频下载与处理
  - `download` 下载（ffmpeg 直链 / m3u8，或 yt-dlp）
  - `merge` 合并多个视频
  - `convert` 转码 / 缩放 / 去音频
  - `audio` 提取音频（mp3 / m4a / wav / flac）
  - `info` 用 ffprobe 查看媒体信息
- **music** 通过 yt-dlp 下载音乐，自动提取音频并写入标签和封面
- **config** 查看 / 设置 ffmpeg、ffprobe、ffplay 路径
- **deps** 检查第三方依赖是否齐全（只检查，不自动安装）

## 环境要求

- Windows 10 / 11
- Python 3.10+
- ffmpeg、ffprobe（视频/音频/音乐功能需要）
- 可选：yt-dlp（下载视频站点、音乐时需要）

## 安装

```bash
git clone <https://github.com/xiaoliou129/Description>
cd crawler-tool
python -m pip install -r requirements.txt
```

依赖清单（`requirements.txt`）：

```
requests
beautifulsoup4
tqdm
urllib3
yt-dlp
```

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

# 合并视频
python CrawlerTool.py video merge a.mp4 b.mp4 -o D:\v\out.mp4 --reencode

# 查看媒体信息
python CrawlerTool.py video info D:\v\movie.mp4
```

## 常用参数

| 参数 | 说明 |
| :--- | :--- |
| `-o, --output` | 输出目录或文件 |
| `-H, --header` | 自定义 HTTP 头，可多次使用 |
| `--cookie` | Cookie 字符串 |
| `--cookies-file` | Cookie 文件（Netscape 或浏览器导出的 JSON） |
| `--proxy` | 代理，如 `http://127.0.0.1:7890` |
| `--timeout` | 超时秒数，默认 30 |
| `--retries` | 失败重试次数，默认 3 |
| `--ua` | 自定义 User-Agent |
| `--speed-limit` | 限速，如 `500K` / `2M` / `1.5MB` |
| `--dry-run` | 只分析，不下载 |

## 关于 Cookie

部分站点（例如需要登录才能访问的内容）需要用户自己提供 Cookie。本工具不内置任何账号信息，也不会自动上传 Cookie。

- 优先使用 `--cookies-from-browser <浏览器名>`（需先完全退出浏览器）
- 或使用浏览器扩展导出 `cookies.txt` / JSON，通过 `--cookies-file` 传入


## 注意事项

- 本工具不处理 DRM 内容（如 Spotify、Apple Music、Tidal）。
- 平台接口和页面结构可能变化，相关功能可能随时失效，属于正常现象。
- 请遵守目标网站的服务条款和当地法律法规，仅下载你有权访问和保存的内容。

## License

MIT