const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.resolve(__dirname, '../../web/career_chat.html'), 'utf8');
const script = source.match(/<script>([\s\S]*?)<\/script>/)[1];

function makeElement(tag = 'div') {
  const el = {
    tagName: tag.toUpperCase(),
    children: [],
    value: '',
    textContent: '',
    hidden: false,
    disabled: false,
    checked: false,
    open: false,
    focused: false,
    dataset: {},
    attrs: {},
    style: { setProperty() {}, removeProperty() {} },
    listeners: {},
    classList: { toggle() {} },
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = [...items]; },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k]; },
    removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); },
    click() { return this.fire('click'); },
    async fire(type, event = {}) {
      for (const fn of this.listeners[type] || []) await fn(event);
    },
    querySelector() { return makeElement(); },
    querySelectorAll() { return []; },
    getBoundingClientRect() { return { width: 260 }; },
    scrollIntoView() {},
    focus() { this.focused = true; },
    showModal() { this.open = true; },
    close() { this.open = false; },
    createTHead() { return { insertRow: () => ({ append() {} }) }; },
    createTBody() { return { insertRow: () => ({ insertCell: () => makeElement('td') }) }; },
  };
  return el;
}

function makeStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: k => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: k => map.delete(k),
  };
}

function ok(data) {
  return { ok: true, status: 200, json: async () => structuredClone(data) };
}

async function mount(scenario = {}) {
  const nodes = Object.fromEntries([...source.matchAll(/<[^>]*\bid="([^"]+)"[^>]*>/g)].map(m => {
    const el = makeElement();
    if (/\bhidden\b/.test(m[0])) el.hidden = true;
    return [m[1], el];
  }));
  const commandButtons = [...source.matchAll(/data-command="([^"]+)"/g)].map(m => {
    const btn = makeElement('button');
    btn.dataset.command = m[1].replace(/&#10;/g, '\n');
    return btn;
  });
  const requests = [];
  const timers = new Map();
  let nextId = 0;
  const sessionStorage = makeStorage(scenario.session || {});
  const localStorage = makeStorage();

  const fetch = async (url, options = {}) => {
    const body = options.body && typeof options.body === 'string' ? JSON.parse(options.body) : undefined;
    requests.push({ url, body });
    if (scenario.fetch) {
      const custom = await scenario.fetch(url, options);
      if (custom) return custom;
    }
    if (url.endsWith('/attachment-config')) return ok({ images: true, scans: true });
    if (url.endsWith('/chat-config')) return ok({ mode: scenario.mode || 'fixture', real_model_enabled: scenario.mode === 'qwen' });
    if (url.endsWith('/profiles')) return ok({ profiles: [{ id: 'p1', label: '档案1' }, { id: 'p2', label: '档案2' }] });
    if (url.endsWith('/free-chat/list')) {
      return ok({ conversations: [{ id: body.profile_id + '-chat1', title: '新聊天', updated: '2026-11-28T00:00:00Z' }] });
    }
    if (url.endsWith('/free-chat/view')) {
      return ok({
        conversation: { id: body.conversation_id, title: '新聊天' },
        turns: scenario.turns || [],
        operations: scenario.operations || [],
        research: scenario.research || [],
        memories: scenario.memories || [],
        attachments: [],
      });
    }
    if (url.endsWith('/free-chat/new')) return ok({ id: 'p1-chat2' });
    if (url.endsWith('/free-chat/send')) return ok({ run_id: 'r'.repeat(32) });
    if (url.endsWith('/free-chat/stop')) return ok({ status: 'cancelled' });
    if (url.endsWith('/free-chat/events')) return ok({ events: [{ seq: 1, content: '本机回答片段' }], status: 'completed', usage: null });
    throw new Error('unexpected request: ' + url);
  };

  const context = vm.createContext({
    document: {
      getElementById: id => (nodes[id] ??= makeElement()),
      createElement: tag => makeElement(tag),
      createTextNode: text => ({ textContent: text }),
      querySelectorAll: sel => (sel === '[data-command]' ? commandButtons : []),
    },
    Option: class Option { constructor(text, value) { this.text = text; this.value = value; } },
    ResizeObserver: class ResizeObserver { observe() {} },
    File: class File { constructor(parts, name) { this.name = name; this.size = parts.join('').length; } },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    getComputedStyle: () => ({ getPropertyValue: () => '200px', paddingLeft: '0px', paddingRight: '0px' }),
    sessionStorage,
    localStorage,
    fetch,
    AbortSignal: { timeout: () => undefined },
    crypto: { randomUUID: () => String(++nextId).padStart(32, '0') },
    setTimeout: (fn, delay) => { const id = ++nextId; timers.set(id, { fn, delay }); return id; },
    clearTimeout: id => timers.delete(id),
    Error, Map, Set,
  });
  await vm.runInContext(script, context);
  async function settle() { for (let i = 0; i < 30; i++) await Promise.resolve(); }
  await settle();
  return { nodes, commandButtons, requests, timers, sessionStorage, context, settle };
}

