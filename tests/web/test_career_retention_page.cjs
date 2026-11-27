const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.resolve(__dirname, '../../web/career_retention.html'), 'utf8');
const script = source.match(/<script>([\s\S]*?)<\/script>/)[1];

function makeElement(tag = 'div') {
  return {
    tagName: tag.toUpperCase(),
    children: [],
    value: '',
    textContent: '',
    className: '',
    hidden: false,
    disabled: false,
    checked: false,
    open: false,
    listeners: {},
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = [...items]; },
    addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); },
    async fire(type, event = {}) { for (const fn of this.listeners[type] || []) await fn(event); },
    showModal() { this.open = true; },
    close() { this.open = false; },
  };
}

function makeStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: k => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
  };
}

function ok(data) { return { ok: true, status: 200, json: async () => structuredClone(data) }; }

async function mount(scenario = {}) {
  const nodes = Object.fromEntries([...source.matchAll(/id="([^"]+)"/g)].map(m => [m[1], makeElement()]));
  const docListeners = {};
  const dispatched = [];
  const requests = [];
  const sessionStorage = makeStorage(scenario.session || {});
  let profiles = scenario.profiles ?? [{ id: 'p1', label: '档案1' }];
  let settings = { revision: 0, chat_days: null, task_days: null, trash_days: 30, idle_days: 90, repeat_days: 7, repeat_limit: 3, popup: false };
  let items = scenario.items ?? [{ kind: 'chat', item_id: 'c'.repeat(32), title: '旧自由聊天', status: null, pinned: false, trashed: null, protection: null }];
  let nextId = 0;

  const fetch = async (url, options = {}) => {
    const body = options.body ? JSON.parse(options.body) : undefined;
    requests.push({ url, body });
    if (url.endsWith('/api/profiles') && !options.method) return ok({ profiles });
    if (url.endsWith('/api/profiles') && options.method === 'POST') {
      const created = { id: 'p-new', label: body.label };
      profiles = [created];
      return ok(created);
    }
    if (url.endsWith('/retention/view')) return ok({ settings, items });
    if (url.endsWith('/retention/settings')) {
      settings = { ...body, revision: settings.revision + 1 };
      return ok(settings);
    }
    if (url.endsWith('/retention/pin')) {
      items[0].pinned = body.pinned;
      return ok({ pinned: body.pinned });
    }
    if (url.endsWith('/retention/preview')) {
      return ok({ preview_id: 'r'.repeat(32), action: body.action, items: [{ kind: 'chat', item_id: 'c'.repeat(32), title: '旧自由聊天' }] });
    }
    if (url.endsWith('/retention/confirm')) {
      items[0].trashed = '2026-11-28T00:00:00Z';
      return ok({ action: 'trash', count: 1 });
    }
    if (url.endsWith('/retention/reminder')) return ok({ saved: true });
    throw new Error('unexpected retention request: ' + url);
  };

  const context = vm.createContext({
    document: {
      getElementById: id => (nodes[id] ??= makeElement()),
      createElement: tag => makeElement(tag),
      addEventListener: (type, fn) => { (docListeners[type] ??= []).push(fn); },
      dispatchEvent: event => { dispatched.push(event.type); },
    },
    Option: class Option { constructor(text, value) { this.text = text; this.value = value; } },
    Event: class Event { constructor(type) { this.type = type; } },
    sessionStorage,
    fetch,
    AbortSignal: { timeout: () => undefined },
    crypto: { randomUUID: () => String(++nextId).padStart(32, '0') },
    Date, Set, Object, Number, Boolean, Error, JSON,
  });
  await vm.runInContext(script, context);
  async function settle() { for (let i = 0; i < 30; i++) await Promise.resolve(); }
  await settle();
  return { nodes, requests, docListeners, dispatched, sessionStorage, context, settle };
}

test('无档案时自动展开建档并在本页建档写入共享档案', async () => {
  const view = await mount({ profiles: [] });
  assert.equal(view.nodes['profile-create'].open, true);
  view.nodes['profile-name'].value = '回收站档案';
  view.nodes['profile-consent'].checked = true;
  await view.nodes['add-profile'].fire('click');
  await view.settle();
  assert.equal(view.nodes['profile-create'].open, false);
  assert.equal(view.nodes.profile.value, 'p-new');
  assert.equal(view.sessionStorage.getItem('careeragent-active-profile'), 'p-new');
});

test('保存保留设置、预览确认移入回收站并响应提醒事件', async () => {
  const view = await mount();
  view.nodes.chat_days.value = '90';
  view.nodes.popup.value = 'true';
  await view.nodes['save-settings'].fire('click');
  await view.settle();
  const savedSettings = view.requests.find(r => r.url.endsWith('/retention/settings'));
  assert.equal(savedSettings.body.confirmed, true);
  assert.equal(savedSettings.body.chat_days, 90);

  vm.runInContext(`state.selected.add("chat:${'c'.repeat(32)}")`, view.context);
  await view.nodes.trash.fire('click');
  await view.settle();
  assert.equal(view.nodes.review.open, true);
  await view.nodes.confirm.fire('click');
  await view.settle();
  assert.equal(view.requests.filter(r => r.url.endsWith('/retention/confirm')).length, 1);

  for (const fn of view.docListeners['retention-reminders'] || []) {
    fn({ detail: { reminders: [{ id: 'd'.repeat(32), kind: 'study', title: '复习字典' }] } });
  }
  assert.equal(view.nodes.reminders.children.length, 1);
  const actionsRow = view.nodes.reminders.children[0].children[2];
  await actionsRow.children[1].fire('click'); // snooze button
  await view.settle();
  const reminderReq = view.requests.find(r => r.url.endsWith('/retention/reminder'));
  assert.equal(reminderReq.body.action, 'snooze');
});
