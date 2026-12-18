import assert from 'node:assert/strict'
import { join } from 'node:path'

const { chromium, expect } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright/test')
const base = new URL(process.env.MODEL_TEST_URL || 'http://127.0.0.1:15122')
assert.equal(base.hostname, '127.0.0.1')
const browser = await chromium.launch({ channel: 'chrome', args: ['--disable-background-networking'] })

async function open(viewport, role = 'student', hasTouch = false) {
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
  await page.goto(new URL(role === 'admin' ? '/admin/models' : '/student', base).href)
  return { page, context, errors }
}

async function shot(page, name) {
  if (process.env.MODEL_SCREENSHOTS) {
    await page.screenshot({ path: join(process.env.MODEL_SCREENSHOTS, name + '.png'), animations: 'disabled' })
  }
}

try {
  const { page, context, errors } = await open({ width: 1440, height: 900 })
  const trigger = page.getByRole('button', { name: /^答疑模型/ })
  const picker = page.getByRole('dialog', { name: '选择答疑模型' })
  const pick = label => picker.getByRole('button', { name: new RegExp('^' + label) })
  const reasoning = page.getByRole('checkbox', { name: /深度推理/ })
  const input = page.getByRole('textbox', { name: '输入你的问题或当前思路' })
  const send = page.getByRole('button', { name: '发送问题', exact: true })
  await expect(trigger).toContainText('千问 3.7 Plus（默认）')
  await expect(trigger).toContainText('100 / 100 次')
  await expect(reasoning).toBeEnabled()
  await expect(reasoning).not.toBeChecked()
  await trigger.click()
  await expect(pick('MiniMax')).toContainText('100 / 100 次')
  await expect(picker.locator('.chat-model-options button')).toHaveCount(2)
  await expect(pick('GLM')).toHaveCount(0)
  await expect(pick('vision')).toHaveCount(0)
  await shot(page, 'desktop-two-models')
  await page.keyboard.press('Escape')

  await input.fill('牛顿第二定律如何分析受力？')
  await send.click()
  await expect(trigger).toContainText('99 / 100 次')

  await trigger.click()
  await pick('MiniMax').click()
  await expect(page.getByText('未勾选用低档')).toBeVisible()
  await expect(reasoning).not.toBeChecked()
  await reasoning.check()
  const png = Buffer.from(await page.evaluate(() => {
    const canvas = document.createElement('canvas')
    canvas.width = 800
    canvas.height = 450
    const ctx = canvas.getContext('2d')
    ctx.fillStyle = '#fff'
    ctx.fillRect(0, 0, canvas.width, canvas.height)
    ctx.fillStyle = '#223142'
    ctx.font = '32px sans-serif'
    ctx.fillText('物块受到水平拉力与摩擦力', 60, 85)
    ctx.strokeStyle = ctx.fillStyle
    ctx.lineWidth = 5
    ctx.strokeRect(250, 180, 160, 115)
    ctx.beginPath()
    ctx.moveTo(115, 295)
    ctx.lineTo(690, 295)
    ctx.moveTo(410, 237)
    ctx.lineTo(620, 237)
    ctx.lineTo(595, 215)
    ctx.moveTo(620, 237)
    ctx.lineTo(595, 259)
    ctx.stroke()
    ctx.fillText('F', 630, 248)
    return canvas.toDataURL('image/png').split(',')[1]
  }), 'base64')
  await page.locator('input[type=file]').first().setInputFiles({
    name: 'synthetic.png', mimeType: 'image/png', buffer: png,
  })
  await input.fill('图中物块的合力方向怎么判断？')
  await shot(page, 'desktop-image-with-deep-reasoning')
  await send.click()
  await expect(trigger).toContainText('99 / 100 次')
  await expect(page.getByText('你能先说说研究对象受到了哪些力吗？', { exact: true }).last()).toBeVisible()
  assert.ok(!(await page.locator('body').innerText()).includes('private-chain-sentinel'))
  assert.ok(!(await page.locator('body').innerText()).includes('参考答案 C'))
  const calls = await (await context.request.get('/api/__fixture__/calls')).json()
  assert.deepEqual(calls, [
    { model: 'qwen/qwen3.7-plus/v2', stream: true, enable_thinking: false },
    { model: 'vision-a', stream: false },
    { model: 'MiniMax-M3.1-Flash', stream: true, reasoning_effort: 'high' },
  ])
  assert.deepEqual(errors, [])
  console.log('PASS desktop text and image, exact upstream payloads', JSON.stringify(calls))
  await context.close()

  for (const viewport of [{ width: 1024, height: 600 }, { width: 720, height: 405 }]) {
    const { page, context, errors } = await open(viewport, 'student', true)
    const trigger = page.getByRole('button', { name: /^答疑模型/ })
    await expect(trigger).toContainText('99 / 100 次')
    await trigger.tap()
    const picker = page.getByRole('dialog', { name: '选择答疑模型' })
    const mini = picker.getByRole('button', { name: /^MiniMax/ })
    await expect(mini).toContainText('99 / 100 次')
    await shot(page, `tablet-${viewport.width}-two-models`)
    await mini.tap()
    await expect(picker).toBeHidden()
    await expect(page.getByText('未勾选用低档')).toBeVisible()
    const reasoning = page.getByRole('checkbox', { name: /深度推理/ })
    await expect(reasoning).toBeEnabled()
    await expect(reasoning).not.toBeChecked()
    await shot(page, `tablet-${viewport.width}-minimax-low`)
    assert.deepEqual(errors, [])
    console.log(`PASS desktop-like touchscreen ${viewport.width}x${viewport.height}`)
    await context.close()
  }

  const admin = await open({ width: 1440, height: 900 }, 'admin')
  const heading = admin.page.getByRole('heading', { name: '模型用途' })
  await expect(heading).toBeVisible()
  await expect(admin.page.getByText('MiniMax M3.1-Flash → GLM-5.3-Flash', { exact: false }).first()).toBeVisible()
  await heading.scrollIntoViewIfNeeded()
  await shot(admin.page, 'desktop-admin-model-assignments')
  const saved = admin.page.waitForResponse(resp => resp.url().endsWith('/models/routing') && resp.request().method() === 'PUT')
  await admin.page.getByRole('button', { name: '保存模型用途' }).click()
  assert.equal((await saved).status(), 200)
  await expect(admin.page.getByText('模型用途已更新')).toBeVisible()
  assert.deepEqual(admin.errors, [])
  console.log('PASS administrator assignment form and verified save')
  await admin.context.close()
} finally {
  await browser.close()
}