test('初始化同步共享档案并在新建聊天后聚焦输入框', async () => {
  const view = await mount({ session: { 'careeragent-active-profile': 'p2' } });
  assert.equal(view.nodes.profile.value, 'p2');
  assert.equal(view.sessionStorage.getItem('careeragent-active-profile'), 'p2');
  await view.nodes.new.fire('click');
  await view.settle();
  const created = view.requests.find(r => r.url.endsWith('/free-chat/new'));
  assert.equal(created.body.profile_id, 'p2');
  assert.equal(view.nodes.question.focused, true);
});

test('工具抽屉互斥展开，Enter发送保护输入法组合与Shift换行，并支持流式轮询与停止', async () => {
  let turns = [];
  const view = await mount({
    fetch: async (url, options) => {
      if (url.endsWith('/free-chat/send')) {
        const body = JSON.parse(options.body);
        turns = [{ id: 'a'.repeat(32), question: body.question, answer: '', status: 'running', mode: 'fixture', cursor: 0, usage: null, memory_count: 0, attachments: [] }];
        return ok({ run_id: 'a'.repeat(32) });
      }
      if (url.endsWith('/free-chat/view')) {
        return ok({ conversation: { id: 'p1-chat1', title: '新聊天' }, turns, operations: [], research: [], memories: [], attachments: [] });
      }
      if (url.endsWith('/free-chat/stop')) {
        turns[0].status = 'cancelled';
        return ok({ status: 'cancelled' });
      }
      return null;
    },
  });

  await view.nodes['toggle-research'].fire('click');
  assert.equal(view.nodes['research-panel'].hidden, false);
  await view.nodes['toggle-commands'].fire('click');
  assert.equal(view.nodes['research-panel'].hidden, true);
  assert.equal(view.nodes['local-tools'].hidden, false);
  await view.commandButtons[0].fire('click');
  assert.equal(view.nodes['local-tools'].hidden, true);
  assert.equal(view.nodes.question.value, '查看任务');

  view.nodes.question.value = '解释字典';
  let prevented = false;
  await view.nodes.question.fire('keydown', { key: 'Enter', shiftKey: true, isComposing: false, preventDefault() { prevented = true; } });
  await view.nodes.question.fire('keydown', { key: 'Enter', shiftKey: false, isComposing: true, preventDefault() { prevented = true; } });
  assert.equal(prevented, false);
  assert.equal(view.requests.filter(r => r.url.endsWith('/free-chat/send')).length, 0);

  await view.nodes.question.fire('keydown', { key: 'Enter', shiftKey: false, isComposing: false, preventDefault() { prevented = true; } });
  await view.settle();
  assert.equal(prevented, true);
  assert.equal(view.requests.filter(r => r.url.endsWith('/free-chat/send')).length, 1);
  assert.equal(view.nodes.stop.hidden, false);
  assert.equal(view.nodes.stop.disabled, false);

  await view.nodes.stop.fire('click');
  await view.settle();
  assert.equal(view.requests.filter(r => r.url.endsWith('/free-chat/stop')).length, 1);
  assert.equal(view.nodes.stop.hidden, true);
});

test('千问模式首次发送弹窗同意并在撤销后恢复询问', async () => {
  const view = await mount({ mode: 'qwen' });
  view.nodes.question.value = '真实模型测试问题';
  await view.nodes.send.fire('click');
  assert.equal(view.nodes.consent.open, true);
  assert.equal(view.requests.filter(r => r.url.endsWith('/free-chat/send')).length, 0);

  await view.nodes.accept.fire('click');
  await view.settle();
  assert.equal(view.nodes.consent.open, false);
  const sent = view.requests.find(r => r.url.endsWith('/free-chat/send'));
  assert.equal(sent.body.model_acknowledged, true);
  assert.equal(view.nodes.revoke.hidden, false);

  await view.nodes.revoke.fire('click');
  assert.equal(view.nodes.revoke.hidden, true);
});

