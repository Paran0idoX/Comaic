/** 快速选图离线验收：使用内存 API，不读取业务数据库，也不调用真实生成服务。 */
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const net = require('node:net')
const { spawn } = require('node:child_process')
const { chromium } = require(process.env.PLAYWRIGHT_MODULE_PATH || 'playwright')
const root = path.resolve(__dirname, '../../..')
const artifacts = path.join(root, '.codex-artifacts', `reference-quick-picker-${Date.now()}`)
const base = 'http://127.0.0.1:15274', api = 'http://127.0.0.1:18124'
const children = [], logs = [], checks = [], geometry = [], errors = []
let context, page
fs.mkdirSync(artifacts, { recursive: true })

async function freePort(port) {
  await new Promise((resolve, reject) => {
    const server = net.createServer()
    server.once('error', reject)
    server.listen(port, '127.0.0.1', () => server.close(resolve))
  })
}
function start(command, args, name) {
  const log = fs.createWriteStream(path.join(artifacts, `${name}.log`)); logs.push(log)
  const child = spawn(command, args, { cwd: root, windowsHide: true, env: process.env })
  child.stdout.pipe(log); child.stderr.pipe(log); children.push(child)
}
async function waitFor(url) {
  let lastError
  for (let i = 0; i < 80; i++) {
    try { if ((await fetch(url)).ok) return } catch (error) { lastError = error.cause || error }
    await new Promise(resolve => setTimeout(resolve, 250))
  }
  throw Error(`Server did not start: ${url}: ${lastError}`)
}
async function request(route, data, method = 'POST') {
  const options = { method, headers: { 'Content-Type': 'application/json' } }
  if (method !== 'GET' && method !== 'HEAD') options.body = JSON.stringify(data)
  const response = await fetch(`${api}${route}`, options)
  assert.ok(response.ok, `${method} ${route}: ${response.status}`)
  return response.json()
}
async function createTask(category, ownerId, count = 4, roles, outfitId = 601) {
  roles ||= category === 'character' ? ['identity_face', 'identity_full_body', 'identity_side', 'identity_back'] : [category === 'scene' ? 'scene_master' : 'prop_reference']
  const submission = await request('/api/references/projects/1/generation-tasks', {
    entity_type: category,
    character_id: category === 'character' ? ownerId : null,
    scene_id: category === 'scene' ? ownerId : null,
    prop_id: category === 'prop' ? ownerId : null,
    outfit_variant_id: category === 'character' ? outfitId : null,
    tool_preset_id: 1, roles, candidate_count: count,
    prompts: Object.fromEntries(roles.map(role => [role, { positive: 'Offline fixture', negative: '' }])),
  })
  return submission.task ?? submission
}
const dialog = () => page.locator('.reference-quick-dialog:visible')
const cards = () => dialog().locator('.quick-image')
const confirm = (card = dialog().locator('.quick-image.is-selected')) => card.getByRole('button', { name: '确认可用', exact: true })
async function ready() {
  await page.waitForFunction(() => {
    return document.querySelector('.reference-quick-dialog') && !document.querySelector('.reference-quick-dialog .el-button.is-loading') &&
      ![...document.querySelectorAll('.el-loading-mask')].some(el => el.getBoundingClientRect().width && el.getBoundingClientRect().height)
  })
  await page.waitForTimeout(350)
}
async function choose(label, name, search) {
  const input = dialog().getByRole('combobox', { name: label, exact: true })
  await dialog().locator('.quick-field').filter({ hasText: label }).locator('.el-select__wrapper').click()
  if (search) await input.fill(search)
  await page.locator('.el-select-dropdown:visible').getByText(name, { exact: true }).click()
  await ready()
}
async function capture(name) {
  const bounds = await dialog().evaluate(el => {
    const rect = node => { const r = node.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, left: r.left, right: r.right } }
    const body = el.querySelector('.el-dialog__body')
    return { dialog: rect(el), footer: rect(el.querySelector('.el-dialog__footer')), header: rect(el.querySelector('.el-dialog__header')),
      width: el.clientWidth, scrollWidth: el.scrollWidth, bodyHeight: body.clientHeight, bodyScrollHeight: body.scrollHeight,
      documentWidth: document.documentElement.clientWidth, documentScrollWidth: document.documentElement.scrollWidth }
  })
  const size = page.viewportSize(); geometry.push({ name, size, ...bounds })
  assert.ok(bounds.dialog.top >= 0 && bounds.dialog.bottom <= size.height + 1, `${name}: dialog stays in viewport`)
  assert.ok(bounds.footer.bottom <= size.height && bounds.bodyHeight > 0, `${name}: footer remains visible`)
  assert.ok(bounds.scrollWidth <= bounds.width + 1 && bounds.documentScrollWidth <= bounds.documentWidth + 1, `${name}: no horizontal overflow`)
  assert.equal(/\b(?:referenceLibrary|visualSettings)\.[a-zA-Z]+/.test(await dialog().innerText()), false, `${name}: translated UI`)
  for (const button of await dialog().locator('.quick-approve').all()) {
    const position = await button.evaluate(el => {
      const button = el.getBoundingClientRect(), media = el.closest('.quick-image-media').getBoundingClientRect()
      return { left: button.left - media.left, right: media.right - button.right, top: button.top - media.top, bottom: media.bottom - button.bottom }
    })
    assert.ok(Object.values(position).every(value => value >= -1), `${name}: confirmation button stays on its image`)
  }
  await page.screenshot({ path: path.join(artifacts, `${name}.png`) })
  return bounds
}
async function check(name, fn) { await fn(); checks.push(name); console.log(`PASS ${name}`) }

