// 流式回答平滑器：后端按句子边界/安全校验闸门成批发射 SSE chunk，前端若原样
// 逐块追加，就会表现为"停顿后一块一块地跳"。这里把已到达的文本按固定节奏
// （intervalMs）分多次追加到气泡里，只影响显示节奏，不改动任何内容本身。
export interface StreamSmootherOptions {
  /** 每次追加回调（只在有新内容时触发） */
  append: (text: string) => void
  /** 排空节奏（毫秒），默认 45ms ≈ 22fps，兼顾平板上的富文本重渲染成本 */
  intervalMs?: number
  /** 单次追加的最大字符数，防止大积压一次性弹出 */
  maxCharsPerTick?: number
  /**
   * 定时器实现，默认使用全局 setTimeout/clearTimeout（浏览器与 Node 通用）。
   * 测试可注入假时钟。
   */
  schedule?: (callback: () => void, ms: number) => unknown
  cancel?: (handle: unknown) => void
}

export class StreamSmoother {
  private pending = ''
  private handle: unknown = null
  private disposed = false
  private readonly options: Required<Pick<StreamSmootherOptions, 'intervalMs' | 'maxCharsPerTick'>> & StreamSmootherOptions

  constructor(options: StreamSmootherOptions) {
    this.options = { intervalMs: 45, maxCharsPerTick: 160, ...options }
  }

  /** 缓存新到达的文本，并确保排空定时器在跑 */
  push(text: string): void {
    if (!text || this.disposed) return
    this.pending += text
    this.ensureDraining()
  }

  /** 立即追加全部剩余内容（done / 出错时收尾用） */
  flush(): void {
    this.stopTimer()
    if (this.pending) {
      const rest = this.pending
      this.pending = ''
      this.options.append(rest)
    }
  }

  /** 丢弃未显示的剩余内容（重试 restart / 中止时用），已显示的不回滚 */
  reset(): void {
    this.stopTimer()
    this.pending = ''
  }

  /** 停止定时器并丢弃剩余内容；之后不应再 push */
  dispose(): void {
    this.disposed = true
    this.reset()
  }

  /** 供测试与调试：当前尚未显示的字符数 */
  get pendingChars(): number {
    return this.pending.length
  }

  private ensureDraining(): void {
    if (this.handle !== null || this.disposed) return
    const schedule = this.options.schedule ?? ((callback: () => void, ms: number) => setTimeout(callback, ms))
    const cancel = this.options.cancel ?? ((handle: unknown) => clearTimeout(handle as ReturnType<typeof setTimeout>))
    const tick = (): void => {
      this.handle = null
      if (!this.pending) return
      // 几何排空：积压越多每拍吐得越多，但不超过 maxCharsPerTick；
      // 至少吐 2 个字符，保证慢速 token 流也看起来连续。
      const step = Math.min(Math.max(2, Math.ceil(this.pending.length / 10)), this.options.maxCharsPerTick)
      const text = this.pending.slice(0, step)
      this.pending = this.pending.slice(step)
      this.options.append(text)
      if (this.pending) this.ensureDraining()
    }
    this.handle = schedule(tick, this.options.intervalMs)
    if (this.handle === null) {
      // 理论上不会发生（setTimeout 总返回句柄），仅防注入实现返回 null 导致停摆
      this.handle = undefined
      queueMicrotask(tick)
    }
  }

  private stopTimer(): void {
    if (this.handle === null) return
    const cancel = this.options.cancel ?? ((handle: unknown) => clearTimeout(handle as ReturnType<typeof setTimeout>))
    cancel(this.handle)
    this.handle = null
  }
}
