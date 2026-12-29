/**
 * 生命周期操作按钮组(回测评估 / 试运行 / 上架 / 下架 / 归档 / 重新启用 / 删除)。
 *
 * 列表页的行尾「⋯」弹层与详情页页头**共用这一份** —— 迁出前这些按钮只在 Models.tsx
 * 的卡片里存在一处; 改版后有两个入口, 复制一份等于两套状态机, 迟早分叉。
 * 按钮显隐规则、title 文案、mutation 与 toast 文案全部逐字保留。
 *
 * 上架 / 下架 / 归档 / 删除四个动作走 ConfirmDialog(独立审查 G20): 上架让用户端可见可跟随,
 * 删除不可恢复 —— 之前删除只有浏览器原生的裸确认弹窗、其余三个连确认都没有, 误触即生效。
 * 开始/停止试运行、重新启用可逆, 不加确认。
 */
import { toLocalYMD } from '@/lib/date'
import { isCopy, pendingStart } from './duplicate'
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { ConfirmDialog } from '@/components/ConfirmDialog'
import { toast } from '@/components/Toast'
import { api, type QuantModel } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { lifecycleOf } from './shared'

export function LifecycleActions({ m, onDeleted, compact = false }: {
  m: QuantModel
  /** 删除成功后的去处(列表页关弹层 / 详情页回列表) */
  onDeleted?: () => void
  compact?: boolean
}) {
  const qc = useQueryClient()
  const copy = isCopy(m)
  const waiting = pendingStart(m, toLocalYMD())
  const [confirming, setConfirming] = useState<'list' | 'unlist' | 'archive' | 'delete' | null>(null)
  const refresh = () => {
    qc.invalidateQueries({ queryKey: QK.models })
    qc.invalidateQueries({ queryKey: QK.modelOne(m.id) })
    qc.invalidateQueries({ queryKey: QK.modelAccounts })
  }

  const bt = useMutation({
    mutationFn: (id: string) => api.modelBacktest(id),
    onSuccess: () => { toast('回测完成,指标已更新', 'success'); refresh() },
    onError: (e: Error) => toast(e.message, 'error'),
  })
  const setStatus = useMutation({
    mutationFn: (v: { id: string; status: 'running' | 'active' | 'archived' | 'candidate' }) => api.modelSetStatus(v.id, v.status),
    onSuccess: (r) => { if (r.status === 'running') toast(copy ? '已恢复副本试运行计划，不自动上架' : '已开始试运行 · 参与自动交易攒实盘记录, 满3个交割日自动正式上架', 'success'); refresh(); setConfirming(null) },
    onError: (e: Error) => toast(e.message, 'error'),
  })
  const setListed = useMutation({
    mutationFn: (v: { id: string; listed: boolean; capital?: number }) =>
      api.modelSetListed(v.id, v.listed, v.capital),
    onSuccess: (r) => { toast(r.listed ? `已正式上架(资金规模 ${(r.initial_capital / 10000).toFixed(0)}万)· 用户端可见可跟踪` : '已下架 · 回到试运行(用户端不可见)', 'success'); refresh(); setConfirming(null) },
    onError: (e: Error) => toast(e.message, 'error'),
  })
  const del = useMutation({
    mutationFn: (id: string) => api.modelDelete(id),
    onSuccess: () => { toast('已删除', 'success'); refresh(); setConfirming(null); onDeleted?.() },
    onError: (e: Error) => toast(e.message, 'error'),
  })

  const lc = lifecycleOf(m)
  const btn = `h-8 rounded px-3 text-xs max-md:h-10 ${compact ? '' : 'shrink-0'}`
  const capWan = ((m.initial_capital ?? 30000) / 10000).toFixed(0)
  // 四个确认框的文案与真正的 mutate 收在这里; 按钮 onClick 只负责打开
  const dialogs = {
    list: {
      title: `立即上架「${m.name}」?`,
      description: <>上架后用户端<b className="text-foreground">可见可跟随</b>, {copy ? '副本仅手动上架。' : '跳过正常的 3 个交割日等待。'}{waiting && `开始日 ${m.start_date} 前不交易。`}资金规模 {capWan}万。</>,
      confirmText: '确认上架', danger: false, requireTyping: undefined,
      pending: setListed.isPending, run: () => setListed.mutate({ id: m.id, listed: true }),
    },
    unlist: {
      title: `下架「${m.name}」?`,
      description: <>用户端不再可见(已跟随用户的账户保留), 模型回到试运行继续攒记录。</>,
      confirmText: '确认下架', danger: false, requireTyping: undefined,
      pending: setListed.isPending, run: () => setListed.mutate({ id: m.id, listed: false }),
    },
    archive: {
      title: `归档「${m.name}」?`,
      description: m.listed
        ? <>将同时下架(用户端不可见), 数据保留, 之后可重新启用。</>
        : <>封存, 数据保留, 之后可重新启用。</>,
      confirmText: '确认归档', danger: false, requireTyping: undefined,
      pending: setStatus.isPending, run: () => setStatus.mutate({ id: m.id, status: 'archived' }),
    },
    delete: {
      title: `永久删除「${m.name}」?`,
      description: (
        <>
          <b className="text-danger">不可恢复</b>。将删除该模型的定义、基因参数和回测指标(资金 {capWan}万)。
          {m.listed && <> <b className="text-foreground">它当前已上架</b>, 删除后用户端将看不到它。</>}
          <div className="mt-1.5">它名下的模拟账户与交割记录文件<b className="text-foreground">不会随之清除</b>, 只是不再出现在模型列表里。</div>
        </>
      ),
      confirmText: '永久删除', danger: true, requireTyping: undefined,
      pending: del.isPending, run: () => del.mutate(m.id),
    },
  } as const
  const dlg = confirming ? dialogs[confirming] : null
  return (
    <div className="flex flex-wrap items-center gap-2">
      <button onClick={() => bt.mutate(m.id)} disabled={bt.isPending}
        className={`${btn} border border-border hover:bg-base disabled:opacity-50`}>
        {bt.isPending ? '回测中…' : '回测评估'}
      </button>
      {/* 按钮严格按生命周期显隐(与后端状态机一一对应):
          候选: 开始试运行 / 归档
          试运行中: 立即上架 / 停止试运行(退回候选) / 归档
          已上架: 下架(回试运行) / 归档(同时下架)
          已归档: 重新启用(回候选) */}
      {lc === 'candidate' && (
        <button onClick={() => setStatus.mutate({ id: m.id, status: 'running' })}
          className={`${btn} border border-amber-500/40 bg-surface text-amber-800 dark:text-amber-500`}
          title={copy ? '副本按开始日试运行，不自动上架' : '开始试运行: 以该资金规模建运行账户, 参与每日自动交易攒实盘交割记录; 用户端此时不可见; 满3个有交割的交易日后自动正式上架'}>
          开始试运行({((m.initial_capital ?? 30000) / 10000).toFixed(0)}万)
        </button>
      )}
      {lc === 'running' && (
        <>
          <button onClick={() => setConfirming('list')}
            className={`${btn} bg-accent text-white hover:opacity-90`}
            title={copy ? '手动上架，开始日前不交易' : '跳过等待立即上架: 用户端可见可跟随; 正常路径是满3个交割日盘后自动转正'}>
            {copy ? '手动上架' : '立即上架'}
          </button>
          <button onClick={() => setStatus.mutate({ id: m.id, status: 'candidate' })}
            className={`${btn} border border-border text-secondary hover:bg-base`}
            title="停止自动交易, 退回候选(交割记录保留)">停止试运行</button>
        </>
      )}
      {lc === 'listed' && (
        <button onClick={() => setConfirming('unlist')}
          className={`${btn} border border-border text-secondary hover:bg-base`}
          title="下架: 用户端不再可见(已跟随用户的账户保留); 模型回到试运行继续攒记录">下架(回试运行)</button>
      )}
      {lc === 'archived' ? (
        <button onClick={() => setStatus.mutate({ id: m.id, status: 'candidate' })}
          className={`${btn} border border-blue-500/40 bg-surface text-blue-400`}
          title="重新启用: 回到候选, 之后可再开始试运行">重新启用</button>
      ) : (
        <button onClick={() => setConfirming('archive')}
          className={`${btn} border border-border text-secondary hover:bg-base`}
          title={m.listed ? '归档: 同时下架封存(用户端不可见), 数据保留' : '归档封存, 数据保留'}>归档</button>
      )}
      {/* 删除与主操作分开: 分隔线 + 描边危险色, 不再与「立即上架」同色并排 */}
      <span className="mx-1 h-4 w-px bg-border" aria-hidden="true" />
      <button onClick={() => setConfirming('delete')}
        className={`${btn} ml-auto border border-danger/50 text-danger hover:bg-danger/10`}>删除</button>
      <ConfirmDialog
        open={dlg != null}
        title={dlg?.title ?? ''}
        description={dlg?.description ?? null}
        confirmText={dlg?.confirmText ?? ''}
        danger={dlg?.danger ?? false}
        requireTyping={dlg?.requireTyping}
        pending={dlg?.pending ?? false}
        onConfirm={() => dlg?.run()}
        onCancel={() => setConfirming(null)}
      />
    </div>
  )
}
