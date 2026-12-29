
import type { QuantModel } from '@/lib/api/types'

/** `/api/qtadmin/nn_networks` 的一项: model_ids 来自**任意状态**的模型(含已归档), 不带状态与资金档 */
export interface NnNetwork {
  network_id: string
  model_ids: string[]
  model_names: string[]
  label?: string
  trained_at?: string
  params_total?: number | null
}

export interface NetworkOption {
  networkId: string
  text: string
  /** 当前可见的模型(按开关过滤后), 资金从大到小 */
  models: QuantModel[]
  defaultModelId: string
  /** 可见模型多于一个才需要第二个下拉 */
  needsModelPicker: boolean
  /** 该网络下全部模型都已归档(只在打开"显示已归档"时才会出现) */
  allArchived: boolean
}

export const GBDT_PREFIX = 'gbdt:'
const LIVE_STATUS = new Set(['running', 'active'])

const byCapitalDesc = (a: QuantModel, b: QuantModel) =>
  (b.initial_capital - a.initial_capital) || a.id.localeCompare(b.id)

/** 权重短码: `net_ccc0000003` → `ccc000`; 存量无内容指纹的网络(`net_legacy_*`)如实写 legacy, 不假装有短码 */
export function shortDigest(networkId: string): string {
  const m = /^net_([0-9a-f]+)$/i.exec(networkId)
  return m ? m[1].slice(0, 6) : 'legacy'
}

export function capitalText(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—'
  return v >= 10000 ? `${+(v / 10000).toFixed(2)}万` : String(v)
}

/** 默认模型: 在运行(running/active)里资金最大的; 一个在运行的都没有(只剩归档)时回退到全部里资金最大的 */
export function pickDefaultModel(models: QuantModel[]): QuantModel | undefined {
  const live = models.filter((m) => LIVE_STATUS.has(m.status)).sort(byCapitalDesc)
  return live[0] ?? [...models].sort(byCapitalDesc)[0]
}

export function networkText(n: NnNetwork, visibleCount: number): string {
  const parts: string[] = []
  if (n.params_total) parts.push(`${n.params_total.toLocaleString('en-US')} 参数`)
  const d = /^\d{4}-(\d{2}-\d{2})/.exec(n.trained_at ?? '')
  if (d) parts.push(`训练 ${d[1]}`)
  parts.push(shortDigest(n.network_id))
  parts.push(`含 ${visibleCount} 个模型`)
  return parts.join(' · ')
}

/** 网络选项(同权重只列一次)。没有任何可见模型的网络不出现 —— 没有 model_id 就查不了打分。 */
export function buildNetworkOptions(
  networks: NnNetwork[], models: QuantModel[], showArchived: boolean,
): NetworkOption[] {
  const byId = new Map(models.map((m) => [m.id, m]))
  const out: NetworkOption[] = []
  for (const n of networks) {
    const all = n.model_ids.map((id) => byId.get(id)).filter((m): m is QuantModel => !!m)
    const visible = all.filter((m) => showArchived || m.status !== 'archived')
    const def = pickDefaultModel(visible)
    if (!def) continue          // 没有任何可见模型的网络不出现(没有 model_id 就查不了打分)
    const allArchived = all.every((m) => m.status === 'archived')
    out.push({
      networkId: n.network_id,
      text: networkText(n, visible.length) + (allArchived ? ' · 已归档' : ''),
      models: [...visible].sort(byCapitalDesc),
      defaultModelId: def.id,
      needsModelPicker: visible.length > 1,
      allArchived,
    })
  }
  return out
}

export function gbdtOptions(models: QuantModel[], showArchived: boolean): QuantModel[] {
  return models.filter((m) => m.source === 'gbdt' && (showArchived || m.status !== 'archived'))
}

/** 第一个下拉的取值 → 应选中的 model_id。网络取默认模型, GBDT 直接是具体模型。 */
export function resolveSelection(
  value: string, options: NetworkOption[], gbdt: QuantModel[],
): { kind: 'nn' | 'gbdt'; modelId: string } | null {
  if (value.startsWith(GBDT_PREFIX)) {
    const id = value.slice(GBDT_PREFIX.length)
    return gbdt.some((m) => m.id === id) ? { kind: 'gbdt', modelId: id } : null
  }
  const o = options.find((x) => x.networkId === value)
  return o ? { kind: 'nn', modelId: o.defaultModelId } : null
}

/** 当前选中的 model_id 属于哪个网络选项(派生, 不另存状态) */
export function networkOfModel(modelId: string, options: NetworkOption[]): NetworkOption | undefined {
  return options.find((o) => o.models.some((m) => m.id === modelId))
}

/** 选中的模型在当前过滤条件下是否仍可见(开关关掉归档、模型被清理后要回退到未选) */
export function selectionVisible(modelId: string, options: NetworkOption[], gbdt: QuantModel[]): boolean {
  return !!modelId && (!!networkOfModel(modelId, options) || gbdt.some((m) => m.id === modelId))
}

/** 「模型结构」页的下拉: NN 模型合并成一项(它读的神经元数据不区分网络/模型), 其余模型原样 */
export function structureModelOptions(models: QuantModel[]): { value: string; label: string }[] {
  const nn = models.filter((m) => m.source === 'nn')
  const out: { value: string; label: string }[] = []
  const rep = pickDefaultModel(nn)
  if (rep) out.push({ value: rep.id, label: '神经网络(服务器在跑)' })
  for (const m of models) if (m.source !== 'nn') out.push({ value: m.id, label: m.name })
  return out
}
