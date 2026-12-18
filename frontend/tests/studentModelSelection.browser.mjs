import assert from 'node:assert/strict'
import { join } from 'node:path'

const { chromium, expect } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright/test')
const base = new URL(process.env.MODEL_TEST_URL || 'http://127.0.0.1:15173')
assert.equal(base.hostname, '127.0.0.1')
const browser = await chromium.launch({ channel: 'chrome', args: ['--disable-background-networking'] })

async function openPage(viewport, hasTouch = false) {
  const context = await browser.newContext({ baseURL: base.href, viewport, hasTouch, serviceWorkers: 'block' })
  await context.addInitScript(() => {
    localStorage.setItem('studyagent-access-token', 'synthetic-only')
    localStorage.setItem('studyagent-campus-sso-session', '1')
  })
  await context.route('**/*', route =>
    new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort())
  const page = await context.newPage()
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  await page.goto(new URL('/student', base).href)
  const trigger = page.getByRole('button', { name: /^答疑模型/ })
  await expect(trigger).toContainText('基础答疑（默认）')
  const composer = page.getByRole('textbox', { name: '输入你的问题或当前思路' })
  const dialog = page.getByRole('dialog', { name: '选择答疑模型' })
  return { context, page, errors, trigger, composer, dialog }
}

async function shot(page, name) {
  const dir = process.env.MODEL_SCREENSHOTS
  if (dir) await page.screenshot({ path: join(dir, name + '.png'), animations: 'disabled' })
}

