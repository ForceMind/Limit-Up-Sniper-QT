import { useEffect, useRef, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { api, type QuantModel } from '@/lib/api'
import { toLocalYMD } from '@/lib/date'
import { copyName, copyPayload, dateIssue } from './duplicate'

const field = 'h-9 min-w-0 rounded border border-border bg-base px-2 text-sm text-foreground'
const button = 'h-8 rounded border border-border px-3 text-xs hover:bg-base disabled:opacity-50'

export function DuplicateDialog({ model, models, holidays, onClose, onCreated }: {
  model: QuantModel
  models: QuantModel[]
  holidays: string[]
  onClose: () => void
  onCreated: (ids: string[]) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const el = dialog.current!
    el.showModal()
    return () => el.close()
  }, [])
  const [multi, setMulti] = useState(false)
  const [day, setDay] = useState('')
  const [days, setDays] = useState<string[]>([])
  const [adding, setAdding] = useState(false)
  const [draft, setDraft] = useState('')
  const [custom, setCustom] = useState<string>()
  const [prefix, setPrefix] = useState(model.name)
  const today = toLocalYMD()
  const taken = models.filter(m => m.lineage?.duplicated_from === model.id).map(m => m.start_date || '')
  const issue = (d: string) => dateIssue(d, toLocalYMD(), holidays, taken)
  const dates = multi ? days : [day]
  const error = dates.map(issue).find(Boolean)
  const draftError = days.includes(draft) ? '这个日期已选' : issue(draft)
  const name = multi ? prefix : custom ?? copyName(model.name, day)
  const busyDraft = multi && adding
  const create = useMutation({
    mutationFn: () => api.modelDuplicate(model.id, copyPayload(multi, dates, name)),
    onSuccess: result => onCreated('copies' in result ? result.copies.map(m => m.id) : [result.id]),
    retry: false,
  })
  const pending = create.isPending
  const invalid = busyDraft || !!error || !dates.length || name.trim().length > 80
  const input = (value: string, change: (d: string) => void) => (
    <input type="date" aria-label="开始交易日" className={field + ' w-full'}
      min={new Date(Date.parse(today) + 86400000).toISOString().slice(0, 10)}
      max="9999-12-31" value={value} onChange={e => change(e.target.value)} />
  )
  return (
    <dialog ref={dialog} aria-labelledby="copy-title" onCancel={e => {
      e.preventDefault()
      if (!pending) onClose()
    }} className="m-auto max-h-[90dvh] w-[min(94vw,560px)] overflow-y-auto rounded-card border border-border bg-surface p-0 text-foreground shadow-xl backdrop:bg-black/40">
      <form onSubmit={e => {
        e.preventDefault()
        if (!pending && !invalid && !dates.some(issue)) create.mutate()
      }} onChange={() => { if (create.isError) create.reset() }}>
        <fieldset disabled={pending} className="min-w-0 space-y-4 p-5 text-sm">
          <div className="flex items-center justify-between">
            <h2 id="copy-title" className="text-lg font-semibold">复制模型</h2>
            <button type="button" aria-label="关闭" onClick={onClose} className="px-2 text-xl text-secondary">×</button>
          </div>
          <p className="break-words"><span className="mr-3 text-secondary">原模型</span>{model.name}</p>
          <div className="flex">
            {['单日复制', '多日复制'].map((label, i) => (
              <button type="button" key={label} aria-pressed={multi === !!i}
                className={`h-9 flex-1 border first:rounded-l last:rounded-r ${multi === !!i ? 'border-accent bg-accent/10 font-medium text-accent' : 'border-border'}`}
                onClick={() => { setMulti(!!i); create.reset() }}>{label}</button>
            ))}
          </div>
          <div className="space-y-2">
            <div>开始交易日 <span className="text-xs text-secondary">仅可选择今天之后的交易日{multi && '，每天创建一个副本'}</span></div>
            {!multi ? input(day, setDay) : <>
              <div className="flex flex-wrap gap-2">
                {days.map(d => <button type="button" key={d} aria-label={'移除 ' + d}
                  className={button} onClick={() => { setDays(days.filter(x => x !== d)); create.reset() }}>{d} <span className="ml-1">×</span></button>)}
                {!adding && <button type="button" className={button} onClick={() => setAdding(true)}>＋ 添加日期</button>}
              </div>
              {adding && <div className="flex flex-wrap items-center gap-2">
                <div className="min-w-[145px] flex-1">{input(draft, setDraft)}</div>
                <button type="button" disabled={!!draftError} className={button} onClick={() => {
                  setDays([...days, draft].sort()); setDraft(''); setAdding(false); create.reset()
                }}>添加</button>
                <button type="button" className={button} onClick={() => { setAdding(false); setDraft('') }}>取消添加</button>
              </div>}
              {adding && draft && draftError && <p role="alert" className="text-xs text-danger">{draftError}</p>}
            </>}
            {(multi || day) && error && <p role="alert" className="text-xs text-danger">{error}</p>}
          </div>
          <label className="flex items-center gap-3">{multi ? '名称前缀' : '副本名称'}
            <input className={field + ' flex-1'} maxLength={80} value={name}
              placeholder={multi ? model.name : '留空自动命名'} onChange={e => multi ? setPrefix(e.target.value) : setCustom(e.target.value)} />
          </label>
          {name.trim().length > 80 && <p role="alert" className="text-danger">名称最多 80 字，请缩短</p>}
          {multi && (days.length ? <div className="max-h-44 overflow-auto rounded border border-border">
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 bg-elevated"><tr><th className="p-2">开始交易日</th><th>副本名称</th></tr></thead>
              <tbody>{days.map(d => <tr key={d} className="border-t border-border">
                <td className="whitespace-nowrap p-2 font-mono">{d}</td>
                <td className="break-all">{copyName(prefix.trim() || model.name, d)}</td>
              </tr>)}</tbody>
            </table>
          </div> : <p className="text-xs text-secondary">添加日期后可预览副本名称</p>)}
          <p className="rounded bg-elevated p-3 text-xs leading-5 text-secondary">到开始日才试运行，不自动上架，可手动上架。<br />共用原模型权重，不复制账户和持仓。</p>
          {create.error && <p role="alert" className="break-words text-sm text-danger">{create.error.message}</p>}
          <div className="flex justify-end gap-2">
            <button type="button" className={button} onClick={onClose}>取消</button>
            <button type="submit" disabled={invalid || pending} className="h-8 rounded bg-accent px-3 text-xs text-white disabled:opacity-50">
              {pending ? '创建中…' : `创建 ${dates.length} 个副本`}
            </button>
          </div>
        </fieldset>
      </form>
    </dialog>
  )
}
