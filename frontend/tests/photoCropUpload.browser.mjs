// Run against a local Vite dev or preview server.
// Usage: PLAYWRIGHT_MODULE=... CROP_TEST_URL=http://127.0.0.1:4173 CROP_SCREENSHOTS=/tmp/studyagent-crop-qa node frontend/tests/photoCropUpload.browser.mjs
import assert from 'node:assert/strict'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')
const base = new URL(process.env.CROP_TEST_URL || 'http://127.0.0.1:4173')
assert.ok(['127.0.0.1', 'localhost'].includes(base.hostname))

const screenshotDir = process.env.CROP_SCREENSHOTS || ''
if (screenshotDir) {
  mkdirSync(screenshotDir, { recursive: true })
}

const browser = await chromium.launch({
  channel: 'chrome',
  args: ['--disable-background-networking'],
})

async function buildWorksheetImage(page, width, height, mimeType = 'image/jpeg') {
  const base64 = await page.evaluate(({ w, h, type }) => {
    const canvas = document.createElement('canvas')
    canvas.width = w
    canvas.height = h
    const ctx = canvas.getContext('2d')
    // Desk/margin background around paper
    ctx.fillStyle = '#d6c7b2'
    ctx.fillRect(0, 0, w, h)
    // White worksheet sheet inside margins
    const marginX = Math.round(w * 0.06)
    const marginY = Math.round(h * 0.06)
    ctx.fillStyle = '#ffffff'
    ctx.fillRect(marginX, marginY, w - marginX * 2, h - marginY * 2)
    ctx.strokeStyle = '#cbd5e1'
    ctx.lineWidth = Math.max(2, Math.round(w / 400))
    ctx.strokeRect(marginX, marginY, w - marginX * 2, h - marginY * 2)

    // Top-left target question block (Question 1)
    const q1x = Math.round(w * 0.1)
    const q1y = Math.round(h * 0.12)
    const q1w = Math.round(w * 0.56)
    const q1h = Math.round(h * 0.36)
    ctx.fillStyle = '#f8fafc'
    ctx.fillRect(q1x, q1y, q1w, q1h)
    ctx.strokeStyle = '#0f766e'
    ctx.lineWidth = Math.max(3, Math.round(w / 350))
    ctx.strokeRect(q1x, q1y, q1w, q1h)

    ctx.fillStyle = '#0f172a'
    ctx.font = `bold ${Math.round(h * 0.042)}px sans-serif`
    ctx.fillText('1. 力学综合题（目标裁剪区域）', q1x + 28, q1y + Math.round(h * 0.07))
    ctx.font = `${Math.round(h * 0.032)}px sans-serif`
    ctx.fillText('质量为 m = 2 kg 的物块静止在倾角 θ = 30° 的光滑斜面上，', q1x + 28, q1y + Math.round(h * 0.14))
    ctx.fillText('求物块沿斜面下滑的加速度 a 与斜面对物块的支持力 N。', q1x + 28, q1y + Math.round(h * 0.21))
    // Small force diagram inside Q1
    ctx.strokeStyle = '#1e293b'
    ctx.beginPath()
    ctx.moveTo(q1x + 40, q1y + q1h - 30)
    ctx.lineTo(q1x + 240, q1y + q1h - 30)
    ctx.lineTo(q1x + 240, q1y + q1h - 110)
    ctx.closePath()
    ctx.stroke()

    // Bottom distractors (Question 2 & unrelated notes)
    const q2x = Math.round(w * 0.1)
    const q2y = Math.round(h * 0.56)
    const q2w = Math.round(w * 0.8)
    const q2h = Math.round(h * 0.3)
    ctx.fillStyle = '#fff7ed'
    ctx.fillRect(q2x, q2y, q2w, q2h)
    ctx.strokeStyle = '#ea580c'
    ctx.strokeRect(q2x, q2y, q2w, q2h)
    ctx.fillStyle = '#7c2d12'
    ctx.font = `bold ${Math.round(h * 0.038)}px sans-serif`
    ctx.fillText('2. 无关题目（应被裁剪排除）', q2x + 28, q2y + Math.round(h * 0.08))
    ctx.font = `${Math.round(h * 0.03)}px sans-serif`
    ctx.fillText('某电路中电阻 R1 = 10 Ω，电源电动势 E = 12 V，内阻 r = 2 Ω。', q2x + 28, q2y + Math.round(h * 0.16))

    return canvas.toDataURL(type, 0.92).split(',')[1]
  }, { w: width, h: height, type: mimeType })
  return Buffer.from(base64, 'base64')
}