;(async () => {
  await Promise.all([freePort(18124), freePort(15274)])
  start(process.env.COMAIC_TEST_PYTHON || 'python', [path.join(root, 'frontend/tests/mock_workspace_api.py'), '--port', '18124'], 'backend')
  start(process.execPath, [path.join(root, 'frontend/node_modules/vite/bin/vite.js'), 'preview', '--config', path.join(__dirname, 'vite.config.mjs')], 'frontend')
  await Promise.all([waitFor(`${api}/api/projects`), waitFor(base)])
  const secondOutfit = await request('/api/visual-settings/projects/1/outfits', {
    character_id: 11, key: 'rain-outfit', name: '雨天外套', garment_components: ['绿色雨衣'],
    layer_order: [], colors: ['绿色'], materials: [], patterns: [], accessories: ['雨伞'], trigger_tokens: [],
  })
  const scenes = []
  for (let i = 0; i < 40; i++) {
    scenes.push(await request('/api/visual-settings/projects/1/scenes', { name: `${String(i + 1).padStart(2, '0')} · ${i === 2 ? '超长场景名称用于测试搜索和窄屏展示'.repeat(4) : '验收场景'}`, environment_details: '离线测试场景' }))
  }
  const old = await createTask('scene', 51, 1), latest = await createTask('scene', 51)
  let longHistory
  for (const scene of scenes.slice(1)) {
    if (scene === scenes[2]) longHistory = await createTask('scene', scene.id, 1)
    const task = await createTask('scene', scene.id, scene === scenes[1] ? 1 : 4)
    if (scene === scenes[1]) await request(`/api/references/images/${task.candidates[0].roles.scene_master.images[0].id}/approve`)
  }
  const characterTask = await createTask('character', 11, 4)
  await createTask('prop', 52, 2)
  const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/Z1kAAAAASUVORK5CYII=', 'base64')
  const upload = new FormData()
  for (const [key, value] of Object.entries({ entity_type: 'scene', scene_id: '51', role: 'scene_master', approve: 'false' })) upload.set(key, value)
  upload.set('file', new Blob([png], { type: 'image/png' }), 'quick-picker-fixture.png')
  const uploadResponse = await fetch(`${api}/api/visual-settings/projects/1/assets/upload`, { method: 'POST', body: upload })
  assert.ok(uploadResponse.ok); const draft = await uploadResponse.json()
  // 多张上传草稿让桌面也产生图片滚动，验证头部选择器与底部操作不随图片移动。
  upload.set('scene_id', String(scenes[2].id))
  for (let i = 0; i < 8; i++) {
    const response = await fetch(`${api}/api/visual-settings/projects/1/assets/upload`, { method: 'POST', body: upload })
    assert.ok(response.ok)
  }

  context = await chromium.launchPersistentContext(path.join(artifacts, 'browser-profile'), {
    headless: true, viewport: { width: 1440, height: 1000 },
    ...(process.env.COMAIC_BROWSER_EXECUTABLE ? { executablePath: process.env.COMAIC_BROWSER_EXECUTABLE } : {}),
  })
  await context.tracing.start({ screenshots: true, snapshots: true, sources: true })
  page = await context.newPage(); page.setDefaultTimeout(8000)
  page.on('pageerror', error => errors.push(String(error)))
  await page.addInitScript(() => localStorage.setItem('comaic-locale', 'zh'))
  await page.route('**/*', route => new URL(route.request().url()).hostname === '127.0.0.1' ? route.continue() : route.abort())
  await page.goto(`${base}/visual-settings?project_id=1&script_id=101&tab=references&reference_category=scene&scene_id=51`)
  await page.getByRole('button', { name: '逐张挑图', exact: true }).click(); await ready()

  await check('默认最新候选和上传草稿，无默认选中，支持历史记录切换', async () => {
    assert.equal(await cards().count(), 5); assert.equal(await dialog().locator('.quick-image.is-selected').count(), 0)
    assert.equal(await dialog().locator('.quick-approve').count(), 5)
    assert.equal(await confirm(cards().first()).isEnabled(), true)
    assert.equal(await dialog().locator('.el-dialog__footer').getByRole('button', { name: '确认可用', exact: true }).count(), 0)
    const taskField = dialog().locator('.quick-field').filter({ hasText: '生成记录' })
    assert.ok((await taskField.innerText()).includes('模拟生图工具'))
    assert.equal((await taskField.innerText()).includes(`#${latest.id}`), false)
    await taskField.locator('.el-select__wrapper').click()
    await page.locator('.el-select-dropdown:visible .el-select-dropdown__item').nth(1).click(); await ready()
    assert.equal(await cards().count(), 2)
    await taskField.locator('.el-select__wrapper').click()
    await page.locator('.el-select-dropdown:visible .el-select-dropdown__item').nth(0).click(); await ready()
    assert.equal(await cards().count(), 5)
  })
  await check('大图预览独立于选中，键盘选图，失败停留并允许成功后重试', async () => {
    await cards().first().getByRole('button', { name: /放大预览/ }).click()
    await page.locator('.el-image-viewer__wrapper:visible').waitFor()
    await page.screenshot({ path: path.join(artifacts, 'large-preview.png') })
    await page.locator('.el-image-viewer__close').click(); assert.equal(await dialog().locator('.quick-image.is-selected').count(), 0)
    await cards().first().locator('.quick-image-trigger').focus(); await page.keyboard.press('Enter'); assert.equal(await confirm().isEnabled(), true)
    const imageId = latest.candidates[0].roles.scene_master.images[0].id
    await page.route(`**/api/references/images/${imageId}/approve*`, route => route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ detail: { code: 'reference.input.file_changed', message: 'Offline failure' } }) }))
    await confirm().click(); await ready()
    assert.equal(new URL(page.url()).searchParams.get('scene_id'), '51')
    assert.equal(await dialog().locator('.quick-image.is-selected').count(), 1)
    await page.unroute(`**/api/references/images/${imageId}/approve*`)
    await confirm().click(); await page.waitForURL(url => url.searchParams.get('scene_id') === String(scenes[0].id)); await ready()
    assert.equal(await cards().count(), 0); assert.equal(await dialog().locator('.quick-approve').count(), 0)
    await dialog().getByRole('button', { name: '下一个', exact: true }).click(); await ready()
    assert.equal(new URL(page.url()).searchParams.get('scene_id'), String(scenes[1].id))
    assert.equal(await dialog().getByText('已确认', { exact: true }).count(), 2)
  })
  await check('40 个场景搜索、长名称、桌面与窄屏，图片独立滚动且操作始终可见', async () => {
    await choose('参考对象', `${scenes[2].name} · 已确认 0 张`, '超长')
    await page.waitForFunction(() => !document.querySelector('.el-message'))
    for (const size of [{ width: 1440, height: 1000 }, { width: 1280, height: 900 }, { width: 390, height: 844 }, { width: 390, height: 600 }, { width: 360, height: 640 }]) {
      await page.setViewportSize(size); await page.waitForTimeout(150)
      const before = await capture(`long-name-${size.width}-${size.height}`)
      await dialog().locator('.el-dialog__body').evaluate(el => { el.scrollTop = el.scrollHeight })
      const after = await capture(`scrolled-${size.width}-${size.height}`)
      assert.equal(before.header.top, after.header.top); assert.equal(before.footer.bottom, after.footer.bottom)
      assert.ok(after.bodyScrollHeight > after.bodyHeight, 'Image body scrolls within the dialog')
    }
    const historyField = dialog().locator('.quick-field').filter({ hasText: '生成记录' })
    await historyField.locator('.el-select__wrapper').click()
    await page.locator('.el-select-dropdown:visible .el-select-dropdown__item').nth(1).click(); await ready()
    assert.equal(await dialog().locator('.el-dialog__body').evaluate(el => el.scrollTop), 0, 'Changing history resets gallery scroll')
    await page.setViewportSize({ width: 1440, height: 1000 })
    await choose('参考对象', `${scenes.at(-1).name} · 已确认 0 张`, '40')
    await confirm(cards().first()).click(); await ready()
    await dialog().getByText('已到本类别最后一个对象', { exact: true }).waitFor()
    assert.equal(await dialog().getByRole('button', { name: '下一个', exact: true }).isDisabled(), true)
  })
  await check('人物确认后停留，其他视角与造型可见，物品末尾停留及关闭重开', async () => {
    await dialog().getByText('人物', { exact: true }).click(); await ready()
    assert.equal(await cards().count(), 16)
    assert.ok(await dialog().getByText('维修工作服 · v1 · 工具包', { exact: true }).count() > 0)
    await confirm(cards().first()).click(); await ready()
    assert.equal(new URL(page.url()).searchParams.get('character_id'), '11')
    assert.equal(await dialog().locator('.quick-image.is-selected').count(), 0)
    const firstFaceId = characterTask.candidates[0].roles.identity_face.images[0].id
    const secondFaceId = characterTask.candidates[1].roles.identity_face.images[0].id
    const faceCard = id => dialog().locator(`[data-image-key="image-${id}"]`)
    await confirm(faceCard(secondFaceId)).click(); await ready()
    assert.equal(await faceCard(firstFaceId).getByText('待确认', { exact: true }).count(), 1)
    assert.equal(await confirm(faceCard(firstFaceId)).isEnabled(), true)
    assert.equal(await faceCard(secondFaceId).getByText('已确认', { exact: true }).count(), 1)
    const assetsBefore = await (await fetch(`${api}/api/visual-settings/projects/1/assets`)).json()
    await confirm(faceCard(firstFaceId)).click(); await ready()
    const assetsAfter = await (await fetch(`${api}/api/visual-settings/projects/1/assets`)).json()
    assert.equal(assetsBefore.length, assetsAfter.length, 'Reselecting a candidate reuses its saved original')
    assert.equal(assetsAfter.filter(asset => asset.entity_type === 'character' && asset.role === 'identity_face' && asset.status === 'approved').length, 1)
    assert.equal(await confirm(faceCard(secondFaceId)).isEnabled(), true)
    await dialog().getByText('道具', { exact: true }).click(); await ready()
    await confirm(cards().first()).click(); await ready()
    assert.equal(new URL(page.url()).searchParams.get('prop_id'), '52')
    await dialog().getByText('已到本类别最后一个对象', { exact: true }).waitFor()
    await dialog().getByRole('button', { name: '关闭', exact: true }).click()
    await page.locator('.reference-quick-dialog').waitFor({ state: 'hidden' })
    await page.getByRole('button', { name: '逐张挑图', exact: true }).click(); await ready()
    assert.equal(new URL(page.url()).searchParams.get('reference_category'), 'prop')
    assert.equal(await dialog().locator('.quick-image.is-selected').count(), 0)
  })
  await check('同人物多造型批量生成，脸部一组、身体分组，并逐造型快速确认', async () => {
    await dialog().getByRole('button', { name: '关闭', exact: true }).click()
    await page.getByRole('button', { name: '批量生成参考图', exact: true }).click()
    const batch = page.locator('.reference-batch-dialog:visible')
    await batch.locator('.batch-category').first().locator('.el-select__wrapper').click()
    await page.locator('.el-select-dropdown:visible').getByText('林夏', { exact: true }).click()
    await batch.locator('.batch-dialog-heading').click()
    const options = batch.locator('.batch-owner-options').filter({ hasText: '林夏' })
    await options.locator('.el-select__wrapper').first().click()
    await page.locator('.el-select-dropdown:visible').getByText(`雨天外套 · v${secondOutfit.version} · 雨伞`, { exact: true }).click()
    await batch.locator('.batch-dialog-heading').click()
    await batch.getByText('已选 1 个对象，拆分为 3 个任务，共 6 次出图请求。', { exact: true }).waitFor()
    await batch.getByRole('button', { name: '准备提示词', exact: true }).click()
    await batch.getByRole('button', { name: '提交整批生成', exact: true }).waitFor()
    assert.equal(await batch.locator('.el-collapse-item').filter({ hasText: '生成中' }).count(), 0)
    await batch.getByRole('button', { name: '提交整批生成', exact: true }).click()
    await batch.getByText('图片生成进度：6 / 6 已完成', { exact: true }).waitFor()
    await page.screenshot({ path: path.join(artifacts, 'multi-outfit-batch.png') })
    const history = (await (await fetch(`${api}/api/references/projects/1/generation-tasks`)).json()).items.slice(0, 3)
    assert.equal(history.filter(task => task.selected_roles.includes('identity_face')).length, 1)
    assert.deepEqual(history.filter(task => task.selected_roles.includes('identity_full_body')).map(task => task.outfit_variant_id).sort((a, b) => a - b), [601, secondOutfit.id])
    await batch.getByRole('button', { name: '关闭', exact: true }).click()
    await page.getByRole('button', { name: '逐张挑图', exact: true }).click(); await ready()
    await dialog().getByText('人物', { exact: true }).click(); await ready()
    await choose('适用造型', '维修工作服 · v1 · 工具包 · 已确认 0 张')
    const body = history.find(task => task.outfit_variant_id === 601)
    const bodyId = body.candidates[0].roles.identity_full_body.images[0].id
    await confirm(dialog().locator(`[data-image-key="image-${bodyId}"]`)).click(); await ready()
    assert.equal(new URL(page.url()).searchParams.get('reference_outfit_id'), '601')
    // 顺序由目录决定，直接搜索另一个造型，再验证导航能回到前一个范围。
    await choose('适用造型', `雨天外套 · v${secondOutfit.version} · 雨伞 · 已确认 0 张`, '雨天')
    const secondBody = history.find(task => task.outfit_variant_id === secondOutfit.id)
    const secondBodyId = secondBody.candidates[0].roles.identity_full_body.images[0].id
    assert.equal(await dialog().locator(`[data-image-key="image-${bodyId}"]`).count(), 0)
    await confirm(dialog().locator(`[data-image-key="image-${secondBodyId}"]`)).click(); await ready()
    const assets = await (await fetch(`${api}/api/visual-settings/projects/1/assets`)).json()
    assert.deepEqual(assets.filter(asset => asset.role === 'identity_full_body' && asset.status === 'approved').map(asset => asset.outfit_variant_id).sort((a, b) => a - b), [601, secondOutfit.id])
    await capture('multi-outfit-desktop')
    await page.setViewportSize({ width: 390, height: 600 }); await capture('multi-outfit-mobile')
    await page.setViewportSize({ width: 360, height: 640 }); await capture('multi-outfit-mobile-narrow')
    await page.setViewportSize({ width: 1440, height: 1000 })
    await dialog().getByRole('button', { name: '下一个造型', exact: true }).click(); await ready()
    assert.equal(new URL(page.url()).searchParams.get('reference_outfit_id'), '601')
  })
  await check('上传草稿确认同步主页面，刷新保持对象，英文窄屏翻译完整', async () => {
    await dialog().getByText('场景', { exact: true }).click(); await ready()
    await choose('参考对象', '雾港维修店 · 已确认 1 张', '雾港')
    await confirm(dialog().locator(`[data-image-key="asset-${draft.id}"]`)).click(); await ready()
    const expected = String(scenes[0].id)
    assert.equal(new URL(page.url()).searchParams.get('scene_id'), expected)
    await dialog().getByRole('button', { name: '关闭', exact: true }).click()
    await page.reload(); await page.getByRole('button', { name: '逐张挑图', exact: true }).click(); await ready()
    assert.equal(new URL(page.url()).searchParams.get('scene_id'), expected)
    await page.evaluate(() => localStorage.setItem('comaic-locale', 'en'))
    // 后续刷新保留英文设置，覆盖完整的新弹窗文案。
    await page.addInitScript(() => localStorage.setItem('comaic-locale', 'en'))
    await page.reload(); await page.getByRole('button', { name: 'Pick Images', exact: true }).click(); await ready()
    await choose('Reference subject', `${scenes[2].name} · 0 approved`, '超长')
    await dialog().locator('.el-dialog__body').evaluate(el => { el.scrollTop = 0 })
    await page.setViewportSize({ width: 390, height: 844 }); await capture('english-mobile')
    await page.setViewportSize({ width: 360, height: 640 }); await capture('english-mobile-narrow')
    await dialog().getByText('Characters', { exact: true }).click(); await ready()
    await choose('Outfit applicability', `雨天外套 · v${secondOutfit.version} · 雨伞 · 1 approved`, '雨天')
    await capture('english-multi-outfit-mobile')
  })
  assert.deepEqual(errors, [])
})().catch(error => { errors.push(error.stack || String(error)); process.exitCode = 1 }).finally(async () => {
  if (page && errors.length) await page.screenshot({ path: path.join(artifacts, 'failure.png') }).catch(() => {})
  if (context) { await context.tracing.stop({ path: path.join(artifacts, 'trace.zip') }).catch(() => {}); await context.close() }
  children.forEach(child => child.kill()); logs.forEach(log => log.end())
  fs.writeFileSync(path.join(artifacts, 'report.json'), JSON.stringify({ checks, errors, geometry }, null, 2))
  console.log(JSON.stringify({ artifacts, checks: checks.length, errors }, null, 2))
})
