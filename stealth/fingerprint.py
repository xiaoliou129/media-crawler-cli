"""设备指纹: 生成一台"前后一致"的虚拟设备, 供无头 Chromium 使用。

参考 Camoufox 的思路 (https://github.com/daijro/camoufox):
- 真正难被识别的不是加噪声, 而是所有字段互相自洽;
  例如 UA 说是 Windows, platform 却是 MacIntel, 屏幕 4K 但 WebGL 是手机 GPU,
  这种矛盾比"不伪装"更容易被判定为机器人。
- Canvas 默认加入按指纹 seed 确定的微弱像素扰动 (每张图约 1/173 的像素
  单通道 ±1, 不透明度通道不变), 使同一身份在会话内保持稳定、不同 seed
  产生不同画布哈希; 可用 ``canvas_noise=False`` 关闭。Audio 默认不做噪声。
- 字体不伪造。Camoufox 会打包一整套目标系统字体; 我们默认使用宿主系统
  (Windows) 的真实字体, 因此身份选择跟随宿主 OS 才自洽。

与 Camoufox 的差异:
- Camoufox 在 Firefox C++ 层改写 WebRTC/字体/时区; 这里只能通过 CDP +
  JS 注入实现, 所以时区/语言交给 CDP (``Emulation.setTimezoneOverride`` /
  ``Emulation.setLocaleOverride``), 其余字段用注入脚本覆盖。
- 不处理 WebRTC 的 srflx 地址: 它暴露的公网 IP 与 HTTP 请求相同,
  对爬虫不构成额外泄漏, 却容易破坏视频站点, 因此保持原生行为。

用法::

    from stealth.fingerprint import generate
    fp = generate("windows", seed=42)
    fp.to_js()           # 注入脚本
    fp.user_agent        # 与脚本一致的 UA
"""

from __future__ import annotations

import json
import random
import sys
from dataclasses import dataclass, field
from typing import Any

__all__ = ["Fingerprint", "generate", "host_os", "resolve"]

try:
    from crawler.headers import CHROME_VERSION as _HEADERS_CHROME_VERSION
except ImportError:  # 直接运行 stealth 目录下的脚本时无项目根路径
    _HEADERS_CHROME_VERSION = None

CHROME_VERSION = _HEADERS_CHROME_VERSION or "140.0.0.0"
CHROME_MAJOR = CHROME_VERSION.split(".")[0]

_UA_WINDOWS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    f"(KHTML, like Gecko) Chrome/{CHROME_VERSION} Safari/537.36"
)
_UA_MACOS = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    f"(KHTML, like Gecko) Chrome/{CHROME_VERSION} Safari/537.36"
)
_UA_LINUX = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    f"(KHTML, like Gecko) Chrome/{CHROME_VERSION} Safari/537.36"
)

