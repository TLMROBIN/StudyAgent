export const VIEWPORT_HEIGHT_PROPERTY = '--app-viewport-height'
const KEYBOARD_SHRINK_THRESHOLD_PX = 120
const COMPACT_VIEWPORT_MAX_HEIGHT_PX = 500
const SHORT_VIEWPORT_MAX_HEIGHT_PX = 390
const TIGHT_VIEWPORT_MAX_HEIGHT_PX = 300

type ViewportEventTarget = {
  addEventListener?: (type: string, listener: () => void) => void
  removeEventListener?: (type: string, listener: () => void) => void
}

type ViewportWindow = ViewportEventTarget & {
  innerWidth?: number
  innerHeight?: number
  navigator?: { userAgent?: string }
  visualViewport?: ViewportEventTarget & { width?: number | null; height?: number | null; offsetTop?: number } | null
  document?: {
    documentElement?: {
      dataset?: Record<string, string>
      style?: {
        setProperty: (property: string, value: string) => void
      }
    }
  }
}

const viewportBaselines = new WeakMap<ViewportWindow, { width: number; maxHeight: number }>()

function defaultWindow(): ViewportWindow | null {
  if (typeof window === 'undefined') {
    return null
  }
  return window
}

function positiveHeight(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : 0
}

function measureViewportWidth(win: ViewportWindow): number {
  const visualWidth = positiveHeight(win.visualViewport?.width)
  const innerWidth = positiveHeight(win.innerWidth)
  return visualWidth || innerWidth
}

export function measureViewportHeight(win: ViewportWindow | null = defaultWindow()): number {
  if (!win) {
    return 0
  }

  const innerHeight = positiveHeight(win.innerHeight)
  const visualHeight = positiveHeight(win.visualViewport?.height)

  if (innerHeight && visualHeight) {
    return Math.min(innerHeight, visualHeight)
  }
  return visualHeight || innerHeight
}

export function syncViewportHeight(win: ViewportWindow | null = defaultWindow()): number {
  const height = measureViewportHeight(win)
  const root = win?.document?.documentElement
  if (!height || !root?.style || !win) {
    return height
  }

  const width = measureViewportWidth(win)
  const prev = viewportBaselines.get(win)
  const orientationChanged = Boolean(prev && width > 0 && prev.width > 0 && Math.abs(width - prev.width) > 40)
  const baseline = (!prev || orientationChanged)
    ? { width, maxHeight: height }
    : { width: width || prev.width, maxHeight: Math.max(prev.maxHeight, height) }
  viewportBaselines.set(win, baseline)
  const keyboardOpen = baseline.maxHeight - height >= KEYBOARD_SHRINK_THRESHOLD_PX

  root.style.setProperty(VIEWPORT_HEIGHT_PROPERTY, `${height}px`)
  root.style.setProperty('--app-viewport-offset-top', `${Math.max(0, win?.visualViewport?.offsetTop || 0)}px`)
  if (root.dataset) {
    root.dataset.keyboardOpen = String(keyboardOpen)
    root.dataset.compactViewport = String(height < COMPACT_VIEWPORT_MAX_HEIGHT_PX)
    root.dataset.shortViewport = String(height <= SHORT_VIEWPORT_MAX_HEIGHT_PX)
    root.dataset.tightViewport = String(height <= TIGHT_VIEWPORT_MAX_HEIGHT_PX)
    // Older Android WebViews can report a full viewport and zero safe-area
    // insets even while three-button system navigation overlays the page.
    root.dataset.androidViewport = String(/Android/i.test(win?.navigator?.userAgent || ''))
  }
  return height
}

export function installViewportHeight(win: ViewportWindow | null = defaultWindow()): () => void {
  if (!win) {
    return () => {}
  }

  const sync = () => {
    syncViewportHeight(win)
    // Ordinary pages and modal editors scroll; the fixed chat shell instead follows visualViewport.
    if (typeof document !== 'undefined') {
      const active = document.activeElement as HTMLElement | null
      if (active?.matches('.student-feedback-page textarea, .formula-editor-dialog textarea, .formula-editor-dialog input')) {
        active.scrollIntoView({ block: 'nearest' })
      }
    }
  }

  let focusTimer: ReturnType<typeof setTimeout> | undefined
  const focusSync = () => {
    clearTimeout(focusTimer)
    focusTimer = setTimeout(sync, 350)
  }
  sync()
  win.addEventListener?.('focusin', focusSync)
  win.addEventListener?.('resize', sync)
  win.addEventListener?.('orientationchange', sync)
  win.visualViewport?.addEventListener?.('resize', sync)
  win.visualViewport?.addEventListener?.('scroll', sync)

  return () => {
    clearTimeout(focusTimer)
    viewportBaselines.delete(win)
    win.removeEventListener?.('focusin', focusSync)
    win.removeEventListener?.('resize', sync)
    win.removeEventListener?.('orientationchange', sync)
    win.visualViewport?.removeEventListener?.('resize', sync)
    win.visualViewport?.removeEventListener?.('scroll', sync)
  }
}