try {
  const { page, context, errors, composer, trigger, dialog } = await openPage({ width: 1440, height: 900 })
  const send = page.getByRole('button', { name: '发送问题', exact: true })
  const option = name => dialog.getByRole('button', { name: new RegExp('^' + name) })
  const closed = async () => {
    await expect(dialog).toBeHidden()
    await expect(trigger).toBeFocused()
  }
  const choose = async name => {
    await trigger.click()
    await option(name).click()
    await closed()
  }
  const posts = []
  page.on('request', request => {
    if (request.method() === 'POST' && /\/api\/chat\/stream(?:\/retry)?$/.test(request.url())) posts.push(request)
  })
  const submission = async (control = send) => {
    const target = page.waitForRequest(request => request.method() === 'POST'
      && /\/api\/chat\/stream(?:\/retry)?$/.test(request.url()))
    await control.click()
    const request = await target
    const form = await new Request(request.url(), { method: 'POST', headers: request.headers(), body: request.postDataBuffer() }).formData()
    return { request, form }
  }
  await expect(trigger).toContainText('4 / 4 次')
  await composer.fill('函数奇偶性怎么判断？')
  await trigger.focus()
  await page.keyboard.press('Enter')
  await expect(dialog).toBeVisible()
  await expect(option('离线答疑')).toBeDisabled()
  await expect(option('离线答疑')).toContainText('模型暂不可用')
  await expect(option('快速答疑')).toContainText('1 / 1 次')
  await expect(option('推理答疑')).toContainText('16,000 / 16,000 Token')
  await expect(option('推理答疑')).toContainText('支持深度推理')
  await expect(option('本地答疑')).toContainText('今日额度不限')
  await expect(option('仅拍照识别')).toHaveCount(0)
  await expect(option('默认模型')).toHaveAttribute('aria-current', 'true')
  assert.match(await dialog.ariaSnapshot(), /button "离线答疑.*模型暂不可用" \[disabled\]/)
  await shot(page, 'desktop-picker')
  await page.keyboard.press('Escape')
  await closed()
  await expect(composer).toHaveValue('函数奇偶性怎么判断？')
  const auto = await submission()
  assert.equal(auto.form.get('llm_model'), null)
  assert.equal(auto.form.get('explicit_model'), null)
  await expect(page.getByText('默认答疑已改用备用模型。', { exact: true }).filter({ visible: true }).last()).toBeVisible()
  await shot(page, 'desktop-default-fallback')
  await expect(trigger).toContainText('3 / 4 次')

  await composer.fill('圆周运动的向心力怎么判断？')
  await trigger.focus()
  await page.keyboard.press('Space')
  await expect(option('快速答疑')).toBeVisible()
  for (let i = 0; i < 10 && !(await option('快速答疑').evaluate(el => el === document.activeElement)); i++) {
    await page.keyboard.press('Tab')
  }
  await expect(option('快速答疑')).toBeFocused()
  await page.keyboard.press('Enter')
  await closed()
  await expect(composer).toHaveValue('圆周运动的向心力怎么判断？')
  const quick = await submission()
  assert.equal(quick.form.get('llm_model'), 'quick')
  assert.equal(quick.form.get('explicit_model'), 'true')
  await expect(trigger).toBeDisabled()
  await expect(trigger).toContainText('0 / 1 次')
  await expect(trigger).toContainText('今日额度已用完')
  await expect(page.getByRole('status').filter({ hasText: '快速答疑' })).toContainText('今日额度已用完')
  await composer.fill('请提示我如何分析牛顿第二定律中的受力。')
  await expect(send).toBeDisabled()
  await shot(page, 'desktop-exhausted')
  await trigger.click()
  await expect(option('快速答疑')).toBeDisabled()
  await expect(option('快速答疑')).toHaveAttribute('aria-current', 'true')
  await shot(page, 'desktop-exhausted-picker')
  await option('实验答疑').click()
  await closed()

  const failed = await submission()
  assert.equal(failed.form.get('llm_model'), 'retry')
  const retry = page.getByRole('button', { name: '重试本次答疑' })
  await expect(retry).toBeVisible()
  await expect(trigger).toContainText('实验答疑')
  await expect(trigger).toContainText('3 / 3 次')
  await expect(composer).toHaveValue('请提示我如何分析牛顿第二定律中的受力。')
  await page.reload()
  await expect(trigger).toContainText('实验答疑')
  await expect(retry).toBeVisible()
  await expect(composer).toHaveValue('请提示我如何分析牛顿第二定律中的受力。')
  const retried = await submission(retry)
  assert.equal(retried.form.get('retry_of'), failed.form.get('request_id'))
  assert.equal(retried.form.get('llm_model'), 'retry')
  assert.equal(retried.form.get('explicit_model'), 'true')
  await expect(trigger).toContainText('2 / 3 次')

  const replay = await context.request.post(retried.request.url(), {
    headers: retried.request.headers(), data: retried.request.postDataBuffer(),
  })
  assert.ok([200, 409].includes(replay.status()), await replay.text())
  const afterReplay = await (await context.request.get('/api/__fixture__/evidence')).json()
  assert.equal(afterReplay.calls.retry, 2)
  assert.deepEqual(afterReplay.ledger.filter(row => row.model === 'retry').map(row => row.request_id),
    [retried.form.get('request_id')])

  await choose('推理答疑')
  await expect(page.getByRole('checkbox', { name: /深度推理/ })).toBeEnabled()
  await composer.fill('平抛运动的水平位移和时间有什么关系？')
  assert.equal((await submission()).form.get('llm_model'), 'reasoning')
  await expect(trigger).toContainText('15,800 / 16,000 Token')

  await choose('默认模型')
  await expect(trigger).toContainText('基础答疑（默认）')
  await choose('基础答疑')
  await expect(trigger).toContainText('3 / 4 次')
  await context.request.post('/api/__fixture__/fill-primary')
  await composer.fill('动量定理应该从哪些量入手？')
  const count = posts.length
  assert.equal((await submission()).form.get('llm_model'), 'basic')
  await expect(trigger).toContainText('0 / 4 次')
  await expect(trigger).toContainText('基础答疑')
  await expect(trigger).not.toContainText('默认')
  await expect(composer).toHaveValue('动量定理应该从哪些量入手？')
  assert.equal(posts.length, count + 1)
  await choose('推理答疑')
  await expect(composer).toHaveValue('动量定理应该从哪些量入手？')
  await expect(send).toBeEnabled()
  await page.route('**/api/chat/models', route => route.fulfill({ status: 503, body: '{}' }), { times: 1 })
  await trigger.click()
  await expect(option('推理答疑')).toContainText('今日额度未知')
  await page.keyboard.press('Escape')
  await closed()
  await expect(trigger).toContainText('推理答疑')
  const finalEvidence = await (await context.request.get('/api/__fixture__/evidence')).json()
  assert.deepEqual(finalEvidence.calls, { basic: 1, backup: 1, quick: 1, retry: 2, 'deepseek-v4-flash': 1 })
  assert.equal(finalEvidence.ledger.length, 4)
  assert.deepEqual(errors, [])
  console.log('PASS desktop', JSON.stringify(finalEvidence))
  await context.close()

  for (const viewport of [{ width: 1024, height: 600 }, { width: 720, height: 405 }]) {
    const { page, context, errors, composer, trigger, dialog } = await openPage(viewport, true)
    await composer.fill('我想先检查研究对象是否选对。')
    const modelBox = await trigger.boundingBox()
    const reasoningBox = await page.getByRole('checkbox', { name: /深度推理/ }).boundingBox()
    assert.ok(modelBox.height >= 44)
    assert.ok(modelBox.x + modelBox.width <= reasoningBox.x || modelBox.y + modelBox.height <= reasoningBox.y)
    assert.ok(await trigger.locator('small').evaluate(el => el.scrollWidth <= el.clientWidth))
    await shot(page, `tablet-${viewport.width}-composer`)
    await trigger.tap()
    const reasoning = dialog.getByRole('button', { name: /^推理答疑/ })
    await expect(reasoning).toContainText('15,800 / 16,000 Token')
    await shot(page, `tablet-${viewport.width}-picker`)
    await reasoning.tap()
    await expect(trigger).toBeFocused()
    await expect(composer).toHaveValue('我想先检查研究对象是否选对。')
    await expect(trigger).toContainText('推理答疑')
    assert.deepEqual(errors, [])
    console.log('PASS touch landscape', viewport)
    await context.close()
  }
} finally {
  await browser.close()
}