_GPU = {
    "windows": [
        (
            "Google Inc. (Intel)",
            "ANGLE (Intel, Intel(R) UHD Graphics 630 (0x00003E9B) "
            "Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),
        (
            "Google Inc. (NVIDIA)",
            "ANGLE (NVIDIA, NVIDIA GeForce GTX 1660 SUPER (0x000021C4) "
            "Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),
        (
            "Google Inc. (AMD)",
            "ANGLE (AMD, AMD Radeon RX 6600 (0x000073FF) "
            "Direct3D11 vs_5_0 ps_5_0, D3D11)",
        ),
    ],
    "macos": [
        (
            "Google Inc. (Apple)",
            "ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Pro, Unspecified Version)",
        ),
        (
            "Google Inc. (Apple)",
            "ANGLE (Apple, ANGLE Metal Renderer: Apple M2, Unspecified Version)",
        ),
    ],
    "linux": [
        (
            "Google Inc. (Intel)",
            "ANGLE (Intel, Mesa Intel(R) UHD Graphics 620 (KBL GT2), OpenGL 4.6)",
        ),
        (
            "Google Inc. (AMD)",
            "ANGLE (AMD, AMD Radeon RX 6600 (RADV NAVI23), OpenGL 4.6)",
        ),
    ],
}

_SCREENS = {
    "windows": [
        {"width": 1920, "height": 1080, "dpr": 1.0},
        {"width": 2560, "height": 1440, "dpr": 1.0},
        {"width": 1536, "height": 864, "dpr": 1.25},
    ],
    "macos": [
        {"width": 1728, "height": 1117, "dpr": 2.0},
        {"width": 1512, "height": 982, "dpr": 2.0},
    ],
    "linux": [
        {"width": 1920, "height": 1080, "dpr": 1.0},
        {"width": 2560, "height": 1440, "dpr": 1.0},
    ],
}

_HARDWARE = {
    "windows": [8, 12, 16],
    "macos": [8, 10],
    "linux": [8, 16],
}


@dataclass
class Fingerprint:
    """一台虚拟设备的完整身份; 所有字段必须互相自洽。"""

    os_name: str = "windows"
    user_agent: str = _UA_WINDOWS
    platform: str = "Win32"
    vendor: str = "Google Inc."
    languages: list[str] = field(default_factory=lambda: ["zh-CN", "zh", "en"])
    timezone: str = "Asia/Shanghai"
    locale: str = "zh-CN"

    screen_width: int = 1920
    screen_height: int = 1080
    avail_width: int = 1920
    avail_height: int = 1040
    device_scale_factor: float = 1.0
    color_depth: int = 24
    pixel_depth: int = 24

    hardware_concurrency: int = 12
    device_memory: int = 8

    webgl_vendor: str = "Google Inc. (Intel)"
    webgl_renderer: str = (
        "ANGLE (Intel, Intel(R) UHD Graphics 630 (0x00003E9B) "
        "Direct3D11 vs_5_0 ps_5_0, D3D11)"
    )
    webgl_params: dict[int, int] = field(default_factory=dict)

    plugins: list[str] = field(default_factory=list)
    canvas_noise: bool = True
    canvas_seed: int = 0

    def __post_init__(self) -> None:
        if not self.webgl_params:
            # 常见桌面 GPU 的保守值; 只填会被 JS 直接读取的几项。
            self.webgl_params = {
                3379: 16384,   # MAX_TEXTURE_SIZE
                34024: 16384,  # MAX_RENDERBUFFER_SIZE
                34921: 16,     # MAX_VERTEX_ATTRIBS
                36347: 1024,   # MAX_VERTEX_UNIFORM_VECTORS
                36348: 30,     # MAX_VARYING_VECTORS
                35660: 16,     # MAX_VERTEX_TEXTURE_IMAGE_UNITS
                35661: 32,     # MAX_COMBINED_TEXTURE_IMAGE_UNITS
            }
        if not self.plugins:
            self.plugins = [
                "PDF Viewer",
                "Chrome PDF Viewer",
                "Chromium PDF Viewer",
                "Microsoft Edge PDF Viewer",
                "WebKit built-in PDF",
            ]

    # ------------------------------------------------------------------ 派生值
    @property
    def language(self) -> str:
        return self.languages[0]

    @property
    def accept_language(self) -> str:
        parts = []
        for index, lang in enumerate(self.languages):
            parts.append(lang if index == 0 else f"{lang};q={max(0.1, 1 - index / 10):.1f}")
        return ",".join(parts)

    @property
    def ua_brands(self) -> list[dict[str, str]]:
        return [
            {"brand": "Chromium", "version": CHROME_MAJOR},
            {"brand": "Not=A?Brand", "version": "24"},
            {"brand": "Google Chrome", "version": CHROME_MAJOR},
        ]

    @property
    def ua_full_version_list(self) -> list[dict[str, str]]:
        return [
            {"brand": "Chromium", "version": CHROME_VERSION},
            {"brand": "Not=A?Brand", "version": "24.0.0.0"},
            {"brand": "Google Chrome", "version": CHROME_VERSION},
        ]

    @property
    def ua_platform(self) -> str:
        return {"windows": "Windows", "macos": "macOS", "linux": "Linux"}.get(
            self.os_name, "Windows"
        )

    @property
    def ua_platform_version(self) -> str:
        return {
            "windows": "15.0.0",
            "macos": "14.5.0",
            "linux": "6.5.0",
        }.get(self.os_name, "15.0.0")

    @property
    def ua_architecture(self) -> str:
        return "arm" if self.os_name == "macos" else "x86"

    @property
    def ua_metadata(self) -> dict[str, Any]:
        """CDP ``Network.setUserAgentOverride`` 需要的 userAgentMetadata。"""
        return {
            "brands": self.ua_brands,
            "fullVersionList": self.ua_full_version_list,
            "fullVersion": CHROME_VERSION,
            "platform": self.ua_platform,
            "platformVersion": self.ua_platform_version,
            "architecture": self.ua_architecture,
            "model": "",
            "mobile": False,
            "bitness": "64",
            "wow64": False,
        }

    def as_dict(self) -> dict[str, Any]:
        data = {
            "os": self.os_name,
            "ua": self.user_agent,
            "platform": self.platform,
            "vendor": self.vendor,
            "languages": self.languages,
            "timezone": self.timezone,
            "locale": self.locale,
            "screen": {
                "width": self.screen_width,
                "height": self.screen_height,
                "availWidth": self.avail_width,
                "availHeight": self.avail_height,
                "dpr": self.device_scale_factor,
                "colorDepth": self.color_depth,
                "pixelDepth": self.pixel_depth,
            },
            "hardwareConcurrency": self.hardware_concurrency,
            "deviceMemory": self.device_memory,
            "webgl": {
                "vendor": self.webgl_vendor,
                "renderer": self.webgl_renderer,
                "params": {str(key): value for key, value in self.webgl_params.items()},
            },
            "plugins": self.plugins,
            "canvas": {
                "enabled": bool(self.canvas_noise),
                "seed": int(self.canvas_seed),
            },
            "brands": self.ua_brands,
            "fullVersionList": self.ua_full_version_list,
            "uaPlatform": self.ua_platform,
            "uaPlatformVersion": self.ua_platform_version,
        }
        return data

    # ------------------------------------------------------------------ 注入脚本
    def to_js(self) -> str:
        """生成可用 ``Page.addScriptToEvaluateOnNewDocument`` 注入的脚本。"""
        fp_json = json.dumps(self.as_dict(), ensure_ascii=False)
        return _SCRIPT.replace("__FP_JSON__", fp_json)


_SCRIPT = r"""
(() => {
  "use strict";
  const FP = __FP_JSON__;
  const g = typeof window !== "undefined" ? window : globalThis;

  const define = (obj, prop, getter) => {
    try {
      Object.defineProperty(obj, prop, {
        get: getter,
        configurable: true,
        enumerable: true,
      });
    } catch (e) {}
  };
  const native = (fn, name) => {
    try {
      Object.defineProperty(fn, "name", { value: name, configurable: true });
      fn.toString = function () { return "function " + name + "() { [native code] }"; };
    } catch (e) {}
    return fn;
  };
  const value = (v) => () => v;

  // ---------------- navigator ----------------
  const nav = g.navigator;
  if (nav) {
    define(nav, "platform", value(FP.platform));
    define(nav, "vendor", value(FP.vendor));
    define(nav, "vendorSub", value(""));
    define(nav, "productSub", value("20030107"));
    define(nav, "hardwareConcurrency", value(FP.hardwareConcurrency));
    define(nav, "deviceMemory", value(FP.deviceMemory));
    define(nav, "language", value(FP.languages[0]));
    define(nav, "languages", value(Object.freeze(FP.languages.slice())));
    define(nav, "webdriver", value(undefined));
    define(nav, "maxTouchPoints", value(0));
    define(nav, "pdfViewerEnabled", value(true));
    if (nav.userAgent !== FP.ua) {
      // CDP 已经覆盖 UA; 这里只是兜底, 避免某些 iframe 拿到旧值
      define(nav, "userAgent", value(FP.ua));
      define(nav, "appVersion", value(FP.ua.replace("Mozilla/", "")));
    }

    // Client Hints (navigator.userAgentData)
    if ("userAgentData" in nav || FP.brands) {
      const brands = FP.brands.map((b) => ({ brand: b.brand, version: b.version }));
      const high = {
        architecture: FP.os === "macos" ? "arm" : "x86",
        bitness: "64",
        brands: brands,
        fullVersionList: FP.fullVersionList.map((b) => ({ brand: b.brand, version: b.version })),
        mobile: false,
        model: "",
        platform: FP.uaPlatform,
        platformVersion: FP.uaPlatformVersion,
        uaFullVersion: (FP.fullVersionList[0] || {}).version || "",
        wow64: false,
      };
      const uaData = {
        brands: brands,
        mobile: false,
        platform: FP.uaPlatform,
        getHighEntropyValues: native(function (hints) {
          const out = {};
          (hints || []).forEach((key) => {
            if (key in high) out[key] = high[key];
          });
          return Promise.resolve(out);
        }, "getHighEntropyValues"),
        toJSON: function () {
          return { brands: brands, mobile: false, platform: FP.uaPlatform };
        },
      };
      define(nav, "userAgentData", value(uaData));
    }

    // plugins / mimeTypes
    const makeList = (items, proto) => {
      const list = Object.create(proto || Array.prototype);
      items.forEach((item, index) => define(list, index, value(item)));
      define(list, "length", value(items.length));
      define(list, "item", value(native(function (index) { return list[index] || null; }, "item")));
      define(list, "namedItem", value(native(function (name) {
        return items.find((item) => item && (item.name === name || item.type === name)) || null;
      }, "namedItem")));
      return list;
    };
    const plugins = FP.plugins.map((name) => ({
      name: name,
      filename: "internal-pdf-viewer",
      description: "Portable Document Format",
      length: 1,
    }));
    define(nav, "plugins", value(makeList(plugins, g.PluginArray ? g.PluginArray.prototype : null)));
    const mimes = [
      { type: "application/pdf", suffixes: "pdf", description: "Portable Document Format" },
      { type: "text/pdf", suffixes: "pdf", description: "Portable Document Format" },
    ];
    define(nav, "mimeTypes", value(makeList(mimes, g.MimeTypeArray ? g.MimeTypeArray.prototype : null)));
  }

  // ---------------- screen ----------------
  const screenProto = g.Screen ? g.Screen.prototype : null;
  if (screenProto) {
    define(screenProto, "width", value(FP.screen.width));
    define(screenProto, "height", value(FP.screen.height));
    define(screenProto, "availWidth", value(FP.screen.availWidth));
    define(screenProto, "availHeight", value(FP.screen.availHeight));
    define(screenProto, "colorDepth", value(FP.screen.colorDepth));
    define(screenProto, "pixelDepth", value(FP.screen.pixelDepth));
  }

  // ---------------- window 尺寸 ----------------
  const dpr = FP.screen.dpr;
  define(g, "devicePixelRatio", value(dpr));
  define(g, "outerWidth", value(Math.min(g.innerWidth || FP.screen.width, FP.screen.width)));
  define(g, "outerHeight", value(Math.min((g.innerHeight || FP.screen.height) + 80, FP.screen.height)));

  // ---------------- matchMedia: 让 CSS 查询与假屏幕一致 ----------------
  const origMatchMedia = g.matchMedia ? g.matchMedia.bind(g) : null;
  if (origMatchMedia) {
    const forced = (mql, matches) => new Proxy(mql, {
      get(target, prop) {
        if (prop === "matches") return matches;
        const v = target[prop];
        return typeof v === "function" ? v.bind(target) : v;
      },
    });
    g.matchMedia = native(function (query) {
      const mql = origMatchMedia(query);
      try {
        const q = String(query);
        let m;
        if ((m = q.match(/\(device-width:\s*(\d+)px\)/))) return forced(mql, Number(m[1]) === FP.screen.width);
        if ((m = q.match(/\(device-height:\s*(\d+)px\)/))) return forced(mql, Number(m[1]) === FP.screen.height);
        if ((m = q.match(/\(min-device-width:\s*(\d+)px\)/))) return forced(mql, FP.screen.width >= Number(m[1]));
        if ((m = q.match(/\(max-device-width:\s*(\d+)px\)/))) return forced(mql, FP.screen.width <= Number(m[1]));
        if ((m = q.match(/\((?:min-)?resolution:\s*([\d.]+)dppx\)/))) return forced(mql, dpr >= Number(m[1]) - 1e-3);
        if ((m = q.match(/\(device-pixel-ratio:\s*([\d.]+)\)/))) return forced(mql, Math.abs(dpr - Number(m[1])) < 1e-3);
      } catch (e) {}
      return mql;
    }, "matchMedia");
  }

  // ---------------- WebGL ----------------
  const patchGL = (proto) => {
    if (!proto || !proto.getParameter) return;
    const orig = proto.getParameter;
    const params = FP.webgl.params || {};
    proto.getParameter = native(function (pname) {
      if (pname === 37445) return FP.webgl.vendor;    // UNMASKED_VENDOR_WEBGL
      if (pname === 37446) return FP.webgl.renderer;  // UNMASKED_RENDERER_WEBGL
      if (params[String(pname)] !== undefined) return params[String(pname)];
      return orig.call(this, pname);
    }, "getParameter");
    if (proto.getSupportedExtensions) {
      const origExt = proto.getSupportedExtensions;
      proto.getSupportedExtensions = native(function () {
        const list = origExt.call(this) || [];
        ["WEBGL_debug_renderer_info", "EXT_texture_filter_anisotropic"].forEach((name) => {
          if (!list.includes(name)) list.push(name);
        });
        return list;
      }, "getSupportedExtensions");
    }
  };
  patchGL(g.WebGLRenderingContext && g.WebGLRenderingContext.prototype);
  patchGL(g.WebGL2RenderingContext && g.WebGL2RenderingContext.prototype);

  // ---------------- Canvas 指纹 ----------------
  // 对 2D 画布的读取结果和导出结果加入确定性微弱扰动:
  // 同一 seed + 同一画布内容每次得到相同结果, 不同 seed 得到不同哈希。
  const canvasCfg = FP.canvas || { enabled: true, seed: 0 };
  const applyCanvasNoise = (img, seed) => {
    try {
      if (!img || !img.data) return img;
      const data = img.data;
      const total = (img.width | 0) * (img.height | 0);
      if (!total) return img;
      const step = 173;
      let idx = (seed >>> 0) % step;
      if (idx >= total) idx = 0;
      for (; idx < total; idx += step) {
        let x = (Math.imul(idx + 1, 374761393) + Math.imul(seed >>> 0, 668265263)) >>> 0;
        x = Math.imul(x ^ (x >>> 13), 1274126177) >>> 0;
        x = (x ^ (x >>> 16)) >>> 0;
        const p = idx * 4 + (x % 3);
        const delta = (x & 4) ? 1 : -1;
        const cur = data[p];
        if (cur === 0 && delta < 0) data[p] = 1;
        else if (cur === 255 && delta > 0) data[p] = 254;
        else data[p] = cur + delta;
      }
    } catch (e) {}
    return img;
  };
  const ctx2d = g.CanvasRenderingContext2D && g.CanvasRenderingContext2D.prototype;
  if (canvasCfg.enabled && ctx2d && ctx2d.getImageData) {
    const origGetImageData = ctx2d.getImageData;
    ctx2d.getImageData = native(function () {
      const img = origGetImageData.apply(this, arguments);
      return applyCanvasNoise(img, canvasCfg.seed);
    }, "getImageData");

    const canvasProto = g.HTMLCanvasElement && g.HTMLCanvasElement.prototype;
    if (canvasProto) {
      const canvas2d = typeof WeakSet === "function" ? new WeakSet() : null;
      const origGetContext = canvasProto.getContext;
      if (origGetContext) {
        canvasProto.getContext = native(function (type) {
          const ctx = origGetContext.apply(this, arguments);
          if (canvas2d && ctx && /^2d$/i.test(String(type))) canvas2d.add(this);
          return ctx;
        }, "getContext");
      }
      const noisyCopy = (canvas) => {
        if (!canvas2d || !canvas2d.has(canvas) || !canvas.width || !canvas.height) return null;
        try {
          const copy = g.document.createElement("canvas");
          copy.width = canvas.width;
          copy.height = canvas.height;
          const ctx = copy.getContext("2d");
          if (!ctx) return null;
          ctx.drawImage(canvas, 0, 0);
          const img = origGetImageData.call(ctx, 0, 0, copy.width, copy.height);
          applyCanvasNoise(img, canvasCfg.seed);
          ctx.putImageData(img, 0, 0);
          return copy;
        } catch (e) {
          return null;
        }
      };
      const origToDataURL = canvasProto.toDataURL;
      if (origToDataURL) {
        canvasProto.toDataURL = native(function () {
          const copy = noisyCopy(this);
          return origToDataURL.apply(copy || this, arguments);
        }, "toDataURL");
      }
      const origToBlob = canvasProto.toBlob;
      if (origToBlob) {
        canvasProto.toBlob = native(function () {
          const copy = noisyCopy(this);
          return origToBlob.apply(copy || this, arguments);
        }, "toBlob");
      }
    }
  }

  // ---------------- permissions ----------------
  if (nav && nav.permissions && nav.permissions.query) {
    const origQuery = nav.permissions.query.bind(nav.permissions);
    nav.permissions.query = native(function (desc) {
      try {
        const name = desc && desc.name;
        if (name === "notifications") {
          return Promise.resolve({ state: "denied", name: name, onchange: null });
        }
        if (name === "geolocation") {
          return Promise.resolve({ state: "prompt", name: name, onchange: null });
        }
      } catch (e) {}
      return origQuery(desc);
    }, "query");
  }

  // 备注: Audio 不做噪声, 字体不伪造; Canvas 使用按 seed 稳定的微弱扰动。
})();
"""


def host_os() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def generate(
    os_name: str = "windows",
    *,
    seed: int | None = None,
) -> Fingerprint:
    """生成指定系统的一致身份; 相同 seed 得到相同结果。"""
    os_name = (os_name or "").strip().lower()
    if os_name in ("auto", "host", ""):
        os_name = host_os()
    if os_name not in ("windows", "macos", "linux"):
        raise ValueError(f"未知指纹系统: {os_name}")

    rng = random.Random(seed)
    screen = dict(rng.choice(_SCREENS[os_name]))
    gpu_vendor, gpu_renderer = rng.choice(_GPU[os_name])
    hardware = rng.choice(_HARDWARE[os_name])

    if os_name == "windows":
        ua, platform = _UA_WINDOWS, "Win32"
        languages, timezone, locale = ["zh-CN", "zh", "en"], "Asia/Shanghai", "zh-CN"
    elif os_name == "macos":
        ua, platform = _UA_MACOS, "MacIntel"
        languages, timezone, locale = ["en-US", "en"], "America/Los_Angeles", "en-US"
    else:
        ua, platform = _UA_LINUX, "Linux x86_64"
        languages, timezone, locale = ["en-US", "en"], "America/New_York", "en-US"

    height = int(screen["height"])
    avail = height - (40 if os_name == "windows" else 37)

    return Fingerprint(
        os_name=os_name,
        user_agent=ua,
        platform=platform,
        languages=list(languages),
        timezone=timezone,
        locale=locale,
        screen_width=int(screen["width"]),
        screen_height=height,
        avail_width=int(screen["width"]),
        avail_height=avail,
        device_scale_factor=float(screen["dpr"]),
        hardware_concurrency=hardware,
        device_memory=8,
        webgl_vendor=gpu_vendor,
        webgl_renderer=gpu_renderer,
        canvas_seed=rng.randrange(1, 2**31 - 1),
    )


def resolve(spec: Any, *, seed: int | None = None) -> Fingerprint | None:
    """把 CLI / API 的取值转成 Fingerprint; off / None / False 返回 None。"""
    if spec is None or spec is False:
        return None
    if isinstance(spec, Fingerprint):
        return spec
    text = str(spec).strip().lower()
    if text in ("", "off", "none", "0", "false", "no"):
        return None
    return generate(text, seed=seed)
