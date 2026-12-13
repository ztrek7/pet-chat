// Node-only regression checks. The SDK/DOM below are explicit test doubles.
// Run: node --experimental-vm-modules --test tests/test_desktop.mjs
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import vm from 'node:vm'

const source = await readFile(new URL('../desktop/plugin.js', import.meta.url), 'utf8')
const tick = () => new Promise(resolve => setImmediate(resolve))
function atom(initial) {
  let value = initial
  const listeners = new Set()
  return {
    get: () => value,
    set(next) { value = next; for (const fn of listeners) fn(next) },
    listen(fn) { listeners.add(fn); return () => listeners.delete(fn) },
    subscribe(fn) { fn(value); return this.listen(fn) },
    get listeners() { return listeners.size }
  }
}
async function load({ nativePet = false } = {}) {
  const profile = atom('default'), connectionId = atom('local')
  const focusedSessionProfile = atom('default')
  const focusedStoredSessionId = atom('first-chat')
  const host = { state: { profile, connectionId, focusedSessionProfile, focusedStoredSessionId }, notify() {}, navigate() {} }
  const focusedSessionOwner = nativePet ? atom({ connectionId: 'local', profile: 'default' }) : null
  if (focusedSessionOwner) host.state.focusedSessionOwner = focusedSessionOwner
  const rect = { left: 200, top: 300, bottom: 360, width: 60, height: 60 }
  const pet = { parentElement: null, getBoundingClientRect: () => rect }
  const window = { getComputedStyle: () => ({ position: 'fixed', zIndex: '60', opacity: '1' }) }
  const document = { querySelectorAll: () => [{ parentElement: pet }] }
  const context = vm.createContext({ console, setTimeout, clearTimeout, setInterval, clearInterval, window, document })
  const Button = function Button() {}
  const SegmentedControl = function SegmentedControl() {}
  const sdk = { atom, host, useValue: value => value.get(), Button, SegmentedControl,
    COMPOSER_AREAS: { middleware: 'middleware' }, PALETTE_AREA: 'palette', ROUTES_AREA: 'routes',
    SIDEBAR_NAV_AREA: 'sidebar', STATUSBAR_AREAS: { right: 'status' } }

  // Minimal React hook & vnode test double for rendering PetChatPage.
  let hookIdx = 0
  const states = [], refs = [], callbacks = [], effectDeps = [], effectCleanups = []
  let pendingEffects = []
  const react = {
    useCallback(fn, deps) {
      const i = hookIdx++
      const prev = callbacks[i]
      const changed = !prev || !deps || deps.length !== prev.deps.length || deps.some((d, idx) => !Object.is(d, prev.deps[idx]))
      if (changed) callbacks[i] = { fn, deps }
      return callbacks[i].fn
    },
    useState(initial) {
      const i = hookIdx++
      if (!(i in states)) states[i] = typeof initial === 'function' ? initial() : initial
      const set = (next) => {
        states[i] = typeof next === 'function' ? next(states[i]) : next
      }
      return [states[i], set]
    },
    useRef(initial) {
      const i = hookIdx++
      if (!(i in refs)) refs[i] = { current: initial }
      return refs[i]
    },
    useEffect(fn, deps) {
      const i = hookIdx++
      const prev = effectDeps[i]
      const changed = !prev || !deps || deps.length !== prev.length || deps.some((d, idx) => !Object.is(d, prev[idx]))
      if (changed) {
        effectDeps[i] = deps
        pendingEffects.push({ i, fn })
      }
    }
  }
  const makeNode = (type, props) => ({ type, props: props || {} })
  const imports = {
    '@hermes/plugin-sdk': sdk,
    react,
    'react/jsx-runtime': { jsx: makeNode, jsxs: makeNode }
  }
  const module = new vm.SourceTextModule(source, { context })
  await module.link(name => {
    assert.ok(imports[name], `unsupported import: ${name}`)
    const values = imports[name]
    return new vm.SyntheticModule(Object.keys(values), function () {
      for (const [key, value] of Object.entries(values)) this.setExport(key, value)
    }, { context })
  })
  await module.evaluate()
  const requests = [], disposers = []
  let contributions
  const ctx = {
    registerMany(rows) { contributions = rows; return () => {} },
    onDispose(fn) { disposers.push(fn) },
    storage: { get: () => true, set() {} },
    rest(path, options) {
      return new Promise((resolve, reject) => requests.push({ path, options, resolve, reject }))
    }
  }
  const spoken = [], cleared = []
  if (nativePet) {
    ctx.pet = {
      visible: atom(true),
      say(text, options) { spoken.push({ text, options }); return () => {} },
      clear(id) { cleared.push(id) }
    }
    document.querySelectorAll = () => [] // A popped-out pet has no local canvas.
  }
  module.namespace.default.register(ctx) // Hermes ignores register's return value.
  const expand = (node) => {
    if (!node || typeof node !== 'object') return node
    if (Array.isArray(node)) return node.map(expand)
    if (typeof node.type === 'function' && node.type !== Button && node.type !== SegmentedControl) {
      return expand(node.type(node.props))
    }
    return {
      ...node,
      props: {
        ...node.props,
        children: expand(node.props?.children)
      }
    }
  }
  const renderPage = () => {
    const pageEl = contributions.find(row => row.id === 'page').render()
    hookIdx = 0
    pendingEffects = []
    const tree = expand(pageEl.type(pageEl.props))
    for (const { i, fn } of pendingEffects) {
      if (typeof effectCleanups[i] === 'function') effectCleanups[i]()
      effectCleanups[i] = fn()
    }
    return tree
  }
  const stop = () => {
    for (const fn of effectCleanups) if (typeof fn === 'function') fn()
    disposers.forEach(fn => fn())
  }
  return { api: module.namespace, ctx, requests, profile, connectionId, focusedSessionProfile,
    document, stop, contributions, spoken, cleared, focusedSessionOwner, focusedStoredSessionId, renderPage,
    Button, SegmentedControl }
}

