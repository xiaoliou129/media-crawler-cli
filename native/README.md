# native

`fastmedia.exe` 是可选的原生加速模块，用 C++ 重写 CrawlerTool 里的两个 CPU 热点：

- 从 HTML 提取图片 / 视频地址（`extract_image_urls`、`extract_video_urls`）；
- 大批量 URL 的文件名清洗与去重（`name_from_url`、`safe_name` 的语义）。

`crawler/native.py` 负责调用；exe 缺失、超时、返回非零退出码或输入无法保证
语义一致时一律返回 `None`，调用方自动回退纯 Python 实现。因此这个目录不参与
运行也没关系，只是大页面会慢一些。

`videoproc.exe` 是 C++ 编写的视频处理引擎，负责调度外部 `ffmpeg` 完成转码、转格式与合并：

- `convert` / `transcode`：指定编码、CRF、预设、缩放宽高、帧率、音频码率或去除音轨，输出扩展名决定目标格式；
- `merge`：按顺序合并多个视频，支持 `--reencode`（先逐个转为临时 `.ts` 再 concat）与 `--preset`，输出 `.mp4` / `.mov` / `.m4a` 时自动处理 AAC 与 faststart。

引擎会以 `-hide_banner -loglevel error -nostats` 调用 ffmpeg 避免进度刷屏，拒绝输出路径与输入视频相同，并在转码 / 合并失败时删除未完成的输出文件。

`crawler/videoproc.py` 负责定位 exe 与构造命令，`crawler/media.py` 优先调用它；exe 缺失或启动失败时自动回退纯 Python 的 ffmpeg 流程。`ffmpeg.exe` 需通过 `--ffmpeg`、`FFMPEG_PATH`、PATH 或程序配置提供。

## 构建

需要 msys2 的 ucrt64 g++（与 `stealth/build.bat` 相同）：

```bat
native\build.bat
```

产物 `fastmedia.exe`、`videoproc.exe` 都是静态链接的单文件（无 DLL 依赖），不进 git；
`CrawlerTool.spec` 检测到它们时会一起打进 `CrawlerTool.exe`。

## 修改语义时

`entities.h` 由脚本从 CPython 的实体表生成，不要手改：

```bat
python native\gen_entities.py
native\build.bat
```

`test_crawler.py` 的 `TestNative` 会在 exe 存在时逐项对比原生与纯 Python 的输出。

## 协议

`fastmedia.exe <img|vid|names|nurls>`，stdin 两行 base64（meta、payload），
stdout 每行一个 base64 结果；meta / payload 内部用 `\n` 分隔字段。

| 命令 | meta 字段 | payload | 输出 |
|---|---|---|---|
| `img` | `base_url`、`allow_file`(0/1)、扫描扩展名、保留扩展名 | HTML | 图片 URL |
| `vid` | `base_url`、扫描扩展名 | HTML | 视频/音频 URL |
| `names` | `fallback` | 原始文件名 | 清洗后的文件名 |
| `nurls` | `fallback` | URL | URL 对应的文件名 |

退出码：`0` 成功，`2` 用法或编码错误，`3` 无法保证与 Python 一致（请回退）。