async function dragFromTo(page, startX, startY, endX, endY, { hasTouch = false, steps = 10 } = {}) {
  if (!hasTouch) {
    await page.mouse.move(startX, startY)
    await page.mouse.down()
    for (let i = 1; i <= steps; i += 1) {
      const ratio = i / steps
      await page.mouse.move(
        startX + (endX - startX) * ratio,
        startY + (endY - startY) * ratio,
      )
    }
    await page.mouse.up()
    return
  }
  // Dispatch real touch-type PointerEvents on tablet context to verify touch pointer capture & drag
  await page.evaluate(
    async ({ sx, sy, ex, ey, stepCount }) => {
      const target = document.elementFromPoint(sx, sy)
      if (!target) throw new Error(`No element at touch point (${sx}, ${sy})`)
      const pointerId = 7
      target.dispatchEvent(new PointerEvent('pointerdown', {
        bubbles: true,
        cancelable: true,
        pointerId,
        pointerType: 'touch',
        isPrimary: true,
        buttons: 1,
        clientX: sx,
        clientY: sy,
      }))
      const stage = document.querySelector('.image-cropper__stage') || target
      for (let i = 1; i <= stepCount; i += 1) {
        const ratio = i / stepCount
        stage.dispatchEvent(new PointerEvent('pointermove', {
          bubbles: true,
          cancelable: true,
          pointerId,
          pointerType: 'touch',
          isPrimary: true,
          buttons: 1,
          clientX: sx + (ex - sx) * ratio,
          clientY: sy + (ey - sy) * ratio,
        }))
      }
      stage.dispatchEvent(new PointerEvent('pointerup', {
        bubbles: true,
        cancelable: true,
        pointerId,
        pointerType: 'touch',
        isPrimary: true,
        buttons: 0,
        clientX: ex,
        clientY: ey,
      }))
    },
    { sx: startX, sy: startY, ex: endX, ey: endY, stepCount: steps },
  )
}

async function waitForCropDialogSettled(page) {
  const dialog = page.locator('.image-crop-dialog')
  await dialog.waitFor({ state: 'visible' })
  await dialog.locator('.image-cropper__selection').waitFor({ state: 'visible' })
  // Wait for Element Plus dialog-fade enter transition to complete
  await page.waitForFunction(() => {
    const overlay = document.querySelector('.el-overlay-dialog')
    const card = document.querySelector('.image-crop-dialog')
    if (!overlay || !card) return false
    const overlayStyle = getComputedStyle(overlay)
    const cardRect = card.getBoundingClientRect()
    return overlayStyle.transform === 'none' && cardRect.width > 200 && cardRect.height > 200
  })
  return dialog
}

async function assertDialogWithinViewport(page, dialog, viewport, label) {
  const dialogBox = await dialog.boundingBox()
  assert.ok(dialogBox, `${label}: dialog should have a bounding box`)
  assert.ok(dialogBox.x >= 0, `${label}: dialog left clipped (${dialogBox.x})`)
  assert.ok(dialogBox.y >= 0, `${label}: dialog top clipped (${dialogBox.y})`)
  assert.ok(dialogBox.x + dialogBox.width <= viewport.width + 1, `${label}: dialog right overflow (${dialogBox.x + dialogBox.width} > ${viewport.width})`)
  assert.ok(dialogBox.y + dialogBox.height <= viewport.height + 1, `${label}: dialog bottom overflow (${dialogBox.y + dialogBox.height} > ${viewport.height})`)

  for (const buttonName of ['旋转 90°', '重置选区', '取消', '使用原图', '确认裁剪']) {
    const btn = dialog.getByRole('button', { name: buttonName, exact: true })
    const box = await btn.boundingBox()
    assert.ok(box, `${label}: button ${buttonName} missing`)
    assert.ok(box.y >= 0 && box.y + box.height <= viewport.height + 1, `${label}: button ${buttonName} out of viewport vertically`)
    assert.ok(box.x >= 0 && box.x + box.width <= viewport.width + 1, `${label}: button ${buttonName} out of viewport horizontally`)
  }

  const stageImg = dialog.locator('.image-cropper__stage img')
  const imgBox = await stageImg.boundingBox()
  assert.ok(imgBox && imgBox.width > 120 && imgBox.height > 90, `${label}: crop image too small`)

  const handles = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w']
  for (const id of handles) {
    const handle = dialog.locator(`[data-crop-handle="${id}"]`)
    const box = await handle.boundingBox()
    assert.ok(box, `${label}: handle ${id} missing`)
    assert.ok(box.width >= 43 && box.height >= 43, `${label}: handle ${id} touch target too small (${box.width}x${box.height})`)
    assert.ok(box.x >= dialogBox.x - 2 && box.x + box.width <= dialogBox.x + dialogBox.width + 2, `${label}: handle ${id} horizontally clipped`)
    assert.ok(box.y >= dialogBox.y - 2 && box.y + box.height <= dialogBox.y + dialogBox.height + 2, `${label}: handle ${id} vertically clipped`)
  }
}