function findNodes(node, pred, out = []) {
  if (!node) return out
  if (Array.isArray(node)) {
    for (const child of node) findNodes(child, pred, out)
    return out
  }
  if (typeof node === 'object') {
    if (pred(node)) out.push(node)
    findNodes(node.props?.children, pred, out)
  }
  return out
}

function collectText(node, out = []) {
  if (typeof node === 'string') out.push(node)
  else if (Array.isArray(node)) for (const child of node) collectText(child, out)
  else if (node && typeof node === 'object') collectText(node.props?.children, out)
  return out.join(' ')
}

test('native pet API supports popped-out pets and clears lines on scope changes', async () => {
  const app = await load({ nativePet: true })
  try {
    app.requests.at(-1).resolve({ state: 'ready' })
    await tick()
    const id = app.api.beginQuip('hello from the overlay')
    assert.ok(id)
    assert.equal(app.requests.at(-1).path, '/quip')
    app.requests.at(-1).resolve({ request_id: id, quip: 'Hello back.', dismiss_ms: 8000 })
    await tick()
    assert.equal(app.spoken.length, 1)
    assert.equal(app.spoken[0].text, 'Hello back.')
    assert.equal(app.spoken[0].options.ttlMs, 8000)
    assert.equal(app.spoken[0].options.tone, 'info')
    const clears = app.cleared.length
    app.profile.set('other')
    assert.ok(app.cleared.length > clears)
    assert.ok(!app.contributions.some(row => row.id === 'bubble'))
  } finally { app.stop() }
})

test('hidden native pet suppresses requests and pending responses', async () => {
  const app = await load({ nativePet: true })
  try {
    app.requests.at(-1).resolve({ state: 'ready' })
    await tick()
    assert.ok(app.api.beginQuip('hello'))
    const pending = app.requests.at(-1)
    app.ctx.pet.visible.set(false)
    const before = app.requests.length
    assert.equal(app.api.beginQuip('hidden'), null)
    assert.equal(app.requests.length, before)
    pending.resolve({ quip: 'Must stay hidden.' })
    await tick()
    assert.equal(app.spoken.length, 0)
  } finally { app.stop() }
})

test('changing focused owner suppresses a previous chat response', async () => {
  const app = await load({ nativePet: true })
  try {
    app.requests.at(-1).resolve({ state: 'ready' })
    await tick()
    assert.ok(app.api.beginQuip('hello'))
    const pending = app.requests.at(-1)
    app.focusedSessionOwner.set({ connectionId: 'local', profile: 'other' })
    pending.resolve({ quip: 'From the previous profile.' })
    await tick()
    assert.equal(app.spoken.length, 0)
  } finally { app.stop() }
})

