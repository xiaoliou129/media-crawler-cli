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

  // 1. navigator.webdriver (CDP 启动时会被置为 true)
  try {
    delete Object.getPrototypeOf(navigator).webdriver;
  } catch (e) { /* ignore */ }
  defineGetter(navigator, "webdriver", undefined);

  // 2. window.chrome (无头 Chromium 没有, 普通 Chrome 有)
  if (!window.chrome) {
    try {
      Object.defineProperty(window, "chrome", { value: {}, writable: true });
    } catch (e) { /* ignore */ }
  }
  if (window.chrome && !window.chrome.runtime) {
    try {
      window.chrome.runtime = {
        connect: function () {},
        sendMessage: function () {},
        id: undefined,
      };
    } catch (e) { /* ignore */ }
  }

  // 3. 语言 (跟随浏览器启动参数, 仅补齐缺失值)
  if (!navigator.languages || navigator.languages.length === 0) {
    defineGetter(navigator, "languages", ["zh-CN", "zh", "en"]);
  }
})();
