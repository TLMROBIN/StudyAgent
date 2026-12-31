// 按钮点按「像素涟漪」：三件事——
// 1) 把点按坐标写入按钮的 CSS 变量（--ripple-x/--ripple-y）；
// 2) 给按钮加 .ripple-playing 类触发动画（不绑 :active：手指抬起后动画继续
//    播完「扩散 → 淡出」，而不是立即消失）；animationend 时摘类复位。
// 3) 启动时用 canvas 生成「中心密、边缘疏」的 Bayer 抖动像素场 PNG，注入为
//    :root 的 --ripple-field-light / --ripple-field-ink，供 styles.css 的 ::after
//    涟漪动画使用（clip-path circle 按 steps 逐级外扩：小像素一圈圈向外冒，越靠外越稀疏）。
//
// document 级事件委托，组件零侵入；坐标用 CSS 变量而不是 JS 生成 DOM。

const RIPPLE_SELECTOR = [
  '.primary-button',
  '.ghost-button',
  '.send-question-button',
  '.study-tool-button',
  '.banner-button',
  '.restore-button',
  '.fill-default-button',
  '.sidebar-toggle',
  '.toolbox-link',
].join(', ')

function nearestRippleTarget(target: EventTarget | null): HTMLElement | null {
  if (!(target instanceof Element)) return null
  return target.closest<HTMLElement>(RIPPLE_SELECTOR)
}

export function installButtonRipple(): void {
  if (typeof window === 'undefined') return
  installPixelField()

  // pointerdown 覆盖鼠标/触摸/笔；坐标即「点按处」
  window.addEventListener(
    'pointerdown',
    (event) => {
      const button = nearestRippleTarget(event.target)
      if (!button || button.disabled) return
      const rect = button.getBoundingClientRect()
      const px = event.clientX - rect.left
      const py = event.clientY - rect.top
      // 类触发：一旦启动就播完整段「扩散 → 淡出」，与手指是否按住无关；
      // 先摘类 + 强制 reflow，保证连点时第二下从头重播
      primeRipple(button, px, py)
      button.style.setProperty('--ripple-x', `${Number.isFinite(px / rect.width) ? (px / rect.width) * 100 : 50}%`)
      button.style.setProperty('--ripple-y', `${Number.isFinite(py / rect.height) ? (py / rect.height) * 100 : 50}%`)
      button.classList.remove('ripple-playing')
      void button.offsetWidth
      button.classList.add('ripple-playing')
    },
    { passive: true },
  )

  // 动画播完后摘类复位，让下一次按下能重新触发
  window.addEventListener(
    'animationend',
    (event) => {
      if (event.animationName !== 'button-ripple') return
      const el = event.target
      if (el instanceof Element && el.matches('.ripple-playing')) {
        el.classList.remove('ripple-playing')
      }
    },
    { passive: true },
  )

  // 键盘激活（Enter/Space）没有指针坐标：把圆心重置回按钮中心，同样类触发
  window.addEventListener(
    'keydown',
    (event) => {
      if (event.key !== 'Enter' && event.key !== ' ') return
      const button = nearestRippleTarget(event.target)
      if (!button) return
      const rect = button.getBoundingClientRect()
      primeRipple(button, rect.width / 2, rect.height / 2)
      button.style.setProperty('--ripple-x', '50%')
      button.style.setProperty('--ripple-y', '50%')
      button.classList.remove('ripple-playing')
      void button.offsetWidth
      button.classList.add('ripple-playing')
    },
    { passive: true },
  )
}

/** 计算本次点按需要的像素场直径与揭示半径，写入按钮级 CSS 变量 */
function primeRipple(button: HTMLElement, px: number, py: number): void {
  const w = button.offsetWidth
  const h = button.offsetHeight
  if (!w || !h) return
  // 点按点到最远角的距离 → 揭示半径；直径取其两倍（像素场正好铺满）
  const farthest = Math.max(
    Math.hypot(px, py),
    Math.hypot(w - px, py),
    Math.hypot(px, h - py),
    Math.hypot(w - px, h - py),
  )
  const size = Math.ceil(farthest * 2)
  button.style.setProperty('--ripple-field-size', `${size}px`)
  button.style.setProperty('--ripple-reveal-r', `${Math.ceil(farthest) + 1}px`)
}

/* ------------------------------------------------------------------ */
/* 像素场生成                                                          */
/* ------------------------------------------------------------------ */

/**
 * 4×4 Bayer 矩阵：抖动阈值，决定「半径多大时该像素出现」。
 * 值越大 → 该像素越晚出现 → 离圆心越远才显形，形成由密到疏的同心环。
 */
const BAYER_4X4 = [
  [0, 8, 2, 10],
  [12, 4, 14, 6],
  [3, 11, 1, 9],
  [15, 7, 13, 5],
]

/** 像素场网格：S × S 个像素槽位（直径 640px 时每格 2.5px 的硬边小方块） */
const FIELD_STEPS = 256

/** field 直径（CSS px）。640px 可铺满任意按钮（侧栏按钮最大宽 ~208px）且仍有外圈稀疏带 */
const FIELD_SIZE = 640

interface FieldTheme {
  /** 显形像素的颜色 */
  dot: string
  /** 背景像素的颜色（肉眼近于不可见，但让渐隐期自然） */
  dim: string
}

/** 浅色像素用于深色底（实心 primary / 侧栏切换）；墨色像素用于浅色底（ghost 等） */
const THEMES: Record<'light' | 'ink', FieldTheme> = {
  light: { dot: 'rgba(255, 255, 255, 0.45)', dim: 'rgba(255, 255, 255, 0.07)' },
  ink: { dot: 'rgba(51, 65, 85, 0.16)', dim: 'rgba(51, 65, 85, 0.05)' },
}

/**
 * Bayer 抖动像素场：像素点存不存在由「半径 vs Bayer 阈值」决定，
 * 每个环带密度不同 → 视觉上中心密、越往外越稀疏。
 */
function makeFieldDataURL(size: number, theme: FieldTheme): string {
  const canvas = document.createElement('canvas')
  canvas.width = size
  canvas.height = size
  const ctx = canvas.getContext('2d')
  if (!ctx) return ''

  const half = size / 2
  const maxRadius = half
  const center = half - 0.5
  ctx.clearRect(0, 0, size, size)

  for (let gy = 0; gy < FIELD_STEPS; gy += 1) {
    for (let gx = 0; gx < FIELD_STEPS; gx += 1) {
      const px = (gx * size) / FIELD_STEPS
      const py = (gy * size) / FIELD_STEPS
      const cell = size / FIELD_STEPS
      const cx = px + cell / 2
      const cy = py + cell / 2
      // 归一化半径 0..1
      const r = Math.hypot(cx - center, cy - center) / maxRadius
      if (r > 1) continue
      // Bayer 阈值 0..1：半径超过阈值的像素不画 → 外圈稀疏
      const threshold = BAYER_4X4[gy % 4][gx % 4] / 16
      if (r > threshold) continue
      ctx.fillStyle = theme.dot
      ctx.fillRect(px, py, cell, cell)
    }
  }

  return canvas.toDataURL('image/png')
}

/** 注入 CSS 变量（只跑一次） */
let fieldInstalled = false
function installPixelField(): void {
  if (fieldInstalled || typeof document === 'undefined') return
  fieldInstalled = true
  const root = document.documentElement
  root.style.setProperty('--ripple-field-light', `url("${makeFieldDataURL(FIELD_SIZE, THEMES.light)}")`)
  root.style.setProperty('--ripple-field-ink', `url("${makeFieldDataURL(FIELD_SIZE, THEMES.ink)}")`)
}