test('owner updates with the same identity do not discard a pending reply', async () => {
  const app = await load({ nativePet: true })
  try {
    app.requests.at(-1).resolve({ state: 'ready' })
    await tick()
    assert.ok(app.api.beginQuip('hello'))
    const pending = app.requests.at(-1)
    app.focusedSessionOwner.set({ connectionId: 'local', profile: 'default' })
    pending.resolve({ quip: 'Still here.' })
    await tick()
    assert.equal(app.spoken.length, 1)
  } finally { app.stop() }
  assert.equal(app.focusedSessionOwner.listeners, 0)
  assert.equal(app.ctx.pet.visible.listeners, 0)
})

test('switching chats within a profile clears the bubble and discards pending replies', async () => {
  const app = await load({ nativePet: true })
  try {
    app.requests.at(-1).resolve({ state: 'ready' })
    await tick()
    assert.ok(app.api.beginQuip('first chat'))
    const pending = app.requests.at(-1)
    const before = app.cleared.length
    app.focusedStoredSessionId.set('second-chat')
    app.focusedStoredSessionId.set('first-chat')
    pending.resolve({ quip: 'Old reply.' })
    await tick()
    assert.equal(app.spoken.length, 0)
    assert.ok(app.cleared.length > before)
  } finally { app.stop() }
  assert.equal(app.focusedStoredSessionId.listeners, 0)
})

test('unknown and off-connection focused owners cannot send prompts', async () => {
  const app = await load({ nativePet: true })
  try {
    app.requests.at(-1).resolve({ state: 'ready' })
    await tick()
    const before = app.requests.length
    for (const owner of [null, { connectionId: 'remote', profile: 'default' },
                         { connectionId: 'local', profile: 'other' }]) {
      app.focusedSessionOwner.set(owner)
      assert.equal(app.api.beginQuip('private prompt'), null)
    }
    assert.equal(app.requests.length, before)
  } finally { app.stop() }
})

test('SDK error envelopes keep bounded codes and cost confirmations', async () => {
  const app = await load()
  try {
    assert.equal(app.api.toErrorCode(new Error('409: {"error":"settings_conflict"}')), 'settings_conflict')
    assert.equal(app.api.toErrorCode(new Error('private credentials')), 'backend_unreachable')
    const payload = app.api.errorPayload(new Error('Error invoking remote method: Error: 409: {"error":"confirmation_required","cost_warning":{"warning_id":"test","message":"Confirm cost"}}'))
    assert.equal(payload.cost_warning.warning_id, 'test')
    assert.equal(typeof app.api.errorCopy('constructor'), 'string')
  } finally { app.stop() }
})

test('disable disposes listeners and suppresses late readiness', async () => {
  const app = await load()
  app.stop()
  assert.equal(app.profile.listeners, 0)
  for (const request of app.requests) request.resolve({ state: 'ready' })
  await tick()
  assert.equal(app.api.getReadiness(), 'unknown')
  assert.equal(app.api.beginQuip('hello'), null)
})

test('missing native pet API fails closed without probing host DOM', async () => {
  const app = await load()
  try {
    app.requests.at(-1).resolve({ state: 'ready' })
    await tick()
    app.document.querySelectorAll = () => { throw new Error('must not inspect host DOM') }
    const before = app.requests.length
    assert.equal(app.api.beginQuip('hello'), null)
    assert.equal(app.requests.length, before)
  } finally { app.stop() }
})

test('newest scope wins; sends are unchanged; no off-profile egress', async () => {
  const app = await load({ nativePet: true })
  try {
    app.profile.set('other')
    app.focusedSessionOwner.set({ connectionId: 'local', profile: 'other' })
    const newest = app.requests.at(-1)
    newest.resolve({ state: 'not_configured' })
    await tick()
    for (const request of app.requests.filter(item => item !== newest)) request.resolve({ state: 'ready' })
    await tick()
    assert.equal(app.api.getReadiness(), 'not_configured')
    app.profile.set('default')
    app.focusedSessionOwner.set({ connectionId: 'local', profile: 'default' })
    app.requests.at(-1).resolve({ state: 'ready' })
    await tick()
    assert.equal(app.api.getReadiness(), 'ready')
    const draft = { text: 'hello', attachments: ['must not be copied'] }
    const capture = app.contributions.find(row => row.id === 'capture').data.handler
    assert.equal(capture(draft), draft)
    const request = app.requests.at(-1)
    assert.equal(request.path, '/quip')
    assert.deepEqual(Object.keys(request.options.body).sort(), ['prompt', 'request_id'])
    const before = app.requests.length
    app.focusedSessionOwner.set({ connectionId: 'local', profile: 'other' })
    assert.equal(capture(draft), draft)
    assert.equal(app.requests.length, before)
    app.focusedSessionOwner.set({ connectionId: 'local', profile: 'default' })
    assert.equal(app.api.beginQuip('x'.repeat(4001)), null)
    app.ctx.pet.visible.set(false)
    assert.equal(app.api.beginQuip('pet is absent'), null)
    assert.equal(app.requests.length, before)
    app.connectionId.set('remote')
    assert.equal(app.api.getReadiness(), 'unknown')
  } finally { app.stop() }
})

