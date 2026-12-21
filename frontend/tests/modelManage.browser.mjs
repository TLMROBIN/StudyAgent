import assert from 'node:assert/strict'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'

const playwrightPath = process.env.PLAYWRIGHT_MODULE || 'playwright'
const { chromium } = await import(playwrightPath)
const base = new URL(process.env.MODEL_TEST_URL || 'http://127.0.0.1:15143')
assert.equal(base.hostname, '127.0.0.1', 'Browser tests must only target localhost')

const screenshotDir = process.env.MODEL_SCREENSHOTS || ''
if (screenshotDir) mkdirSync(screenshotDir, { recursive: true })

const SECRET_SENTINEL = 'synthetic-api-credential-sentinel-9999'

const browser = await chromium.launch({
  channel: 'chrome',
  args: ['--disable-background-networking'],
})

async function openAdmin(viewport, { hasTouch = false, collapseSidebar = false } = {}) {
  const context = await browser.newContext({
    baseURL: base.href,
    viewport,
    hasTouch,
    serviceWorkers: 'block',
  })
  await context.addInitScript(({ collapsed }) => {
    localStorage.setItem('studyagent-access-token', 'synthetic-admin-token')
    localStorage.setItem('studyagent-campus-sso-session', '1')
    localStorage.setItem('studyagent-sidebar-collapsed', collapsed ? '1' : '0')
  }, { collapsed: collapseSidebar })
  await context.route('**/*', (route) => {
    const reqUrl = new URL(route.request().url())
    return reqUrl.origin === base.origin ? route.continue() : route.abort()
  })
  const page = await context.newPage()
  const pageErrors = []
  page.on('pageerror', err => pageErrors.push(err.message))
  await page.goto(new URL('/admin/models', base).href, { waitUntil: 'networkidle' })
  await page.getByRole('heading', { name: '模型管理', level: 2 }).waitFor({ state: 'visible' })
  return { context, page, pageErrors }
}

async function shot(page, name, fullPage = false) {
  if (!screenshotDir) return
  await page.screenshot({
    path: join(screenshotDir, `${name}.png`),
    fullPage,
    animations: 'disabled',
  })
}

async function assertNoSecretLeak(page, context) {
  const html = await page.content()
  const text = await page.locator('body').innerText()
  assert.ok(!html.includes(SECRET_SENTINEL), 'Secret leaked in DOM HTML!')
  assert.ok(!text.includes(SECRET_SENTINEL), 'Secret leaked in page text!')
  const accountsText = await (await context.request.get('/api/llm-providers/accounts')).text()
  const modelsText = await (await context.request.get('/api/llm-providers/models')).text()
  const routingText = await (await context.request.get('/api/llm-providers/models/routing')).text()
  assert.ok(!accountsText.includes(SECRET_SENTINEL), 'Secret leaked in accounts API!')
  assert.ok(!modelsText.includes(SECRET_SENTINEL), 'Secret leaked in models API!')
  assert.ok(!routingText.includes(SECRET_SENTINEL), 'Secret leaked in routing API!')
}

async function assertNoHorizontalOverflow(page, label) {
  const metrics = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }))
  assert.ok(
    metrics.scrollWidth <= metrics.clientWidth + 1,
    `${label}: horizontal overflow detected (${metrics.scrollWidth} > ${metrics.clientWidth})`,
  )
}

