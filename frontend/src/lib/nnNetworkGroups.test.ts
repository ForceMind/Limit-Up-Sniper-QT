import { describe, expect, it } from 'vitest'
import type { QuantModel } from '@/lib/api/types'
import {
  GBDT_PREFIX, buildNetworkOptions, capitalText, gbdtOptions, networkOfModel, networkText,
  pickDefaultModel, resolveSelection, selectionVisible, shortDigest, structureModelOptions,
  type NnNetwork,
} from './nnNetworkGroups'

const mk = (id: string, status: string, cap: number, source = 'nn', name = id): QuantModel =>
  ({ id, name, source, status, initial_capital: cap }) as unknown as QuantModel

const MODELS: QuantModel[] = [
  mk('a1', 'active', 20000), mk('a2', 'active', 180000), mk('a3', 'active', 60000),
  mk('a4', 'active', 20000), mk('a5', 'active', 60000),            // 网络 A: 5 个同权重模型
  mk('b1', 'active', 60000), mk('b2', 'active', 20000),            // 网络 B: 2 个影子
  mk('c1', 'active', 20000),                                        // 网络 C: 1 个影子
  mk('d1', 'archived', 20000), mk('d2', 'archived', 60000),        // 网络 D: 全部已归档
  mk('g1', 'active', 0, 'gbdt', 'GBDT-活'), mk('g2', 'archived', 0, 'gbdt', 'GBDT-归档'),
  mk('e1', 'active', 0, 'evolution', '进化模型'),
]
const NETS: NnNetwork[] = [
  { network_id: 'net_aaa0000001', model_ids: ['c1'], model_names: [], trained_at: '2024-02-19T01:00:00', params_total: 1234 },
  { network_id: 'net_bbb0000002', model_ids: ['d1', 'd2'], model_names: [], trained_at: '2024-03-05', params_total: 1234 },
  { network_id: 'net_ccc0000003', model_ids: ['a1', 'a2', 'a3', 'a4', 'a5'], model_names: [], trained_at: '2024-03-05', params_total: 1234 },
  { network_id: 'net_ddd0000004', model_ids: ['b1', 'b2'], model_names: [], trained_at: '2024-03-05', params_total: 1234 },
]

describe('同权重模型合并成一个网络项', () => {
  it('5 个同权重模型只出现一个选项, 按资金从大到小, 默认取在运行里资金最大的', () => {
    const o = buildNetworkOptions(NETS, MODELS, false).find((x) => x.networkId === 'net_ccc0000003')!
    expect(o.models.map((m) => m.id)).toEqual(['a2', 'a3', 'a5', 'a1', 'a4'])
    expect(o.defaultModelId).toBe('a2')
    expect(o.text).toContain('含 5 个模型')
  })

  it('按合成示例: NN 部分 3 项(不含归档), 打开"显示已归档"后 4 项, 不再是 10 项', () => {
    expect(buildNetworkOptions(NETS, MODELS, false)).toHaveLength(3)
    expect(buildNetworkOptions(NETS, MODELS, true)).toHaveLength(4)
  })

  it('网络文字: 参数量(千分位)·训练日·权重短码·模型数; 全归档的网络带"已归档"', () => {
    const opts = buildNetworkOptions(NETS, MODELS, true)
    const a = opts.find((x) => x.networkId === 'net_ccc0000003')!
    expect(a.text).toBe('1,234 参数 · 训练 03-05 · ccc000 · 含 5 个模型')
    const d = opts.find((x) => x.networkId === 'net_bbb0000002')!
    expect(d.text.endsWith('· 已归档')).toBe(true)
    expect(d.allArchived).toBe(true)
  })

  it('网络里登记了模型 id 但模型列表里没有: 不出现', () => {
    const ghost: NnNetwork[] = [{ network_id: 'net_ffffffffff', model_ids: ['nope'], model_names: [] }]
    expect(buildNetworkOptions(ghost, MODELS, true)).toEqual([])
  })
})

describe('已归档默认隐藏', () => {
  const mixed: NnNetwork[] = [{ network_id: 'net_123456abcd', model_ids: ['x1', 'x2', 'x3'], model_names: [] }]
  const ms = [mk('x1', 'active', 30000), mk('x2', 'archived', 300000), mk('x3', 'running', 10000)]

  it('默认不含归档; 打开开关后含归档且排序仍按资金', () => {
    expect(buildNetworkOptions(mixed, ms, false)[0].models.map((m) => m.id)).toEqual(['x1', 'x3'])
    expect(buildNetworkOptions(mixed, ms, true)[0].models.map((m) => m.id)).toEqual(['x2', 'x1', 'x3'])
  })

  it('默认模型不会落到已归档的(哪怕它资金最大)', () => {
    expect(buildNetworkOptions(mixed, ms, true)[0].defaultModelId).toBe('x1')
  })

  it('GBDT 同样默认隐藏归档', () => {
    expect(gbdtOptions(MODELS, false).map((m) => m.id)).toEqual(['g1'])
    expect(gbdtOptions(MODELS, true).map((m) => m.id)).toEqual(['g1', 'g2'])
  })
})

