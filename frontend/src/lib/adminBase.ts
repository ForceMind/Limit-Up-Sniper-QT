
export const ADMIN_BASE_FALLBACK = '/admin'

/** 归一后的 basename: 有前导斜杠、无尾随斜杠(如 `/admin`、`/qt-3fa9c21b`)。 */
export function adminBase(): string {
  const raw = (window as unknown as { __ADMIN_BASE__?: string }).__ADMIN_BASE__
  const value = (raw || '').trim().replace(/\/+$/, '')
  if (!value) return ADMIN_BASE_FALLBACK
  return value.startsWith('/') ? value : `/${value}`
}

/** 把含 basename 的完整路径剥成路由内部路径(navigate 会自己再拼 basename)。 */
export function stripAdminBase(path: string): string {
  const base = adminBase()
  if (path === base) return '/'
  if (path.startsWith(`${base}/`)) return path.slice(base.length) || '/'
  return path || '/'
}
