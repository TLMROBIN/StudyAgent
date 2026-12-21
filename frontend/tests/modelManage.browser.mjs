import assert from 'node:assert/strict'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'

const { chromium, expect } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright/test')
const base = new URL(process.env.MODEL_TEST_URL || 'http://127.0.0.1:15122')
assert.equal(base.hostname, '127.0.0.1', 'Use the loopback student_model_assignments.py fixture')
const screenshotDir = process.env.MODEL_SCREENSHOTS
if (screenshotDir) mkdirSync(screenshotDir, { recursive: true })

const browser = await chromium.launch({ channel: 'chrome', args: ['--disable-background-networking'] })

async function open(viewport, role, hasTouch = false) {
  const context = await browser.newContext({ baseURL: base.href, viewport, hasTouch, serviceWorkers: 'block' })
  await context.addInitScript(role => {
    localStorage.setItem('studyagent-access-token', role === 'admin' ? 'synthetic-admin' : 'synthetic-only')
    localStorage.setItem('studyagent-campus-sso-session', '1')
  }, role)
  await context.route('**/*', route =>
    new URL(route.request().url()).origin === base.origin ? route.continue() : route.abort())
  const page = await context.newPage()
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  await page.goto(new URL(role === 'admin' ? 'admin/models' : 'student', base).href)
  return { context, page, errors }
}

async function shot(page, name) {
  if (screenshotDir) await page.screenshot({ path: join(screenshotDir, name + '.png'), animations: 'disabled' })
}

function chain(page, name) {
  return page.getByRole('group', { name, exact: true })
}

async function save(page) {
  const response = page.waitForResponse(resp => resp.url().endsWith('/models/routing') && resp.request().method() === 'PUT')
  await page.getByRole('button', { name: '保存模型用途' }).click()
  const result = await response
  assert.equal(result.status(), 200, await result.text())
  return result.json()
}

async function removeModel(page, key, expectedConfirmation) {
  const row = page.locator(`[data-model-key="${key}"]`)
  await row.getByRole('button', { name: /^删除 / }).click()
  const dialog = page.locator('.el-message-box')
  await expect(dialog).toContainText(expectedConfirmation)
  const response = page.waitForResponse(resp => resp.url().includes('/llm-providers/models/') && resp.request().method() === 'DELETE')
  await dialog.getByRole('button', { name: '确认删除' }).click()
  assert.equal((await response).status(), 204)
  await expect(row).toHaveCount(0)
}

