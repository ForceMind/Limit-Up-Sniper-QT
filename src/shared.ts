export const DASH = '—'
export function pnlClass(n: number): string {
  return n > 0 ? 'text-bull' : n < 0 ? 'text-bear' : 'text-secondary'
}
export function money(n: number): string {
  return n.toLocaleString('zh-CN', { maximumFractionDigits: 0 })
}
export function signMoney(n: number): string {
  return `${n > 0 ? '+' : ''}${money(n)}`
}
export function price(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return DASH
  return n.toFixed(2)
}
export function costPrice(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return DASH
  return n.toFixed(3)
}
export function signPctNum(p: number): string {
  return `${p > 0 ? '+' : ''}${p.toFixed(2)}%`
}