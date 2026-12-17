// Run against a local Vite server. PLAYWRIGHT_MODULE can point to an existing Playwright installation.
import assert from 'node:assert/strict'
import { join } from 'node:path'

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')
const base = new URL(process.env.FORMULA_TEST_URL || 'http://127.0.0.1:5173')
assert.ok(['127.0.0.1', 'localhost'].includes(base.hostname))
const browser = await chromium.launch({ channel: 'chrome', args: ['--disable-background-networking'] })

async function select(input, start, end = start, direction = 'none') {
  await input.focus()
  await input.evaluate((element, range) => element.setSelectionRange(...range), [start, end, direction])
}

async function expectSelection(input, start, end = start, direction = 'none') {
  assert.deepEqual(await input.evaluate((element) => [
    element.selectionStart, element.selectionEnd, element.selectionDirection,
  ]), [start, end, direction])
}

async function run(hasTouch) {
  const context = await browser.newContext({
    viewport: hasTouch ? { width: 720, height: 405 } : { width: 1440, height: 900 },
    hasTouch, serviceWorkers: 'block',
  })
  await context.addInitScript(() => {
    localStorage.setItem('studyagent-access-token', 'synthetic-only')
    localStorage.setItem('studyagent-campus-sso-session', '1')
  })
  await context.route('**/*', (route) => {
    const url = new URL(route.request().url())
    if (url.origin !== base.origin) return route.abort()
    if (!url.pathname.includes('/api/')) return route.continue()
    if (route.request().method() !== 'GET') return route.abort()
    const responses = {
      '/auth/me': { id: 999, username: 'test', full_name: '合成用户', role: 'student', must_change_password: false },
      '/chat/subjects': [{ name: '数学', id: 1 }],
      '/incentive/me/summary': null,
    }
    const path = url.pathname.slice(url.pathname.indexOf('/api/') + 4)
    return route.fulfill({ json: path in responses ? responses[path] : [] })
  })
  const page = await context.newPage()
  page.setDefaultTimeout(8000)
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  const button = (name) => page.getByRole('button', { name, exact: true })
  const activate = (locator) => hasTouch ? locator.tap() : locator.click()
  const composer = page.locator('.chat-message-input textarea')
  const source = page.locator('#formula-source')
  const dialog = page.getByRole('dialog', { name: 'Markdown 公式编辑' })
  const form = page.locator('.formula-structure-form')
  const preview = page.locator('#formula-preview-panel .katex')
  const focus = (locator) => page.waitForFunction((selector) => document.activeElement?.matches(selector), locator, { timeout: 5000 })
  const open = async () => {
    await activate(button('公式编辑'))
    await focus('#formula-source')
  }
  const waitForClose = async () => {
    await dialog.waitFor({ state: 'hidden' })
    await focus('.chat-message-input textarea')
  }
  const close = async () => {
    await activate(button('完成编辑'))
    await waitForClose()
  }
  const screenshot = async (label) => {
    if (process.env.FORMULA_SCREENSHOTS) await page.screenshot({
      path: join(process.env.FORMULA_SCREENSHOTS, `${hasTouch ? 'landscape' : 'desktop'}-${label}.png`), animations: 'disabled',
    })
  }
  await page.goto(new URL('/student', base).href)
  await composer.fill('甲😀占位乙')
  await select(composer, 3)
  await open()
  await expectSelection(source, 3)
  await close()
  await expectSelection(composer, 3)
  console.log('PASS', hasTouch, '中间光标往返')

  await select(composer, 3, 5, 'backward')
  await activate(page.locator('.formula-editor-actions').getByRole('button', { name: '语法说明' }))
  const inlineExample = page.locator('.formula-help-example').filter({ has: page.getByText('行内公式', { exact: true }) })
  await activate(inlineExample.getByRole('button', { name: '插入示例' }))
  await focus('#formula-source')
  assert.equal(await source.inputValue(), '甲😀$占位$乙')
  await expectSelection(source, 4, 6)
  await select(source, 6)
  if (hasTouch) await activate(dialog.locator('.el-dialog__headerbtn'))
  else await page.keyboard.press('Escape')
  await waitForClose()
  await expectSelection(composer, 6)
  assert.equal(await composer.inputValue(), '甲😀$占位$乙')
  console.log('PASS', hasTouch, '语法说明插入示例及直接关闭保留修改')

  await composer.fill('甲😀占位乙')
  await select(composer, 3, 5, 'backward')
  await open()
  await expectSelection(source, 3, 5, 'backward')
  await activate(button('填写下标'))
  assert.equal(await form.locator('code').textContent(), '$x_{12}$')
  await screenshot('subscript-hint')
  await activate(form.getByLabel('主体', { exact: true }))
  await page.keyboard.insertText('x')
  await activate(form.getByLabel('下标', { exact: true }))
  await page.keyboard.insertText('12')
  assert.equal(await form.locator('.katex').count(), 1)
  await activate(button('取消'))
  await focus('#formula-source')
  await expectSelection(source, 3, 5, 'backward')
  assert.equal(await source.inputValue(), '甲😀占位乙')
  await close()
  await expectSelection(composer, 3, 5, 'backward')
  assert.equal(await composer.inputValue(), '甲😀占位乙')
  console.log('PASS', hasTouch, '触屏/鼠标字段焦点、取消、反向选区和 emoji')

  await open()
  await activate(button('填写上下标'))
  await form.getByLabel('主体', { exact: true }).fill('n')
  await form.getByLabel('下标', { exact: true }).fill('12')
  await form.getByLabel('上标', { exact: true }).fill('2')
  await activate(button('插入公式'))
  await focus('#formula-source')
  const formula = '${n}_{12}^{2}$'
  const cursor = 3 + formula.length
  const expected = '甲😀' + formula + '乙'
  assert.equal(await source.inputValue(), expected)
  await expectSelection(source, cursor)
  if (hasTouch) await activate(page.getByRole('tab', { name: '预览', exact: true }))
  await preview.waitFor()
  const scripts = await preview.locator('.msupsub').textContent()
  assert.match(scripts, /12/)
  assert.equal(scripts.replace(/\u200b/g, '').length, 3)
  await screenshot('formula-preview')
  await close()
  await expectSelection(composer, cursor)
  assert.equal(await composer.inputValue(), expected)
  console.log('PASS', hasTouch, '选区替换、多字符上下标、预览及返回光标')

  const cdp = await context.newCDPSession(page)
  await select(composer, cursor)
  await cdp.send('Input.imeSetComposition', { text: 'zhong', selectionStart: 5, selectionEnd: 5 })
  assert.equal(await button('公式编辑').isDisabled(), true)
  await cdp.send('Input.insertText', { text: '中文' })
  assert.equal(await composer.inputValue(), '甲😀' + formula + '中文乙')
  await open()
  await expectSelection(source, cursor + 2)
  await cdp.send('Input.imeSetComposition', { text: 'zi', selectionStart: 2, selectionEnd: 2 })
  assert.equal(await button('填写下标').isDisabled(), true)
  await cdp.send('Input.insertText', { text: '字' })
  await activate(button('填写下标'))
  await form.getByLabel('主体', { exact: true }).fill('x')
  const subscript = form.getByLabel('下标', { exact: true })
  await subscript.focus()
  await cdp.send('Input.imeSetComposition', { text: 'jia', selectionStart: 3, selectionEnd: 3 })
  assert.equal(await button('插入公式').isDisabled(), true)
  await cdp.send('Input.insertText', { text: '甲' })
  assert.equal(await subscript.inputValue(), '甲')
  await subscript.fill('34')
  await activate(button('插入公式'))
  await close()
  const composedDraft = '甲😀' + formula + '中文字${x}_{34}$乙'
  assert.equal(await composer.inputValue(), composedDraft)
  await expectSelection(composer, cursor + 3 + '${x}_{34}$'.length)
  await page.reload()
  await page.waitForFunction((value) => document.querySelector('.chat-message-input textarea')?.value === value, composedDraft)
  assert.deepEqual(errors, [])
  console.log('PASS', hasTouch, '聊天、源码及结构字段中文组字和草稿回读')
  await context.close()
}

try {
  console.log('Chrome', browser.version())
  await run(false)
  await run(true)
} finally {
  await browser.close()
}
