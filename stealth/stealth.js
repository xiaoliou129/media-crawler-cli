// 无头浏览器反检测脚本: 通过 CDP Page.addScriptToEvaluateOnNewDocument 注入。
// 只做低风险、不改变页面行为的最小集合: 隐藏 webdriver / 补齐 chrome 对象。
// 注意: 不要伪造 plugins / permissions / WebGL, 抖音等站点会因此判定异常并拒绝渲染。
(() => {
  "use strict";

  const defineGetter = (target, prop, value) => {
    try {
      Object.defineProperty(target, prop, {
        get: () => value,
        configurable: true,
      });
    } catch (e) { /* ignore */ }
  };

  // 让伪造函数看起来像原生实现 (detector 常比较 fn.toString())
  const asNative = (fn, name) => {
    try {
      Object.defineProperty(fn, "name", { value: name, configurable: true });
      Object.defineProperty(fn, "toString", {
        value: () => `function ${name}() { [native code] }`,
        configurable: true,
      });
    } catch (e) { /* ignore */ }
    return fn;
  };

  // 1. navigator.webdriver (CDP 启动时会被置为 true)
  try {
    delete Object.getPrototypeOf(navigator).webdriver;
  } catch (e) { /* ignore */ }
  defineGetter(navigator, "webdriver", undefined);

  // 2. window.chrome (无头 Chromium 没有, 普通 Chrome 有)
  if (!window.chrome) {
    try {
      Object.defineProperty(window, "chrome", {
        value: {},
        writable: true,
        configurable: true,
      });
    } catch (e) { /* ignore */ }
  }

  const chrome = window.chrome;
  if (chrome) {
    // 2.1 chrome.runtime: 普通页面里存在, 但没有扩展上下文
    if (!chrome.runtime) {
      const listeners = () => ({
        addListener: asNative(function addListener() {}, "addListener"),
        removeListener: asNative(function removeListener() {}, "removeListener"),
        hasListener: asNative(function hasListener() { return false; }, "hasListener"),
        hasListeners: asNative(function hasListeners() { return false; }, "hasListeners"),
      });
      try {
        chrome.runtime = {
          id: undefined,
          connect: asNative(function connect() {
            throw new Error("Extension context invalidated.");
          }, "connect"),
          sendMessage: asNative(function sendMessage() {
            throw new Error("Extension context invalidated.");
          }, "sendMessage"),
          getManifest: asNative(function getManifest() { return {}; }, "getManifest"),
          getURL: asNative(function getURL(path) { return String(path || ""); }, "getURL"),
          setUninstallURL: asNative(function setUninstallURL() {}, "setUninstallURL"),
          onConnect: listeners(),
          onMessage: listeners(),
          onInstalled: listeners(),
          onSuspend: listeners(),
          onUpdateAvailable: listeners(),
        };
      } catch (e) { /* ignore */ }
    }

    // 2.2 chrome.app / csi / loadTimes: 桌面 Chrome 常规页面都有
    if (!chrome.app) {
      try {
        chrome.app = {
          InstallState: {
            DISABLED: "disabled",
            INSTALLED: "installed",
            NOT_INSTALLED: "not_installed",
          },
          RunningState: {
            CANNOT_RUN: "cannot_run",
            READY_TO_RUN: "ready_to_run",
            RUNNING: "running",
          },
          getDetails: asNative(function getDetails() { return null; }, "getDetails"),
          getIsInstalled: asNative(function getIsInstalled() { return false; }, "getIsInstalled"),
          runningState: asNative(function runningState() {
            return "cannot_run";
          }, "runningState"),
        };
      } catch (e) { /* ignore */ }
    }
    if (!chrome.csi) {
      try {
        chrome.csi = asNative(function csi() {
          const now = Date.now();
          return {
            onloadT: now,
            startE: now - performance.now(),
            pageT: performance.now(),
            tran: 15,
          };
        }, "csi");
      } catch (e) { /* ignore */ }
    }
    if (!chrome.loadTimes) {
      try {
        chrome.loadTimes = asNative(function loadTimes() {
          const now = Date.now() / 1000;
          const start = now - performance.now() / 1000;
          return {
            requestTime: start,
            startLoadTime: start,
            commitLoadTime: start,
            finishDocumentLoadTime: now,
            finishLoadTime: now,
            firstPaintTime: now,
            firstPaintAfterLoadTime: 0,
            navigationType: "Other",
            wasFetchedViaSpdy: true,
            wasNpnNegotiated: true,
            npnNegotiatedProtocol: "h2",
            wasAlternateProtocolAvailable: false,
            connectionInfo: "h2",
          };
        }, "loadTimes");
      } catch (e) { /* ignore */ }
    }
  }

  // 3. 语言 (跟随浏览器启动参数, 仅补齐缺失值)
  if (!navigator.languages || navigator.languages.length === 0) {
    defineGetter(navigator, "languages", ["zh-CN", "zh", "en"]);
  }
})();
