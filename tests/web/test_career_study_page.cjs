const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.resolve(__dirname, '../../web/career_study.html'), 'utf8');
const script = source.match(/<script>([\s\S]*?)<\/script>/)[1];

function makeElement(tag = 'div') {
  return {
    tagName: tag.toUpperCase(),
    children: [],
    value: '',
    textContent: '',
    hidden: false,
    disabled: false,
    checked: false,
    open: false,
    dataset: {},
    listeners: {},
    append(...items) { this.children.push(...items); },
    replaceChildren(...items) { this.children = [...items]; },
    setAttribute() {},
    addEventListener(type, fn) { (this.listeners[type] ??= []).push(fn); },
    async fire(type, event = {}) { for (const fn of this.listeners[type] || []) await fn(event); },
    scrollIntoView() {},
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
  const requests = [];
  const sessionStorage = makeStorage(scenario.session || {});
  let profiles = scenario.profiles ?? [{ id: 'p1', label: '档案1' }];
  let plans = scenario.plans ?? [];
  let planDetail = scenario.planDetail ?? null;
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
    if (url.endsWith('/study/list')) return ok({ today: '2026-11-28', plans });
    if (url.endsWith('/study/view')) return ok(planDetail);
    if (url.endsWith('/study/generate')) {
      return ok({
        basis: '按基础生成三阶段草稿。',
        body: {
          goal: body.goal, level: body.level, minutes: body.minutes,
          tasks: [
            { phase: '起步', title: '起步 · ' + body.goal, detail: '概念', day: body.first_day, at: body.at, low: 15, high: 25 },
            { phase: '动手', title: '动手 · ' + body.goal, detail: '练习', day: '2026-11-29', at: body.at, low: 20, high: 35 },
            { phase: '复盘', title: '复盘 · ' + body.goal, detail: '总结', day: '2026-11-30', at: body.at, low: 15, high: 20 },
          ],
        },
      });
    }
    if (url.endsWith('/study/preview')) return ok({ preview_id: 's'.repeat(32), revision: 1, body: body.body, conflicts: [] });
    if (url.endsWith('/study/confirm')) {
      plans = [{ id: 'plan-1', revision: 1, goal: '掌握字典' }];
      planDetail = {
        id: 'plan-1', revision: 1, basis: '已确认', timer_busy: false,
        history: [{ revision: 1 }],
        body: {
          goal: '掌握字典', level: 'beginner', minutes: 40,
          tasks: [
            { phase: '起步', title: '起步 · 掌握字典', detail: '概念', day: '2026-11-28', at: '19:30', low: 15, high: 25 },
            { phase: '动手', title: '动手 · 掌握字典', detail: '练习', day: '2026-11-29', at: '19:30', low: 20, high: 35 },
            { phase: '复盘', title: '复盘 · 掌握字典', detail: '总结', day: '2026-11-30', at: '19:30', low: 15, high: 20 },
          ],
        },
        progress: [
          { slot: 0, status: 'pending', actual_ms: null, timer: null, logs: [] },
          { slot: 1, status: 'pending', actual_ms: null, timer: null, logs: [] },
          { slot: 2, status: 'pending', actual_ms: null, timer: null, logs: [] },
        ],
      };
      return ok({ plan_id: 'plan-1', revision: 1 });
    }
    if (url.endsWith('/study/timer')) {
      planDetail.progress[0].timer = { id: 't'.repeat(32), revision: 1, status: 'running', elapsed_ms: 0 };
      return ok({ saved: true });
    }
    if (url.endsWith('/study/log')) {
      planDetail.progress[0].logs.push({ origin: body.origin, minutes: body.minutes, note: body.note });
      return ok({ saved: true });
    }
    if (url.endsWith('/study/adjust')) {
      return ok({ basis: '调整建议', body: planDetail.body });
    }
    if (url.endsWith('/api/actions')) {
      return ok({ actions: [{ action_id: 'a1', body: { title: '补齐 SQL 索引练习', detail: '做三道查询优化题', status: 'pending' } }] });
    }
    throw new Error('unexpected study request: ' + url);
  };

  const context = vm.createContext({
    document: {
      getElementById: id => (nodes[id] ??= makeElement()),
      createElement: tag => makeElement(tag),
      querySelectorAll: () => [],
    },
    Option: class Option { constructor(text, value) { this.text = text; this.value = value; } },
    sessionStorage,
    fetch,
    AbortSignal: { timeout: () => undefined },
    crypto: { randomUUID: () => String(++nextId).padStart(32, '0') },
    performance: { now: () => 0 },
    structuredClone,
    setInterval: () => 0,
    Error, Map,
  });
  await vm.runInContext(script, context);
  async function settle() { for (let i = 0; i < 30; i++) await Promise.resolve(); }
  await settle();
  return { nodes, requests, sessionStorage, context, settle };
}

test('无档案时自动展开建档表单，在本页建档并写入共享档案', async () => {
  const view = await mount({ profiles: [] });
  assert.equal(view.nodes['profile-create'].open, true);
  view.nodes['profile-name'].value = '学习新档案';
  view.nodes['profile-consent'].checked = true;
  await view.nodes['add-profile'].fire('click');
  await view.settle();
  assert.equal(view.nodes['profile-create'].open, false);
  assert.equal(view.nodes.profile.value, 'p-new');
  assert.equal(view.sessionStorage.getItem('careeragent-active-profile'), 'p-new');
});

test('生成、预览、确认学习计划，并支持任务计时、手工补记与调整草稿', async () => {
  const view = await mount();
  view.nodes.goal.value = '掌握字典';
  view.nodes.level.value = 'beginner';
  view.nodes.minutes.value = '40';
  view.nodes['first-day'].value = '2026-11-28';
  view.nodes.at.value = '19:30';
  await view.nodes.generate.fire('click');
  await view.settle();
  assert.equal(view.nodes['draft-section'].hidden, false);

  await view.nodes.preview.fire('click');
  await view.settle();
  assert.equal(view.nodes.review.open, true);
  await view.nodes.confirm.fire('click');
  await view.settle();
  assert.equal(view.nodes.saved.hidden, false);

  await view.context.controlTimer(0, 'start', null);
  await view.settle();
  assert.equal(view.requests.filter(r => r.url.endsWith('/study/timer')).length, 1);

  view.context.openLog(0);
  view.nodes['log-note'].value = '完成字典插入练习';
  view.nodes['log-minutes'].value = '15';
  await view.nodes['save-log'].fire('click');
  await view.settle();
  assert.equal(view.requests.filter(r => r.url.endsWith('/study/log')).length, 1);

  await view.nodes.adjust.fire('click');
  await view.settle();
  assert.equal(view.requests.filter(r => r.url.endsWith('/study/adjust')).length, 1);
  assert.equal(view.nodes['draft-section'].hidden, false);
});

test('支持动态增删草稿任务并从工作台待办一键带入', async () => {
  const view = await mount();
  view.nodes['first-day'].value = '2026-11-28';
  view.nodes.at.value = '20:00';
  await view.nodes['from-actions'].fire('click');
  await view.settle();
  assert.equal(view.nodes['draft-section'].hidden, false);
  assert.equal(view.nodes['draft-tasks'].children.length, 1);

  await view.nodes['add-draft-task'].fire('click');
  assert.equal(view.nodes['draft-tasks'].children.length, 2);

  // Remove the newly added second task card.
  const secondCardHead = view.nodes['draft-tasks'].children[1].children[0];
  await secondCardHead.children[1].fire('click');
  assert.equal(view.nodes['draft-tasks'].children.length, 1);
});