test('settings page distinguishes catalog_available === false from empty provider list', async () => {
  const app = await load({ nativePet: true })
  try {
    app.renderPage()
    const settingsReq = app.requests.find(r => r.path === '/settings')
    settingsReq.resolve({
      pair: null,
      attitude: 'snarky',
      catalog: [],
      catalog_available: false,
      generation_available: true,
      pair_in_catalog: false,
      settings_revision: 'rev1'
    })
    await tick()
    const outageText = collectText(app.renderPage())
    assert.match(outageText, /Could not load the provider\/model catalog/i)
    assert.doesNotMatch(outageText, /No authenticated providers were found/i)

    // Refreshing into an available empty catalog shows the no-providers message.
    const refreshBtn = findNodes(app.renderPage(), n => n.type === app.Button && n.props.children === 'Refresh models')[0]
    refreshBtn.props.onClick()
    const refreshReq = app.requests.at(-1)
    assert.equal(refreshReq.path, '/settings?refresh=true')
    refreshReq.resolve({
      pair: null,
      attitude: 'snarky',
      catalog: [],
      catalog_available: true,
      generation_available: true,
      pair_in_catalog: false,
      settings_revision: 'rev1'
    })
    await tick()
    const emptyText = collectText(app.renderPage())
    assert.match(emptyText, /No authenticated providers were found/i)
    assert.equal(app.api.toErrorCode(new Error('500: {"error":"settings_unreadable"}')), 'settings_unreadable')
  } finally { app.stop() }
})