try {
  const desktop = await open({ width: 1440, height: 900 }, 'admin')
  const { page } = desktop
  await expect(page.getByRole('heading', { name: '模型用途' })).toBeVisible()
  const answers = chain(page, '备用答疑')
  const images = chain(page, '图片识别主备链')
  const topics = chain(page, '备用学科判断')
  await expect(page.locator('[data-model-key="esm-qwen3-7-plus"]').getByRole('button', { name: /删除/ })).toBeDisabled()
  await expect(page.locator('[data-model-key="minimax-m3-1-flash"]').getByRole('button', { name: /删除/ })).toBeDisabled()

  await answers.getByRole('combobox').selectOption('other')
  await answers.getByRole('button', { name: '上移 其他测试模型' }).click()
  await images.getByRole('button', { name: '下移 vision-a' }).click()
  await images.getByRole('button', { name: '移除 vision-c' }).click()
  await topics.getByRole('combobox').selectOption('other')
  await topics.getByRole('button', { name: '上移 其他测试模型' }).click()
  let saved = await save(page)
  assert.deepEqual(saved.assignments.answer_fallback_keys, ['other', 'glm-5.3-flash-chat'])
  assert.deepEqual(saved.assignments.image_keys, ['vision-b', 'vision-a'])
  assert.deepEqual(saved.assignments.topic_fallback_keys, ['other', 'glm-5.3-flash-chat'])
  await page.reload()
  await expect(answers.locator('li').first()).toContainText('其他测试模型')
  await expect(images.locator('li').first()).toContainText('vision-b')
  await shot(page, 'desktop-1440x900-model-chains')

  const tablet = await open({ width: 1024, height: 768 }, 'admin', true)
  const tabletImages = chain(tablet.page, '图片识别主备链')
  await expect(tabletImages.locator('li').first()).toContainText('vision-b')
  const layout = await tablet.page.evaluate(() => ({
    width: document.documentElement.scrollWidth,
    viewport: document.documentElement.clientWidth,
    controlHeight: document.querySelector('.route-actions button').getBoundingClientRect().height,
  }))
  assert.ok(layout.width <= layout.viewport + 1, JSON.stringify(layout))
  assert.ok(layout.controlHeight >= 44, JSON.stringify(layout))
  await shot(tablet.page, 'tablet-1024x768-model-chains')
  assert.deepEqual(tablet.errors, [])
  await tablet.context.close()

  await removeModel(page, 'vision-b', '将移出模型列表')
  await expect(images.locator('li')).toHaveCount(1)
  await expect(images.locator('li').first()).toContainText('vision-a')
  await removeModel(page, 'glm-5.3-flash-chat', '将归档模型并保留历史答疑和用量统计')
  await expect(answers.locator('li')).toHaveCount(1)
  await expect(topics.locator('li')).toHaveCount(1)
  const usage = await desktop.context.request.get('/api/llm-usage/summary', {
    headers: { authorization: 'Bearer synthetic-admin' },
  })
  assert.ok((await usage.json()).some(item => item.model_key === 'glm-5.3-flash-chat' && item.request_count === 1))

  await images.getByRole('button', { name: '移除 vision-a' }).click()
  await answers.getByRole('button', { name: '移除 其他测试模型' }).click()
  await topics.getByRole('button', { name: '移除 其他测试模型' }).click()
  saved = await save(page)
  assert.deepEqual(saved.assignments.image_keys, [])
  assert.deepEqual(saved.assignments.answer_fallback_keys, [])
  assert.deepEqual(saved.assignments.topic_fallback_keys, [])
  await page.getByRole('button', { name: '添加模型', exact: true }).click()
  const editor = page.getByRole('dialog', { name: '添加模型' })
  await editor.locator('.el-select__wrapper').first().click()
  await page.getByRole('option', { name: /302ai/ }).click()
  await editor.locator('#upstream-model').fill('synthetic-reactivated')
  await editor.locator('#model-key').fill('glm-5.3-flash-chat')
  await editor.locator('#model-name').fill('GLM 已恢复')
  await editor.locator('#model-enabled').check()
  const reactivated = page.waitForResponse(resp => resp.url().endsWith('/llm-providers/models') && resp.request().method() === 'POST')
  await editor.getByRole('button', { name: '创建模型' }).click()
  assert.equal((await reactivated).status(), 201)
  await expect(page.locator('[data-model-key="glm-5.3-flash-chat"]')).toContainText('GLM 已恢复')
  assert.deepEqual(desktop.errors, [])
  await desktop.context.close()

  const student = await open({ width: 1024, height: 768 }, 'student', true)
  const draft = '图中物块受到哪些力？'
  const input = student.page.getByRole('textbox', { name: '输入你的问题或当前思路' })
  await input.fill(draft)
  const png = Buffer.from(await student.page.evaluate(() => {
    const canvas = document.createElement('canvas')
    canvas.width = 320
    canvas.height = 200
    const ctx = canvas.getContext('2d')
    ctx.fillStyle = '#fff'
    ctx.fillRect(0, 0, canvas.width, canvas.height)
    ctx.fillStyle = '#243746'
    ctx.strokeStyle = ctx.fillStyle
    ctx.font = '17px sans-serif'
    ctx.fillText('物块受到水平拉力与摩擦力', 35, 38)
    ctx.strokeRect(90, 75, 90, 60)
    ctx.beginPath()
    ctx.moveTo(25, 135)
    ctx.lineTo(280, 135)
    ctx.moveTo(180, 104)
    ctx.lineTo(262, 104)
    ctx.lineTo(252, 98)
    ctx.stroke()
    ctx.fillText('F', 260, 96)
    return canvas.toDataURL('image/png').split(',')[1]
  }), 'base64')
  await student.page.locator('input[type=file]').first().setInputFiles({ name: 'synthetic.png', mimeType: 'image/png', buffer: png })
  const send = student.page.getByRole('button', { name: '发送问题', exact: true })
  const modelPicker = student.page.getByRole('button', { name: /^答疑模型/ })
  const failed = student.page.waitForResponse(resp => resp.url().endsWith('/chat/stream') && resp.request().method() === 'POST')
  await send.click()
  assert.equal((await failed).status(), 502)
  await expect(student.page.getByText('图片识别失败，请联系管理员老师或稍后再试。', { exact: false }).first()).toBeVisible()
  await expect(input).toHaveValue(draft)
  await expect(student.page.getByRole('button', { name: /移除待发送题图/ })).toBeVisible()
  await expect(modelPicker).toContainText('100 / 100 次')
  await expect(send).toBeEnabled()
  await shot(student.page, 'tablet-1024x768-image-failure-draft')

  const enableImage = await student.context.request.put('/api/llm-providers/models/routing', {
    headers: { authorization: 'Bearer synthetic-admin' },
    data: { image_keys: ['vision-a'] },
  })
  assert.equal(enableImage.status(), 200)
  await send.click()
  await expect(modelPicker).toContainText('99 / 100 次')

  await input.fill('斜面上的合力方向如何判断？')
  await send.click()
  await expect(student.page.getByText('答疑服务暂时繁忙', { exact: false }).first()).toBeVisible()
  await expect(modelPicker).toContainText('99 / 100 次')
  await expect(send).toBeEnabled()
  await modelPicker.click()
  await student.page.getByRole('dialog', { name: '选择答疑模型' }).getByRole('button', { name: /^MiniMax/ }).click()
  await expect(input).toHaveValue('斜面上的合力方向如何判断？')
  await send.click()
  await expect(modelPicker).toContainText('99 / 100 次')
  assert.deepEqual(student.errors, [])
  await student.context.close()

  console.log('PASS desktop/tablet: ordered routing, save/reload, deletion, archive usage, zero-image-route draft')
} finally {
  await browser.close()
}
