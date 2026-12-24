// run.js 的最小 DOM 测试桩。用法：在项目根目录下用 node 执行的脚本里
//   const { Elem, getEl } = require('./tests/ui_harness.js');
// 加载后 window.Duet 上多出两个测试钩子：
//   Duet._testRenderBanner(stateObj)  用给定状态重绘「下一步」横幅
//   Duet._testSetPending(pendingObj)  设置待发消息预览并重绘
const fs = require('fs');

class Elem {
  constructor(tag) {
    this.tag = tag; this.attrs = {}; this.children = []; this.className = ''; this.style = {};
    this.hidden = false; this.disabled = false; this.value = ''; this.handlers = {}; this.listeners = {};
    this.dataset = {};
    this.options = [{ value: 'implementer', disabled: false }, { value: 'verifier', disabled: false }];
    this.selectedIndex = 0;
  }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k.startsWith('data-')) this.dataset[k.slice(5)] = String(v); }
  getAttribute(k) { return this.attrs[k] || null; }
  appendChild(c) { this.children.push(c); return c; }
  append(...cs) { cs.forEach((c) => this.appendChild(c)); }
  prepend(...cs) { this.children.unshift(...cs); }
  remove() {}
  addEventListener(type, fn) { (this.listeners[type] || (this.listeners[type] = [])).push(fn); }
  dispatchEvent(ev) {
    const list = this.listeners[ev.type] || [];
    for (const fn of list) fn(ev);
    if (this.handlers[ev.type]) this.handlers[ev.type](ev);
  }
  focus() {}
  querySelector() { return null; }
  get classList() { return { add() {}, remove() {}, toggle() {} }; }
  set textContent(v) { this.children = v ? [String(v)] : []; }
  get textContent() { return this.children.map((c) => (typeof c === 'string' ? c : c.textContent)).join(''); }
  countPrimary() {
    let n = (this.className || '').split(/\s+/).includes('primary') ? 1 : 0;
    for (const c of this.children) if (c && typeof c === 'object') n += c.countPrimary();
    return n;
  }
}

const elems = {};
const getEl = (id) => (elems[id] || (elems[id] = new Elem('div')));

global.document = {
  getElementById: getEl,
  createElement: (t) => new Elem(t),
  createTextNode: (s) => String(s),
  addEventListener() {},
  title: ''
};
global.setInterval = () => 0;
global.setTimeout = () => 0;
global.window = {
  Duet: {
    TOKEN: 't', DEFAULT_PID: 'p1', pid: 'p1',
    $: getEl,
    el: (tag, attrs, ...children) => {
      const n = new Elem(tag);
      if (attrs) for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === 'className') n.className = v;
        else if (k.startsWith('on')) n.handlers[k.slice(2).toLowerCase()] = v;
        else if (k === 'value') n.value = String(v);
        else n.setAttribute(k, v);
      }
      for (const c of children) if (c != null) n.appendChild(c);
      return n;
    },
    api: async (method, url) => (/\/pending$/.test(url || '') ? { msg: '待发消息预览内容' } : {}),
    isSubmitKey(e, opts) {
      if (!e || e.isComposing || e.keyCode === 229 || e.key === 'Process') return false;
      if (e.key !== 'Enter') return false;
      return opts && opts.multiline ? Boolean(e.metaKey || e.ctrlKey) : (!e.shiftKey && !e.altKey && !e.metaKey && !e.ctrlKey);
    },
    setMarkdown(el, raw) { if (el) el.textContent = raw || ''; }, toast() {},
    notifyError(err, opts) {
      const msg = (err && typeof err === 'object' && err.message) ? String(err.message) : String(err || '操作失败');
      const near = opts && opts.near;
      const target = typeof near === 'string' ? getEl(near) : near;
      if (target) { target.textContent = msg; target.hidden = false; return; }
      const banner = getEl('error-banner'), msgEl = getEl('error-banner-msg');
      msgEl.textContent = msg; banner.hidden = false;
    },
    fmtK: String, fmtHit: () => '0%', fmtClock: () => '00:00',
    CN: { implementer: '实施者', verifier: '验证者' },
    STATUS_TEXT: {
      idle: '空闲', running: '运行中', waiting: '等待确认', blocked: '受阻',
      stopped: '已停止', max_rounds: '达到上限', done: '已完成', error: '出错'
    },
    apiBase: () => '/api/p/p1', go() {}, openWizard() {}
  }
};

const runJs = fs.readFileSync('ui/run.js', 'utf8');
const hooks = ('D._testRenderBanner = (s) => { state = s; renderNextBanner(); };\n'
  + 'D._testSetPending = (p) => { pendingData = p; renderNextBanner(); };\n'
  + 'D.run = {');
const patched = runJs.replace('D.run = {', hooks);
if (patched === runJs) throw new Error('run.js: injection point "D.run = {" not found');
eval(patched);

module.exports = { Elem, getEl };