test('controls lock during save, refresh clears warning, and stale profile save cannot clear new saving state', async () => {
  const app = await load({ nativePet: true })
  try {
    app.renderPage()
    app.requests.find(r => r.path === '/settings').resolve({
      pair: { provider: 'openai', model: 'gpt-5' },
      attitude: 'snarky',
      catalog: [{ provider: 'openai', label: 'OpenAI', models: [{ id: 'gpt-5', label: 'gpt-5' }] }],
      catalog_available: true,
      generation_available: true,
      pair_in_catalog: true,
      settings_revision: 'rev1'
    })
    await tick()
    app.renderPage() // adopts pair & attitude

    // Trigger a save -> receive 409 confirmation_required
    let tree = app.renderPage()
    const saveBtn = findNodes(tree, n => n.type === app.Button && n.props.children === 'Save')[0]
    saveBtn.props.onClick()
    const firstPut = app.requests.at(-1)
    assert.equal(firstPut.options.method, 'PUT')

    // While saving: Attitude, Refresh models, and ModelPicker buttons are disabled.
    tree = app.renderPage()
    const segWhileSaving = findNodes(tree, n => n.type === app.SegmentedControl)[0]
    const refreshWhileSaving = findNodes(tree, n => n.type === app.Button && n.props.children === 'Refresh models')[0]
    assert.equal(segWhileSaving.props.disabled, true)
    assert.equal(refreshWhileSaving.props.disabled, true)

    // Reject with confirmation_required so warning banner appears.
    firstPut.reject(new Error('409: {"error":"confirmation_required","cost_warning":{"warning_id":"w1","message":"Expensive"}}'))
    await tick()
    tree = app.renderPage()
    const confirmBtn = findNodes(tree, n => n.type === app.Button && n.props.children === 'Save anyway')[0]
    const cancelBtn = findNodes(tree, n => n.type === app.Button && n.props.children === 'Cancel')[0]
    assert.ok(confirmBtn && cancelBtn)
    assert.equal(cancelBtn.props.disabled, false)

    // Clicking Refresh clears pendingWarning.
    const refreshBtn = findNodes(tree, n => n.type === app.Button && n.props.children === 'Refresh models')[0]
    refreshBtn.props.onClick()
    app.requests.at(-1).resolve({
      pair: { provider: 'openai', model: 'gpt-5' },
      attitude: 'snarky',
      catalog: [{ provider: 'openai', label: 'OpenAI', models: [{ id: 'gpt-5', label: 'gpt-5' }] }],
      catalog_available: true,
      generation_available: true,
      pair_in_catalog: true,
      settings_revision: 'rev1'
    })
    await tick()
    tree = app.renderPage()
    assert.equal(findNodes(tree, n => n.type === app.Button && n.props.children === 'Save anyway').length, 0)

    // Trigger warning again, then confirm save so Cancel becomes disabled while saving.
    findNodes(tree, n => n.type === app.Button && n.props.children === 'Save')[0].props.onClick()
    app.requests.at(-1).reject(new Error('409: {"error":"confirmation_required","cost_warning":{"warning_id":"w2","message":"Expensive"}}'))
    await tick()
    tree = app.renderPage()
    findNodes(tree, n => n.type === app.Button && n.props.children === 'Save anyway')[0].props.onClick()
    const oldProfilePut = app.requests.at(-1)
    tree = app.renderPage()
    assert.equal(findNodes(tree, n => n.type === app.Button && n.props.children === 'Cancel')[0].props.disabled, true)

    // Switch to another profile while oldProfilePut is still in flight.
    app.profile.set('other')
    app.renderPage()
    app.requests.filter(r => r.path === '/settings').at(-1).resolve({
      pair: { provider: 'openai', model: 'gpt-5' },
      attitude: 'minimal',
      catalog: [{ provider: 'openai', label: 'OpenAI', models: [{ id: 'gpt-5', label: 'gpt-5' }] }],
      catalog_available: true,
      generation_available: true,
      pair_in_catalog: true,
      settings_revision: 'rev-other'
    })
    await tick()
    app.renderPage()
    tree = app.renderPage()
    findNodes(tree, n => n.type === app.Button && n.props.children === 'Save')[0].props.onClick()
    const newProfilePut = app.requests.at(-1)
    assert.equal(newProfilePut.options.body.base_revision, 'rev-other')

    // Old profile's PUT resolves now — MUST NOT clear saving for the new profile!
    oldProfilePut.resolve({ pair: { provider: 'openai', model: 'gpt-5' }, attitude: 'snarky', catalog: [], settings_revision: 'rev2' })
    await tick()
    tree = app.renderPage()
    const savingBtnAfterOldFinishes = findNodes(tree, n => n.type === app.Button && n.props.children === 'Saving…')[0]
    assert.ok(savingBtnAfterOldFinishes, 'old profile save must not clear saving state on new profile')
    assert.equal(findNodes(tree, n => n.type === app.SegmentedControl)[0].props.disabled, true)

    // Now finish new profile's PUT.
    newProfilePut.resolve({
      pair: { provider: 'openai', model: 'gpt-5' },
      attitude: 'minimal',
      catalog: [{ provider: 'openai', label: 'OpenAI', models: [{ id: 'gpt-5', label: 'gpt-5' }] }],
      catalog_available: true,
      generation_available: true,
      pair_in_catalog: true,
      settings_revision: 'rev-other-2'
    })
    await tick()
    tree = app.renderPage()
    assert.ok(findNodes(tree, n => n.type === app.Button && n.props.children === 'Save')[0])
  } finally { app.stop() }
})

test('deliver() updates readinessState on readiness failure reasons and stops subsequent prompt POSTs', async () => {
  for (const reason of ['not_configured', 'invalid_routing', 'generation_unavailable']) {
    const app = await load({ nativePet: true })
    try {
      app.requests.at(-1).resolve({ state: 'ready' })
      await tick()
      const id = app.api.beginQuip('first prompt')
      assert.ok(id)
      assert.equal(app.requests.at(-1).path, '/quip')
      app.requests.at(-1).resolve({ request_id: id, quip: null, reason })
      await tick()
      assert.equal(app.api.getReadiness(), reason)
      assert.equal(app.spoken.length, 1)

      const countBefore = app.requests.length
      assert.equal(app.api.beginQuip('second prompt must not leave renderer'), null)
      assert.equal(app.requests.length, countBefore)
      assert.equal(app.spoken.length, 2)
    } finally { app.stop() }
  }
})
