/**
 * 通用确认框(受控)。给"不可恢复"或"改变用户端可见性"的操作用: 后果写在 description,
 * 危险操作 danger=true, 必须手输名字才能确认的传 requireTyping。
 *
 * createPortal 到 body(与 InfoPopover / WarmupBadge 同一写法): 调用方可能在
 * overflow 裁剪的容器或另一个弹层里(模型库行尾「⋯」弹层), 挂到 body 才不会被裁。
 * 打开时焦点落在「取消」上 —— 危险操作不许一个回车就确认。
 */
import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'

interface Props {
  open: boolean
  title: string
  /** 后果说明(用户可见, 中文) */
  description: ReactNode
  confirmText: string
  danger?: boolean
  /** 有值时要求输入与之完全一致才启用确认按钮 */
  requireTyping?: string
  onConfirm: () => void
  onCancel: () => void
  pending?: boolean
}

export function ConfirmDialog({ open, ...rest }: Props) {
  if (!open) return null
  return createPortal(<DialogBody {...rest} />, document.body)
}

/** 只在 open 时挂载: 输入框内容随每次打开重置, 不用在效果里清状态。 */
function DialogBody({
  title, description, confirmText, danger = false, requireTyping, onConfirm, onCancel, pending = false,
}: Omit<Props, 'open'>) {
  const [typed, setTyped] = useState('')
  const cancelRef = useRef<HTMLButtonElement>(null)
  const titleId = useId()

  useEffect(() => { cancelRef.current?.focus() }, [])
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onCancel() }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [onCancel])

  const typedOk = requireTyping == null || typed === requireTyping
  const canConfirm = typedOk && !pending
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40" onClick={onCancel}>
      <div
        role="dialog" aria-modal="true" aria-labelledby={titleId}
        className="w-[calc(100%-2rem)] max-w-sm rounded-card border border-border bg-surface p-4 shadow-2xl"
        onClick={e => e.stopPropagation()}
      >
        <div id={titleId} className="text-sm font-semibold text-foreground">{title}</div>
        <div className="mt-2 text-xs leading-relaxed text-secondary">{description}</div>
        {requireTyping != null && (
          <label className="mt-3 block text-xs text-secondary">
            请输入模型名以确认
            <input
              value={typed}
              onChange={e => setTyped(e.target.value)}
              placeholder={requireTyping}
              autoComplete="off"
              spellCheck={false}
              className="mt-1 block h-9 w-full rounded border border-border bg-base px-2 text-sm text-foreground placeholder:text-muted/60"
            />
          </label>
        )}
        <div className="mt-4 flex justify-end gap-2">
          <button
            ref={cancelRef} type="button" onClick={onCancel}
            className="h-8 rounded border border-border px-3 text-xs text-foreground hover:bg-base"
          >
            取消
          </button>
          <button
            type="button" onClick={onConfirm} disabled={!canConfirm}
            className={`h-8 rounded px-3 text-xs text-white hover:opacity-90 disabled:opacity-50 disabled:hover:opacity-50 ${danger ? 'bg-danger' : 'bg-accent'}`}
          >
            {pending ? '处理中…' : confirmText}
          </button>
        </div>
      </div>
    </div>
  )
}