describe('多模型才出现第二个下拉', () => {
  it('单模型网络不需要; 多模型网络需要', () => {
    const opts = buildNetworkOptions(NETS, MODELS, false)
    expect(opts.find((x) => x.networkId === 'net_aaa0000001')!.needsModelPicker).toBe(false)
    expect(opts.find((x) => x.networkId === 'net_ccc0000003')!.needsModelPicker).toBe(true)
  })

  it('隐藏归档后只剩一个可见模型 → 也不需要', () => {
    const mixed: NnNetwork[] = [{ network_id: 'net_123456abcd', model_ids: ['x1', 'x2'], model_names: [] }]
    const ms = [mk('x1', 'active', 1), mk('x2', 'archived', 2)]
    expect(buildNetworkOptions(mixed, ms, false)[0].needsModelPicker).toBe(false)
    expect(buildNetworkOptions(mixed, ms, true)[0].needsModelPicker).toBe(true)
  })
})

describe('默认模型 / 选择解析 / 可见性', () => {
  it('pickDefaultModel: 在运行里资金最大; 全归档时回退到全部里资金最大; 空返回 undefined', () => {
    expect(pickDefaultModel([mk('p', 'archived', 5), mk('q', 'active', 1), mk('r', 'running', 2)])?.id).toBe('r')
    expect(pickDefaultModel([mk('p', 'archived', 5), mk('q', 'archived', 9)])?.id).toBe('q')
    expect(pickDefaultModel([])).toBeUndefined()
  })

  it('resolveSelection: 网络取默认模型, GBDT 取具体模型, 未知返回 null', () => {
    const opts = buildNetworkOptions(NETS, MODELS, false)
    const gb = gbdtOptions(MODELS, false)
    expect(resolveSelection('net_ccc0000003', opts, gb)).toEqual({ kind: 'nn', modelId: 'a2' })
    expect(resolveSelection(GBDT_PREFIX + 'g1', opts, gb)).toEqual({ kind: 'gbdt', modelId: 'g1' })
    expect(resolveSelection(GBDT_PREFIX + 'g2', opts, gb)).toBeNull()      // 归档的 GBDT 默认不可选
    expect(resolveSelection('net_unknown', opts, gb)).toBeNull()
  })

  it('selectionVisible / networkOfModel: 关掉归档后已选的归档模型不再可见', () => {
    const shown = buildNetworkOptions(NETS, MODELS, true)
    const hidden = buildNetworkOptions(NETS, MODELS, false)
    expect(networkOfModel('d1', shown)?.networkId).toBe('net_bbb0000002')
    expect(selectionVisible('d1', shown, [])).toBe(true)
    expect(selectionVisible('d1', hidden, [])).toBe(false)
    expect(selectionVisible('', hidden, [])).toBe(false)
  })
})

describe('展示辅助', () => {
  it('shortDigest: 取 net_ 之后前 6 位; legacy 网络如实写 legacy', () => {
    expect(shortDigest('net_ccc0000003')).toBe('ccc000')
    expect(shortDigest('net_legacy_m_abc')).toBe('legacy')
    expect(shortDigest('weird-id')).toBe('legacy')            // 解析不出短码一律如实写 legacy, 不截取任意字符冒充
  })
  it('networkText: 缺字段就省略, 不写 undefined', () => {
    expect(networkText({ network_id: 'net_abcdef1234', model_ids: [], model_names: [] }, 2)).toBe('abcdef · 含 2 个模型')
  })
  it('capitalText', () => {
    expect(capitalText(300000)).toBe('30万')
    expect(capitalText(10000)).toBe('1万')
    expect(capitalText(5000)).toBe('5000')
    expect(capitalText(undefined)).toBe('—')
  })
})

describe('模型结构页: NN 合并为一项', () => {
  it('10 个 NN 模型只出现一项(代表=在运行里资金最大), 其余模型原样', () => {
    const o = structureModelOptions(MODELS)
    expect(o.filter((x) => x.label.startsWith('神经网络'))).toEqual([{ value: 'a2', label: '神经网络(服务器在跑)' }])
    expect(o.map((x) => x.value)).toEqual(expect.arrayContaining(['g1', 'g2', 'e1']))
    expect(o).toHaveLength(1 + 3)
  })
  it('没有 NN 模型时不出现该项', () => {
    expect(structureModelOptions([mk('e1', 'active', 0, 'evolution', '进化')]).map((x) => x.value)).toEqual(['e1'])
  })
})
