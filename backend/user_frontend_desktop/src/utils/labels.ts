/**
 * 后端状态码 → 界面中文(铁律8: 用户可见的一律中文, 内部控制码不外漏)。
 * 映射照移动端/旧 PC 同名函数, 未登记的值原样显示 —— 看得到原值好过被吞成空白,
 * 也便于发现后端新加了状态而这里没跟上。
 */

/** 跟随模型的交易准备状态(model_readiness.status), 同 index.html::modelReadinessLabel;
 *  策略页没有 readiness 时回退到 quality.status(verified/listed/unverified), 一并收在这里 */
const READINESS: Record<string, string> = {
  ready: '可交易',
  blocked: '交易受阻',
  needs_data: '新上架·实盘检验中',
  verified: '已验证',
  listed: '已上架',
  unverified: '未验证',
}

export function readinessLabel(status: string | null | undefined): string {
  const s = String(status || '').toLowerCase()
  return READINESS[s] ?? s
}

/** 市场环境(breadth regime), 同 index.html 市场环境那一行; unknown 是后端没数据时的值,
 *  旧 PC 把它也显示成"中性", 这里如实说"未知" */
const REGIME: Record<string, string> = {
  strong: '强势',
  weak: '弱势',
  neutral: '中性',
  unknown: '未知',
}

export function regimeLabel(regime: string | null | undefined): string {
  const s = String(regime || '').toLowerCase()
  return REGIME[s] ?? s
}