test('本机指令预览确认、长期记忆与联网研究均按预览后确认流程执行', async () => {
  const operations = [];
  const view = await mount({
    fetch: async (url, options) => {
      const body = options.body ? JSON.parse(options.body) : {};
      if (url.endsWith('/free-chat/local')) {
        operations.push({ id: 'op'.padEnd(32, '1'), command: body.command, kind: 'task', status: 'preview', display: { message: '预览创建任务', items: [{ label: '标题', value: '复习' }] }, receipt: null, created: '2026-11-28T00:00:00Z' });
        return ok({ id: 'op'.padEnd(32, '1') });
      }
      if (url.endsWith('/free-chat/view')) {
        return ok({ conversation: { id: 'p1-chat1', title: '新聊天' }, turns: [], operations, research: [], memories: [], attachments: [] });
      }
      if (url.endsWith('/free-chat/local-confirm')) {
        operations[0].status = 'confirmed';
        operations[0].receipt = { message: '已创建待完成任务' };
        return ok(operations[0]);
      }
      if (url.endsWith('/free-chat/memory-preview')) return ok({ preview_id: 'm'.repeat(32), change: 'add', before: null, after: { category: 'goal', text: body.text } });
      if (url.endsWith('/free-chat/memory-confirm')) return ok({ saved: true, change: 'add', memory_id: 'n'.repeat(32) });
      if (url.endsWith('/free-chat/research-preview')) return ok({ preview_id: 'w'.repeat(32), kind: body.kind, request: body.request, mode: 'public', model: null });
      if (url.endsWith('/free-chat/research-confirm')) return ok({ id: 'w'.repeat(32), scheduled: true });
      return null;
    },
  });

  view.nodes.question.value = '创建任务：复习；练习';
  await view.nodes['run-local'].fire('click');
  await view.settle();
  await view.context.openReview(operations[0]);
  assert.equal(view.nodes['local-review'].open, true);
  await view.nodes['local-confirm'].fire('click');
  await view.settle();
  assert.equal(view.requests.filter(r => r.url.endsWith('/free-chat/local-confirm')).length, 1);

  await view.nodes['add-memory'].fire('click');
  view.nodes['memory-text'].value = '本周复习 Python';
  await view.nodes['memory-preview'].fire('click');
  await view.settle();
  await view.nodes['memory-confirm'].fire('click');
  await view.settle();
  assert.equal(view.requests.filter(r => r.url.endsWith('/free-chat/memory-confirm')).length, 1);

  await view.nodes['web-read'].fire('click');
  view.nodes['research-input'].value = 'https://docs.python.org/zh-cn/3.13/tutorial/';
  await view.nodes['research-preview'].fire('click');
  await view.settle();
  await view.nodes['research-confirm'].fire('click');
  await view.settle();
  assert.equal(view.requests.filter(r => r.url.endsWith('/free-chat/research-confirm')).length, 1);
});

test('切换档案时旧会话的晚到响应不会覆盖当前页面', async () => {
  let releaseOld;
  const view = await mount({
    fetch: async (url, options) => {
      const body = options.body ? JSON.parse(options.body) : {};
      if (url.endsWith('/free-chat/view') && body.conversation_id === 'p1-chat2') {
        return new Promise(resolve => { releaseOld = () => resolve(ok({ conversation: { id: 'p1-chat2', title: '旧延迟会话' }, turns: [], operations: [], research: [], memories: [], attachments: [] })); });
      }
      return null;
    },
  });
  const pending = view.context.selectChat('p1-chat2');
  await view.settle();
  view.nodes.profile.value = 'p2';
  await view.nodes.profile.fire('change');
  await view.settle();
  releaseOld();
  await pending;
  assert.equal(view.nodes.title.textContent, '自由聊天');
  assert.equal(view.sessionStorage.getItem('careeragent-active-profile'), 'p2');
});

test('显示思路开关与勾选联网资料带入下一轮请求', async () => {
  const research = [{
    id: 'e'.repeat(32),
    kind: 'page',
    request: 'https://docs.python.org/zh-cn/3.13/tutorial/',
    mode: 'public',
    status: 'completed',
    created: '2026-11-28T00:00:00Z',
    result: {
      summary: '已读取片段',
      sources: [{ index: 1, title: 'Python 中文教程', url: 'https://docs.python.org/zh-cn/3.13/tutorial/', excerpt: '列表与字典', retrieved_at: '2026-11-28T00:00:00Z', kind: 'page' }],
    },
  }];
  const view = await mount({ research });
  // Toggle bring-in button on rendered research card.
  const researchCard = view.nodes.messages.children[0].children[1];
  const bringInButton = researchCard.children.at(-1);
  await bringInButton.fire('click');
  assert.match(view.nodes['research-heading'].textContent, /已选 1/);

  view.nodes['show-thinking'].checked = true;
  view.nodes.question.value = '结合这篇文档举例';
  await view.nodes.send.fire('click');
  await view.settle();
  const sent = view.requests.find(r => r.url.endsWith('/free-chat/send'));
  assert.equal(sent.body.show_thinking, true);
  assert.deepEqual(sent.body.research_ids, ['e'.repeat(32)]);
  assert.equal(view.nodes['research-heading'].textContent, '联网');
});
