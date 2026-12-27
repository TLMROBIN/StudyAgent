export const CAMPUS_TRIAL_BADGE_LABEL = '试行版'
export const CAMPUS_TRIAL_NOTICE_TEXT = '新功能刚上线，可能还不稳定，如遇异常可返回原入口或反馈。'

export interface CampusInteropNoticeState {
  returnLink?: string | null
  hasMaterial?: boolean
  contextUnavailable?: boolean
}

export function shouldShowCampusInteropNotice(state: CampusInteropNoticeState): boolean {
  return Boolean(
    (typeof state.returnLink === 'string' && state.returnLink.trim().length > 0)
    || state.hasMaterial
    || state.contextUnavailable,
  )
}
