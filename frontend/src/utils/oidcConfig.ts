export interface OidcLoginConfig {
  enabled: boolean
  /** 本机临时登录开关（LOCAL_PASSWORD_LOGIN_ENABLED）开启时端点返回 true；旧后端无此字段 */
  local_login_enabled?: boolean
  message?: string
}

export function shouldShowOidcLogin(config: OidcLoginConfig | null | undefined): boolean {
  return config?.enabled === true
}

export function shouldShowLocalLogin(config: OidcLoginConfig | null | undefined): boolean {
  return config?.local_login_enabled === true
}