async function readPreviewNaturalSize(page) {
  const img = page.locator('.composer-image-thumbnail img')
  await img.waitFor({ state: 'visible' })
  return page.waitForFunction(() => {
    const el = document.querySelector('.composer-image-thumbnail img')
    if (!el || !el.complete || el.naturalWidth <= 0) return null
    return { width: el.naturalWidth, height: el.naturalHeight }
  }).then((handle) => handle.jsonValue())
}

async function runScenario({ label, viewport, hasTouch }) {
  const context = await browser.newContext({
    viewport,
    hasTouch,
    serviceWorkers: 'block',
  })
  await context.addInitScript(() => {
    localStorage.setItem('studyagent-access-token', 'synthetic-only')
    localStorage.setItem('studyagent-campus-sso-session', '1')
  })
  const uploadedPayloads = []
  await context.route('**/*', async (route) => {
    const req = route.request()
    const url = new URL(req.url())
    if (url.origin !== base.origin) return route.abort()
    if (!url.pathname.includes('/api/')) return route.continue()

    const path = url.pathname.slice(url.pathname.indexOf('/api/') + 4)
    if (req.method() === 'POST' && path === '/chat/stream') {
      const form = await new Request(req.url(), {
        method: 'POST',
        headers: req.headers(),
        body: req.postDataBuffer(),
      }).formData()
      const file = form.get('image')
      if (file && typeof file !== 'string') {
        uploadedPayloads.push({
          name: file.name,
          type: file.type,
          size: file.size,
        })
      }
      return route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: 'event: chunk\ndata: {"content":"请先说出已知条件。"}\n\nevent: done\ndata: {"conversation_id":1,"message_id":2}\n\n',
      })
    }

    if (req.method() !== 'GET') return route.fulfill({ json: {} })
    const responses = {
      '/auth/me': { id: 999, username: 'student1', full_name: '测试同学', role: 'student', must_change_password: false },
      '/chat/subjects': [{ name: '物理', knowledge_base_available: true, question_bank_available: true }],
      '/chat/models': [
        {
          key: 'default',
          name: '基础答疑',
          description: '默认答疑',
          supports_deep_reasoning: false,
          billing_mode: 'request_count',
          quota: { daily_request_limit: 10, remaining_requests: 10, quota_exhausted: false, message: '今日剩余 10 / 10 次' },
        },
      ],
      '/chat/models/status': [{ key: 'default', status: 'available', explicit_status: 'available', message: '服务正常' }],
      '/incentive/me/summary': { total_points: 10, level: 1, next_level_points: 100, current_streak_days: 1, longest_streak_days: 1, badges: [], counters: {}, has_unread_praise: false },
      '/notifications/active': [],
      '/chat/conversations': [],
      '/agent-roles/public': [],
    }
    return route.fulfill({ json: path in responses ? responses[path] : [] })
  })

  const page = await context.newPage()
  page.setDefaultTimeout(10000)
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))

  const shot = async (name) => {
    if (screenshotDir) {
      await page.screenshot({ path: join(screenshotDir, `${label}-${name}.png`), animations: 'disabled' })
    }
  }

  await page.goto(new URL('/student', base).href)
  await page.locator('.attachment-trigger').waitFor({ state: 'visible' })

  const galleryInput = page.locator('input[type="file"][accept="image/*"]:not([capture])')
  const cameraInput = page.locator('input[type="file"][accept="image/*"][capture="environment"]')
  const cropDialog = page.locator('.image-crop-dialog')

  const worksheet1600 = await buildWorksheetImage(page, 1600, 1200, 'image/jpeg')

  // 1. Gallery upload automatically opens crop dialog
  await galleryInput.setInputFiles({
    name: 'physics-worksheet.jpg',
    mimeType: 'image/jpeg',
    buffer: worksheet1600,
  })
  await waitForCropDialogSettled(page)
  await assertDialogWithinViewport(page, cropDialog, viewport, `${label}-initial`)
  await shot('crop-dialog-initial')

  // Check default selection readout is smaller than 1600x1200 (default 92% inset)
  const initialMeta = await cropDialog.locator('.image-cropper__meta').textContent()
  assert.match(initialMeta || '', /14\d\d × 11\d\d px/, `${label}: unexpected initial crop dimensions: ${initialMeta}`)

  // 2. Drag corners and edges to shrink selection to Question 1, plus pan check
  const seBox = await cropDialog.locator('[data-crop-handle="se"]').boundingBox()
  const nwBox = await cropDialog.locator('[data-crop-handle="nw"]').boundingBox()
  assert.ok(seBox && nwBox)
  // Shrink SE handle inward significantly (up and left)
  await dragFromTo(
    page,
    seBox.x + seBox.width / 2,
    seBox.y + seBox.height / 2,
    seBox.x + seBox.width / 2 - 180,
    seBox.y + seBox.height / 2 - 140,
    { hasTouch },
  )
  // Also adjust NW handle slightly inward
  await dragFromTo(
    page,
    nwBox.x + nwBox.width / 2,
    nwBox.y + nwBox.height / 2,
    nwBox.x + nwBox.width / 2 + 24,
    nwBox.y + nwBox.height / 2 + 20,
    { hasTouch },
  )
  // Pan selection slightly right
  const selBox = await cropDialog.locator('.image-cropper__selection').boundingBox()
  assert.ok(selBox)
  await dragFromTo(
    page,
    selBox.x + selBox.width / 2,
    selBox.y + selBox.height / 2,
    selBox.x + selBox.width / 2 + 12,
    selBox.y + selBox.height / 2 + 8,
    { hasTouch },
  )
  const resizedMeta = await cropDialog.locator('.image-cropper__meta').textContent()
  assert.notEqual(resizedMeta, initialMeta, `${label}: crop dimensions should update after drag`)
  await shot('crop-dialog-resized')

  // 3. Reset selection button restores default selection
  await cropDialog.getByRole('button', { name: '重置选区', exact: true }).click()
  const resetMeta = await cropDialog.locator('.image-cropper__meta').textContent()
  assert.equal(resetMeta, initialMeta, `${label}: reset should restore default selection`)

  // 4. Rotate 90° x4 cycle verifies rotation & return to 0° without sticking
  await cropDialog.getByRole('button', { name: '旋转 90°', exact: true }).click()
  await cropDialog.locator('.image-cropper__badge', { hasText: '已旋转 90°' }).waitFor({ state: 'visible' })
  await cropDialog.locator('.image-cropper__selection').waitFor({ state: 'visible' })
  const rotatedMeta = await cropDialog.locator('.image-cropper__meta').textContent()
  assert.match(rotatedMeta || '', /11\d\d × 14\d\d px/, `${label}: rotated dimensions should swap: ${rotatedMeta}`)
  for (let i = 0; i < 3; i += 1) {
    await cropDialog.getByRole('button', { name: '旋转 90°', exact: true }).click()
    await cropDialog.locator('.image-cropper__selection').waitFor({ state: 'visible' })
  }
  assert.equal(await cropDialog.locator('.image-cropper__badge').count(), 0, `${label}: 360° rotation should clear badge`)

  // 5. Re-drag SE handle to isolate Question 1 and confirm crop
  const seBox2 = await cropDialog.locator('[data-crop-handle="se"]').boundingBox()
  const imgBox = await cropDialog.locator('.image-cropper__stage img').boundingBox()
  assert.ok(seBox2 && imgBox)
  await dragFromTo(
    page,
    seBox2.x + seBox2.width / 2,
    seBox2.y + seBox2.height / 2,
    imgBox.x + imgBox.width * 0.68,
    imgBox.y + imgBox.height * 0.50,
    { hasTouch },
  )
  await cropDialog.getByRole('button', { name: '确认裁剪', exact: true }).click()
  await cropDialog.waitFor({ state: 'hidden' })

  const croppedSize = await readPreviewNaturalSize(page)
  assert.ok(
    croppedSize.width < 1300 && croppedSize.height < 800,
    `${label}: cropped image dimensions should shrink significantly, got ${JSON.stringify(croppedSize)}`,
  )
  await page.getByRole('button', { name: '裁剪待发送题图', exact: true }).waitFor({ state: 'visible' })
  await shot('cropped-preview')

  // 6. Camera upload entry also opens crop dialog; "使用原图" keeps full 1600x1200
  await cameraInput.setInputFiles({
    name: 'camera-capture.jpg',
    mimeType: 'image/jpeg',
    buffer: worksheet1600,
  })
  await waitForCropDialogSettled(page)
  await cropDialog.getByRole('button', { name: '使用原图', exact: true }).click()
  await cropDialog.waitFor({ state: 'hidden' })

  const originalSize = await readPreviewNaturalSize(page)
  assert.deepEqual(originalSize, { width: 1600, height: 1200 }, `${label}: use-original should preserve 1600x1200`)

  // 7. Cancel keeps previous image, and after removing, cancel + re-selecting the exact same file re-opens crop dialog
  await galleryInput.setInputFiles({
    name: 'second-photo.jpg',
    mimeType: 'image/jpeg',
    buffer: worksheet1600,
  })
  await waitForCropDialogSettled(page)
  await cropDialog.getByRole('button', { name: '取消', exact: true }).click()
  await cropDialog.waitFor({ state: 'hidden' })
  assert.deepEqual(await readPreviewNaturalSize(page), { width: 1600, height: 1200 }, `${label}: cancel should keep prior pending image`)

  // Remove image, select same file, cancel, then re-select the exact same file -> must trigger again!
  await page.getByRole('button', { name: '移除待发送题图', exact: true }).click()
  assert.equal(await page.locator('.composer-image-thumbnail').count(), 0)

  const sameFile = { name: 'repeat-same-file.jpg', mimeType: 'image/jpeg', buffer: worksheet1600 }
  await galleryInput.setInputFiles(sameFile)
  await waitForCropDialogSettled(page)
  await cropDialog.getByRole('button', { name: '取消', exact: true }).click()
  await cropDialog.waitFor({ state: 'hidden' })
  assert.equal(await page.locator('.composer-image-thumbnail').count(), 0, `${label}: cancel with no prior image leaves preview empty`)

  await galleryInput.setInputFiles(sameFile)
  await waitForCropDialogSettled(page)
  await cropDialog.getByRole('button', { name: '取消', exact: true }).click()
  await cropDialog.waitFor({ state: 'hidden' })

  // 8. High-res camera photo (3000x2250) cropped output caps long edge at 2000px and uploads valid JPEG
  const highRes3000 = await buildWorksheetImage(page, 3000, 2250, 'image/jpeg')
  await cameraInput.setInputFiles({
    name: 'highres-camera.jpg',
    mimeType: 'image/jpeg',
    buffer: highRes3000,
  })
  await waitForCropDialogSettled(page)
  await cropDialog.getByRole('button', { name: '确认裁剪', exact: true }).click()
  await cropDialog.waitFor({ state: 'hidden' })

  const cappedSize = await readPreviewNaturalSize(page)
  assert.ok(
    Math.max(cappedSize.width, cappedSize.height) <= 2000 && Math.max(cappedSize.width, cappedSize.height) >= 1800,
    `${label}: high-res crop should cap long edge around 2000px, got ${JSON.stringify(cappedSize)}`,
  )

  // Submit cropped image and verify FormData MIME + extension + size
  await page.getByRole('button', { name: '发送问题', exact: true }).click()
  await page.waitForFunction(() => document.querySelector('.composer-image-thumbnail') === null)
  assert.equal(uploadedPayloads.length, 1, `${label}: expected 1 uploaded image payload`)
  assert.equal(uploadedPayloads[0].type, 'image/jpeg')
  assert.match(uploadedPayloads[0].name, /-crop\.jpg$/)
  assert.ok(uploadedPayloads[0].size > 1000 && uploadedPayloads[0].size <= 8 * 1024 * 1024)

  assert.deepEqual(errors, [], `${label}: unexpected page errors: ${errors.join('; ')}`)
  console.log(`PASS ${label}: crop-dialog, 8 handles, reset, rotate-360, gallery/camera auto-open, use-original, cancel+reselect, highres-cap (${cappedSize.width}x${cappedSize.height})`)
  await context.close()
}

try {
  await runScenario({
    label: 'desktop-1440x900',
    viewport: { width: 1440, height: 900 },
    hasTouch: false,
  })
  await runScenario({
    label: 'tablet-1024x768',
    viewport: { width: 1024, height: 768 },
    hasTouch: true,
  })
} finally {
  await browser.close()
}
