// 统一轻提示/确认弹窗入口：基于 Vant（showToast / showConfirmDialog / showDialog）。
// 页面不要直接 import 'vant'，统一从这里取，方便后续主题与文案口径调整。
import { showConfirmDialog, showDialog, showToast } from 'vant'

export type NotifyType = 'info' | 'success' | 'warning' | 'error'

export function toast(message: string, type: NotifyType = 'info'): void {
  // Vant ToastType 没有 warning 档位，warning/info 统一降级为纯文本提示
  showToast({ message, type: type === 'error' ? 'fail' : type === 'success' ? 'success' : 'text' })
}

export function toastSuccess(message: string): void {
  toast(message, 'success')
}

export function toastError(message: string): void {
  toast(message, 'error')
}

export interface ConfirmOptions {
  title?: string
  message: string
  confirmText?: string
  cancelText?: string
}

/** 确认弹窗：resolve=true 表示点了确认；取消时 resolve false（不抛异常） */
export async function confirmDialog(options: ConfirmOptions): Promise<boolean> {
  try {
    await showConfirmDialog({
      title: options.title,
      message: options.message,
      confirmButtonText: options.confirmText ?? '确认',
      cancelButtonText: options.cancelText ?? '取消',
    })
    return true
  } catch {
    return false
  }
}

/** 信息弹窗（只有确认按钮）：resolve=true 表示点了确认 */
export async function infoDialog(options: Omit<ConfirmOptions, 'cancelText'>): Promise<boolean> {
  try {
    await showDialog({
      title: options.title,
      message: options.message,
      confirmButtonText: options.confirmText ?? '知道了',
    })
    return true
  } catch {
    return false
  }
}export interface PromptOptions {
  title?: string
  message?: string
  placeholder?: string
  confirmText?: string
  cancelText?: string
  /** 返回错误文案表示校验失败；返回空串/undefined 表示通过 */
  validate?: (value: string) => string | true
  type?: 'text' | 'textarea' | 'password'
}

/**
 * 输入弹窗：确认时 resolve 输入值；取消/关闭时 resolve null。
 * 内部用 Vant Dialog + 动态注入 textarea 实现，避免引入额外依赖。
 */
export async function promptDialog(options: PromptOptions): Promise<string | null> {
  const wrapper = document.createElement('div')
  document.body.appendChild(wrapper)
  let closed = false
  let resolveFn: ((value: string | null) => void) | null = null
  const result = new Promise<string | null>((resolve) => { resolveFn = resolve })
  const finish = (value: string | null) => {
    if (closed) return
    closed = true
    resolveFn?.(value)
    app?.unmount()
    setTimeout(() => wrapper.remove(), 0)
  }
  const { createApp, h, ref } = await import('vue')
  const { showDialog: showDialogComponent } = await import('vant')
  const value = ref('')
  const error = ref('')
  let app: ReturnType<typeof createApp> | null = null
  app = createApp({
    setup() {
      const validate = (): boolean => {
        if (options.validate) {
          const verdict = options.validate(value.value)
          if (verdict !== true && verdict) {
            error.value = verdict
            return false
          }
        }
        error.value = ''
        return true
      }
      const confirm = () => {
        if (!validate()) return
        finish(value.value)
      }
      const cancel = () => finish(null)
      return () => h(showDialogComponent as never, {
        show: true,
        title: options.title,
        message: '',
        showCancelButton: true,
        confirmButtonText: options.confirmText ?? '确认',
        cancelButtonText: options.cancelText ?? '取消',
        'onUpdate:show': (show: boolean) => { if (!show) cancel() },
        onConfirm: confirm,
        onCancel: cancel,
      }, {
        default: () => [
          options.message ? h('p', { class: 'notify-prompt__message' }, options.message) : null,
          h('textarea', {
            class: 'notify-prompt__input',
            value: value.value,
            rows: 4,
            placeholder: options.placeholder ?? '',
            onInput: (event: Event) => { value.value = (event.target as HTMLTextAreaElement).value },
          }),
          error.value ? h('p', { class: 'notify-prompt__error', role: 'alert' }, error.value) : null,
        ],
      })
    },
  })
  const mount = document.createElement('div')
  wrapper.appendChild(mount)
  app.mount(mount)
  return result
}