try {
  // === 1. Desktop (1440x900): Full 6-sample + idle/removable verification ===
  const { context, page, pageErrors } = await openAdmin({ width: 1440, height: 900 })
  await assertNoHorizontalOverflow(page, 'desktop-1440')
  await assertNoSecretLeak(page, context)

  // Verify top routing summary
  const summary = page.locator('.routing-summary')
  const summaryText = await summary.innerText()
  assert.match(summaryText, /默认答疑/)
  assert.match(summaryText, /ESM Qwen3\.7 Plus/)
  assert.match(summaryText, /MiniMax M3\.1-Flash → GLM-5\.3-Flash/)
  assert.match(summaryText, /后台分配/)
  assert.match(summaryText, /部署设置/)
  assert.match(summaryText, /1\. Qwen3\.8 Flash Vision → 2\. MiniMax M3\.1-Flash → 3\. Qwen3 VL 235B A22B Vision → 4\. Qwen3 VL 30B A3B Vision → 5\. ESM Qwen3\.7 Plus/)

  // Verify each of the 6 core samples + 2 extra samples
  const row = key => page.locator(`li.model-row[data-model-key="${key}"]`)

  // 1) GLM-5.3-Flash
  const glmRow = row('glm-5.3-flash-chat')
  const glmText = await glmRow.innerText()
  assert.match(glmText, /含点旧 Key/)
  assert.match(glmText, /输入学科判断/)
  assert.match(glmText, /备用模型（第 2 顺位）/)
  assert.match(glmText, /TOPIC_CLASSIFIER_FALLBACK_MODEL_KEY/)
  assert.match(glmText, /普通新答疑菜单隐藏/)
  assert.match(glmText, /历史引用/)
  assert.match(glmText, /停用/)
  const glmDeleteBtn = glmRow.getByRole('button', { name: '删除 GLM-5.3-Flash' })
  assert.equal(await glmDeleteBtn.isDisabled(), true)
  assert.ok(await glmDeleteBtn.getAttribute('aria-describedby'))
  await glmRow.locator('details.blocker-details summary').click()
  const glmBlockerText = await glmRow.locator('.blocker-panel').innerText()
  assert.match(glmBlockerText, /无法在本页或「系统参数」页直接修改/)
  assert.match(glmBlockerText, /TOPIC_CLASSIFIER_FALLBACK_MODEL_KEY/)

  // 2) Qwen3.8 Flash Vision
  const qwen38Row = row('qwen3.8-flash-vision')
  const qwen38Text = await qwen38Row.innerText()
  assert.match(qwen38Text, /含点旧 Key/)
  assert.match(qwen38Text, /全局拍照第 1 位/)
  assert.match(qwen38Text, /不支持纯文本答疑/)
  assert.ok(!qwen38Text.includes('历史引用'), 'Dedicated vision model without history should not claim history ref')
  assert.equal(await qwen38Row.getByRole('button', { name: '删除 Qwen3.8 Flash Vision' }).isDisabled(), true)

  // 3) MiniMax M3.1-Flash
  const miniRow = row('minimax-m3-1-flash')
  const miniText = await miniRow.innerText()
  assert.match(miniText, /文字答疑/)
  assert.match(miniText, /手选答疑/)
  assert.match(miniText, /全局拍照第 2 位/)
  assert.match(miniText, /选中拍照前移/)
  assert.match(miniText, /OCR 前视觉/)
  assert.match(miniText, /输入学科判断/)
  assert.match(miniText, /主模型（第 1 顺位）/)
  assert.match(miniText, /后台「模型用途」分配/)
  assert.match(miniText, /历史引用/)

  // 4) Qwen3 VL 235B A22B Vision
  const vl235Row = row('qwen3-vl-235b-a22b-vision')
  assert.match(await vl235Row.innerText(), /全局拍照第 3 位/)

  // 5) Qwen3 VL 30B A3B Vision
  const vl30Row = row('qwen3-vl-30b-a3b-vision')
  assert.match(await vl30Row.innerText(), /全局拍照第 4 位/)

  // 6) ESM Qwen3.7 Plus
  const esmRow = row('esm-qwen3-7-plus')
  const esmText = await esmRow.innerText()
  assert.match(esmText, /默认答疑（第 1 顺位）/)
  assert.match(esmText, /手选答疑/)
  assert.match(esmText, /全局拍照第 5 位/)
  assert.match(esmText, /默认\/手选拍照前移/)
  assert.ok(!esmText.includes('OCR 前视觉'), 'ESM should not show OCR-first when disabled')
  assert.match(esmText, /历史引用/)

  // 7) Retired legacy model: explicit 无当前用途 + separate 历史引用 + delete disabled
  const retiredRow = row('retired-legacy-model')
  const retiredText = await retiredRow.innerText()
  assert.match(retiredText, /无当前用途/)
  assert.match(retiredText, /历史引用/)
  assert.equal(await retiredRow.getByRole('button', { name: '删除 已退役旧模型' }).isDisabled(), true)

  // 8) Clean removable model: explicit 无当前用途 + delete ENABLED
  const cleanRow = row('clean-removable-model')
  assert.match(await cleanRow.innerText(), /无当前用途/)
  assert.equal(await cleanRow.getByRole('button', { name: '删除 待清理草稿模型' }).isDisabled(), false)

  // === 2. Connection probes: Failed, Untested, Passed (strictly separated from config) ===
  await glmRow.getByRole('button', { name: '测试连接 GLM-5.3-Flash' }).click()
  await glmRow.locator('.probe-pill--failed').waitFor({ state: 'visible' })
  const glmProbeText = await glmRow.locator('.probe-panel').innerText()
  assert.match(glmProbeText, /文本流式失败/)
  assert.match(glmProbeText, /图片未验证（能力未开启）/)
  assert.match(glmProbeText, /不代表该模型已自动移出当前配置/)

  await vl235Row.getByRole('button', { name: '测试连接 Qwen3 VL 235B A22B Vision' }).click()
  await vl235Row.locator('.probe-pill--failed').waitFor({ state: 'visible' })
  const vl235ProbeText = await vl235Row.locator('.probe-panel').innerText()
  assert.match(vl235ProbeText, /文本流式未验证（能力未开启）/)
  assert.match(vl235ProbeText, /图片失败/)
  assert.equal(await vl235Row.locator('.probe-pill--untested').count(), 1, 'Untested text check must use untested style, not failed')

  await esmRow.getByRole('button', { name: '测试连接 ESM Qwen3.7 Plus' }).click()
  await esmRow.locator('.probe-pill--passed').nth(1).waitFor({ state: 'visible' })
  const esmProbeText = await esmRow.locator('.probe-panel').innerText()
  assert.match(esmProbeText, /文本流式已验证/)
  assert.match(esmProbeText, /图片已验证/)

  await qwen38Row.getByRole('button', { name: '测试连接 Qwen3.8 Flash Vision' }).click()
  await qwen38Row.locator('.probe-pill--passed').waitFor({ state: 'visible' })
  const qwen38ProbeText = await qwen38Row.locator('.probe-panel').innerText()
  assert.match(qwen38ProbeText, /文本流式未验证（能力未开启）/)
  assert.match(qwen38ProbeText, /图片已验证/)

  await miniRow.getByRole('button', { name: '测试连接 MiniMax M3.1-Flash' }).click()
  await miniRow.locator('.probe-pill--passed').nth(1).waitFor({ state: 'visible' })

  await shot(page, 'desktop-1440-overview-top', false)
  await shot(page, 'desktop-1440-full', true)

  // Verify ESM probe used >= 256 completion tokens (357a86e integration)
  const probeCalls = await (await context.request.get('/api/__fixture__/probe-calls')).json()
  const esmImageCall = probeCalls.find(call => call.model === 'qwen/qwen3.7-plus/v2' && !call.stream)
  assert.ok(esmImageCall && esmImageCall.max_completion_tokens >= 256, `Expected ESM image probe budget >= 256, got ${JSON.stringify(esmImageCall)}`)

  // === 3. Blocker guide button navigation ===
  await miniRow.getByRole('button', { name: '前往调整学科主模型' }).click()
  await page.waitForTimeout(250)
  const activeElementId = await page.evaluate(() => document.activeElement?.id || '')
  assert.equal(activeElementId, 'topic-primary', 'Topic primary guide button should focus #topic-primary')

  // === 4. Legacy dotted key editing via real UI + API ===
  // 4a. GLM (locked key, dotted legacy value): edit description & save -> PUT 200
  await glmRow.getByRole('button', { name: '编辑 GLM-5.3-Flash' }).click()
  const dialog = page.getByRole('dialog', { name: '编辑模型' })
  await dialog.waitFor({ state: 'visible' })
  const keyInput = dialog.locator('#model-key')
  assert.equal(await keyInput.inputValue(), 'glm-5.3-flash-chat')
  assert.equal(await keyInput.isEditable(), false, 'Referenced/historical GLM key should stay readonly')
  assert.match(await dialog.locator('#model-key-hint').innerText(), /含点内部 Key.*供应商模型 ID/)
  assert.match(await dialog.locator('#upstream-model-hint').innerText(), /上游请求实际发送的模型 ID/)
  assert.equal(await dialog.getByRole('button', { name: '删除受限' }).isDisabled(), true)
  await shot(page, 'desktop-1440-glm-edit-dialog', false)

  await dialog.locator('#model-description').fill('通过 UI 编辑含点旧 Key 后成功保存')
  const glmPutPromise = page.waitForResponse(
    resp => resp.url().includes('/api/llm-providers/models/') && resp.request().method() === 'PUT',
  )
  await dialog.getByRole('button', { name: '保存模型' }).click()
  const glmPutResp = await glmPutPromise
  assert.equal(glmPutResp.status(), 200, 'GLM legacy dotted key PUT must succeed with 200')
  const glmSaved = await glmPutResp.json()
  assert.equal(glmSaved.model_key, 'glm-5.3-flash-chat')
  assert.equal(glmSaved.description, '通过 UI 编辑含点旧 Key 后成功保存')
  await dialog.waitFor({ state: 'hidden' })

  // 4b. Qwen3.8 Flash Vision (unlocked key, dotted legacy value):
  // First verify actively changing key to invalid dotted value is caught by client validation
  await qwen38Row.getByRole('button', { name: '编辑 Qwen3.8 Flash Vision' }).click()
  await dialog.waitFor({ state: 'visible' })
  assert.equal(await keyInput.inputValue(), 'qwen3.8-flash-vision')
  assert.equal(await keyInput.isEditable(), true, 'Unreferenced/no-history model key can be intentionally renamed')
  await keyInput.fill('bad.renamed.key')
  await dialog.getByRole('button', { name: '保存模型' }).click()
  const formErr = dialog.locator('.form-error')
  await formErr.waitFor({ state: 'visible' })
  assert.match(await formErr.innerText(), /内部模型 Key.*供应商模型 ID/)
  assert.equal(await keyInput.getAttribute('aria-invalid'), 'true')

  // Now restore original legacy key and save description -> PUT 200!
  await keyInput.fill('qwen3.8-flash-vision')
  await dialog.locator('#model-description').fill('原含点旧 Key 保持不变可正常保存')
  const qwenPutPromise = page.waitForResponse(
    resp => resp.url().includes('/api/llm-providers/models/') && resp.request().method() === 'PUT',
  )
  await dialog.getByRole('button', { name: '保存模型' }).click()
  const qwenPutResp = await qwenPutPromise
  assert.equal(qwenPutResp.status(), 200, 'Qwen3.8 legacy dotted key unchanged PUT must succeed with 200')
  assert.equal((await qwenPutResp.json()).model_key, 'qwen3.8-flash-vision')
  await dialog.waitFor({ state: 'hidden' })

  // 4c. Adding a NEW model with dotted key must be rejected with clear copy
  await page.getByRole('button', { name: '添加模型' }).click()
  const addDialog = page.getByRole('dialog', { name: '添加模型' })
  await addDialog.waitFor({ state: 'visible' })
  await addDialog.locator('.el-select__wrapper').first().click()
  await page.locator('.el-select-dropdown__item:visible').first().click()
  await addDialog.locator('#upstream-model').fill('vendor/model.v2')
  await addDialog.locator('#model-key').fill('new.invalid.key')
  await addDialog.locator('#model-name').fill('测试新模型')
  await addDialog.getByRole('button', { name: '创建模型' }).click()
  await addDialog.locator('.form-error').waitFor({ state: 'visible' })
  assert.match(await addDialog.locator('.form-error').innerText(), /内部模型 Key.*供应商模型 ID/)
  await addDialog.getByRole('button', { name: '取消' }).click()
  await addDialog.waitFor({ state: 'hidden' })

  // === 5. Unblocked model delete: MUST show confirmation and call DELETE 204 ===
  await cleanRow.getByRole('button', { name: '删除 待清理草稿模型' }).click()
  const confirmDialog = page.locator('.el-message-box')
  await confirmDialog.waitFor({ state: 'visible' })
  assert.match(await confirmDialog.innerText(), /服务端将再次校验/)
  const deletePromise = page.waitForResponse(
    resp => resp.url().includes('/api/llm-providers/models/') && resp.request().method() === 'DELETE',
  )
  await confirmDialog.getByRole('button', { name: '确认删除' }).click()
  assert.equal((await deletePromise).status(), 204)
  await cleanRow.waitFor({ state: 'detached' })

  // === 6. Degraded mode: legacy routing payload (missing new fields) ===
  await context.request.post('/api/__fixture__/mode', { data: { routing: 'legacy_routing' } })
  await page.getByRole('button', { name: '刷新' }).click()
  await page.waitForTimeout(350)
  const legacyGlmDelete = row('glm-5.3-flash-chat').getByRole('button', { name: '删除 GLM-5.3-Flash' })
  assert.equal(await legacyGlmDelete.isDisabled(), false, 'When delete_blockers absent, delete stays clickable and server enforces 409')
  await legacyGlmDelete.click()
  await page.locator('.el-message-box').waitFor({ state: 'visible' })
  const blockedDeleteResp = page.waitForResponse(
    resp => resp.url().includes('/api/llm-providers/models/') && resp.request().method() === 'DELETE',
  )
  await page.locator('.el-message-box').getByRole('button', { name: '确认删除' }).click()
  assert.equal((await blockedDeleteResp).status(), 409, 'Server 409 delete protection must remain intact')
  await page.waitForTimeout(250)

  // === 7. Degraded mode: routing endpoint HTTP 500 ===
  await context.request.post('/api/__fixture__/mode', { data: { routing: 'routing_500' } })
  await page.getByRole('button', { name: '刷新' }).click()
  await page.locator('.status-banner--warn').waitFor({ state: 'visible' })
  assert.match(await page.locator('.status-banner--warn').innerText(), /降级展示模型列表/)
  assert.equal(await page.locator('li.model-row').count(), 7, 'Models must still render when routing fails')
  await shot(page, 'desktop-1440-routing-degraded', false)

  // Restore normal mode
  await context.request.post('/api/__fixture__/mode', { data: { routing: 'normal' } })
  assert.deepEqual(pageErrors, [], `Unexpected desktop page errors: ${pageErrors.join('; ')}`)
  await assertNoSecretLeak(page, context)
  await context.close()
  console.log('PASS desktop 1440x900: 6 samples, probes, legacy dotted keys, delete blockers & confirm, degradation, zero secret leak')

  // === 8. Tablet Landscape (1024x768) with sidebar expanded & collapsed ===
  for (const collapseSidebar of [false, true]) {
    const label = collapseSidebar ? 'tablet-1024x768-collapsed' : 'tablet-1024x768-expanded'
    const tablet = await openAdmin({ width: 1024, height: 768 }, { hasTouch: true, collapseSidebar })
    await assertNoHorizontalOverflow(tablet.page, label)
    await assertNoSecretLeak(tablet.page, tablet.context)
    // Verify touch target heights on action buttons >= 44px
    const minButtonHeight = await tablet.page.evaluate(() => {
      const buttons = [...document.querySelectorAll('.model-controls .table-action-group button')]
      return Math.min(...buttons.map(btn => btn.getBoundingClientRect().height))
    })
    assert.ok(minButtonHeight >= 44, `${label}: expected action button height >= 44px, got ${minButtonHeight}`)
    await shot(tablet.page, label, false)
    if (collapseSidebar) {
      await shot(tablet.page, `${label}-full`, true)
    }
    assert.deepEqual(tablet.pageErrors, [], `Unexpected ${label} page errors`)
    await tablet.context.close()
    console.log(`PASS ${label} (touch target min height: ${minButtonHeight}px, no overflow)`)
  }
} finally {
  await browser.close()
}
