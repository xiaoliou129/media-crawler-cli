#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CrawlerTool - 通用下载 / 爬虫 CLI 工具 (Windows + Python 3.14)
-------------------------------------------------------------
功能:
  1. auto    自动分析网址: 判断是文件下载、视频/音频、图片还是网页媒体爬取, 自动选择策略
             (也可直接 python CrawlerTool.py <网址> 使用; 抖音可直接粘贴分享口令/短链,
              视频按标题保存为 mp4, 图文作品按标题建目录下载全部无水印图片;
              抖音主页可配合 --douyin-limit 批量下载, 列表接口需签名,
              会自动用无头 Edge 注入 Cookie 并滚动加载, 不弹窗不占鼠标)
  2. file    通用文件下载器: 动态分块、校验续传、直接落盘、限速、进度条、自定义 Header/Cookie/代理
  3. images  图片批量下载: 解析网页中的图片链接并并发下载, 支持尺寸/扩展名过滤
  4. video   视频/音频下载与处理: 直链/m3u8 用桌面 ffmpeg 下载合并转码, 也可调用 yt-dlp
             - download  下载 (ffmpeg 或 yt-dlp)
             - merge     合并多个视频 (concat)
             - convert   转码 / 缩放 / 去音频
             - audio     提取音频 (mp3/m4a/wav)
             - info      ffprobe 查看媒体信息
  5. music   音乐下载: 单曲/专辑/播放列表, 自动提取音频并写入标签/封面
             (YouTube Music、SoundCloud、Bandcamp、Mixcloud 等 yt-dlp 支持的站点)
  6. config  查看 / 设置 ffmpeg、ffprobe、ffplay 路径 (默认自动探测桌面 ffmpeg 文件夹)
  7. deps    检查第三方库是否齐全 (只检查, 不自动安装)
  8. scan    通用网址扫描: 抓取页面与同站 JS, 发现并探测接口/媒体地址 (视频/流媒体/音频/文件),
             找到后按站点保存可复用配方 sites/<host>/recipe.json, auto 会自动复用

依赖策略: 只检测不自动安装, 便于打包。首次使用请先运行:
         python -m pip install -r requirements.txt
ffmpeg 策略: 优先使用桌面 ffmpeg-8.1.2-essentials_build/bin 中的程序, 其次 PATH, 也可手动配置。
接口约定: file/images/video/music 共用 download() 统一下载入口与 DownloadOptions/DownloadResult,
         网络参数 (-H/--cookie/--proxy/--timeout/--retries/--ua/--speed-limit) 在所有下载命令中一致。

代码结构: 具体实现在 crawler/ 包里 (core/downloader/images/media/cookies/douyin/web/scanner/recipes/cli),
         本文件只保留入口, 并重导出全部符号以兼容旧用法 (import CrawlerTool as ct)。

用法示例见文件末尾或运行: python CrawlerTool.py --help
"""

from __future__ import annotations

import sys as _sys

# Windows 控制台默认 GBK, 强制 UTF-8 输出避免中文乱码
for _stream in (_sys.stdout, _sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

# 供测试/调用方 patch 的模块对象 (与各子模块共享同一实例)
import shutil  # noqa: E402,F401
import subprocess  # noqa: E402,F401
import sys  # noqa: E402,F401
import tempfile  # noqa: E402,F401
import time  # noqa: E402,F401

from crawler.core import *  # noqa: E402,F401,F403
from crawler.downloader import *  # noqa: E402,F401,F403
from crawler.images import *  # noqa: E402,F401,F403
from crawler.media import *  # noqa: E402,F401,F403
from crawler.cookies import *  # noqa: E402,F401,F403
from crawler.douyin import *  # noqa: E402,F401,F403
from crawler.web import *  # noqa: E402,F401,F403
from crawler import wasm  # noqa: E402,F401
from crawler.cli import *  # noqa: E402,F401,F403
from crawler.search import *  # noqa: E402,F401,F403


if __name__ == "__main__":
    sys.exit(main())
