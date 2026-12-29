/**
 * 重置用户登录密码的对话框 —— 替换原来的 `window.prompt()`(与全站视觉不一致,
 * 且浏览器原生输入框挡不住随手输错、也没法在提交后展示"已生成的明文密码"这类
 * 结果反馈)。
 *
 * 与 `ConfirmDialog` 不共用一个组件: 那个是"是/否 + 可选打字确认"的单步交互,
 * 这里是"选模式(随机/自定义) → 提交 → 展示结果"三段式, 逻辑形状不同, 硬塞进
 * 同一个组件的 props 只会把两边都搞复杂。视觉语言(createPortal 到 body、遮罩、
 * Esc/点遮罩/取消三路关闭、焦点管理)照抄 ConfirmDialog, 保持两个弹窗长得一样。
 */
import { useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'

interface Props {
  open: boolean
  username: string
  /** 提交后的结果: generated+password = 随机生成, 展示明文; 否则只提示"已重置"。
   *  null = 还没提交(仍在输入阶段)。 */
  result: { password?: string; generated?: boolean } | null
  pending?: boolean
  onSubmit: (newPassword: string | undefined) => void
  onClose: () => void
}

export function ResetPasswordDialog({ open, ...rest }: Props) {
  if (!open) return null
  return createPortal(<DialogBody {...rest} />, document.body)
}

function DialogBody({
  username, result, pending = false, onSubmit, onClose,
}: Omit<Props, 'open'>) {
  const [mode, setMode] = useState<'random' | 'custom'>('random')
  const [pw, setPw] = useState('')
  const cancelRef = useRef<HTMLButtonElement>(null)
  const titleId = useId()

  useEffect(() => { cancelRef.current?.focus() }, [])
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [onClose])

  const tooShort = mode === 'custom' && pw.length > 0 && pw.length < 6
  const canSubmit = mode === 'random' || pw.length >= 6

  const copy = async (text: string) => {
    try { await navigator.clipboard.writeText(text) } catch { /* 剪贴板不可用时静默, 明文仍在屏幕上可手动复制 */ }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40" onClick={onClose}>
      <div
        role="dialog" aria-modal="true" aria-labelledby={titleId}
        className="w-[calc(100%-2rem)] max-w-sm rounded-card border border-border bg-surface p-4 shadow-2xl"
        onClick={e => e.stopPropagation()}
      >
        <div id={titleId} className="text-sm font-semibold text-foreground">重置「{username}」的登录密码</div>

        {result ? (
          <div className="mt-3">
            {result.generated && result.password ? (
              <>
                <div className="text-xs leading-relaxed text-secondary">
                  已生成随机密码, 该用户此前所有登录会话已吊销。请复制并转交用户
                  (只显示这一次, 关闭后无法再次查看明文):
                </div>
                <div className="mt-2 flex items-center gap-2">
                  <code className="flex-1 rounded border border-border bg-base px-2 py-1.5 text-sm text-foreground">{result.password}</code>
                  <button type="button" onClick={() => copy(result.password!)}
                    className="h-8 shrink-0 rounded border border-border px-2.5 text-xs hover:bg-base">复制</button>
                </div>
              </>
            ) : (
              <div className="text-xs leading-relaxed text-secondary">密码已重置, 该用户此前所有登录会话已吊销。</div>
            )}
            <div className="mt-4 flex justify-end">
              <button type="button" onClick={onClose} className="h-8 rounded bg-accent px-3 text-xs text-white hover:opacity-90">完成</button>
            </div>
          </div>
        ) : (
          <>
            <div className="mt-2 text-xs leading-relaxed text-secondary">
              重置后该用户当前所有登录会话立即吊销, 需用新密码重新登录。
            </div>
            <div className="mt-3 flex gap-1.5">
              <button type="button" onClick={() => setMode('random')}
                className={`h-7 rounded px-2.5 text-xs ${mode === 'random' ? 'bg-accent text-white' : 'border border-border text-secondary hover:bg-base'}`}>
                随机生成(推荐)
              </button>
              <button type="button" onClick={() => setMode('custom')}
                className={`h-7 rounded px-2.5 text-xs ${mode === 'custom' ? 'bg-accent text-white' : 'border border-border text-secondary hover:bg-base'}`}>
                自定义密码
              </button>
            </div>
            {mode === 'custom' && (
              <label className="mt-3 block text-xs text-secondary">
                新密码(至少 6 位)
                <input
                  type="text" value={pw} onChange={e => setPw(e.target.value)}
                  autoComplete="off" spellCheck={false}
                  className="mt-1 block h-9 w-full rounded border border-border bg-base px-2 text-sm text-foreground"
                />
                {tooShort && <span className="mt-1 block text-[11px] text-danger">自定义密码至少 6 位(当前 {pw.length} 位)</span>}
              </label>
            )}
            <div className="mt-4 flex justify-end gap-2">
              <button ref={cancelRef} type="button" onClick={onClose}
                className="h-8 rounded border border-border px-3 text-xs text-foreground hover:bg-base">取消</button>
              <button
                type="button" disabled={!canSubmit || pending}
                onClick={() => onSubmit(mode === 'random' ? undefined : pw)}
                className="h-8 rounded bg-accent px-3 text-xs text-white hover:opacity-90 disabled:opacity-50 disabled:hover:opacity-50">
                {pending ? '处理中…' : '确认重置'}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
