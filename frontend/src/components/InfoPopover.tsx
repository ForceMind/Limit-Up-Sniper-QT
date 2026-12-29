/**
 * 通用悬浮/点击说明气泡 — 用于解释页面上不直观的专业术语或数字含义。
 *
 * 定位逻辑复用 WarmupBadge.tsx 已验证过的实现(点击触发/移动端友好、createPortal
 * 绕开父容器 overflow 裁剪、锚点 rect 实时计算、自动避免左右溢出屏幕)。此处额外加了
 * 上下溢出判定(WarmupBadge 内容短不需要, 这里内容长, 小屏幕上不判会顶出视口)。
 */
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { AnimatePresence, motion } from 'framer-motion'
import { Info } from 'lucide-react'

interface Pos { top: number; left: number; openUp: boolean; maxH: number }

export function InfoPopover({
  label,
  title,
  width = 320,
  children,
  triggerClassName = '',
}: {
  label: ReactNode
  title: string
  width?: number
  children: ReactNode
  triggerClassName?: string
}) {
  const [open, setOpen] = useState(false)
  const anchorRef = useRef<HTMLButtonElement>(null)
  const [pos, setPos] = useState<Pos>({ top: 0, left: 0, openUp: false, maxH: 480 })

  useLayoutEffect(() => {
    if (!open || !anchorRef.current) return
    const rect = anchorRef.current.getBoundingClientRect()
    const GAP = 8
    let left = rect.left
    if (left + width > window.innerWidth - 8) left = rect.right - width
    left = Math.max(8, left)
    // 下方空间不够(常见于表头贴着页面顶部)就翻到锚点上方展开
    const spaceBelow = window.innerHeight - rect.bottom
    const openUp = spaceBelow < 240 && rect.top > spaceBelow

    // 气泡"显示不下还不能滑动" —— 原来只写死 min(70vh,480px), 锚点在屏幕中部时气泡
    // 下缘伸出视口, 伸出去的部分既看不到、内部也不认为需要滚动)。收进可用空间后
    // 内容超出必然走内部 overflow-y 滚动。
    const avail = (openUp ? rect.top : spaceBelow) - GAP - 12
    const maxH = Math.max(160, Math.min(480, avail))
    setPos({ top: openUp ? rect.top - GAP : rect.bottom + GAP, left, openUp, maxH })
  }, [open, width])

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [open])

  return (
    <>
      <button
        ref={anchorRef}
        type="button"
        onClick={() => setOpen(o => !o)}
        className={`inline-flex items-center gap-0.5 rounded-full px-1 text-secondary/70 transition-colors hover:bg-border/30 hover:text-foreground ${triggerClassName}`}
        title={title}
      >
        {label}
        <Info className="h-3 w-3" strokeWidth={1.5} />
      </button>

      {createPortal(
        <AnimatePresence>
          {open && (
            <>
              <div className="fixed inset-0 z-[60]" onClick={() => setOpen(false)} />
              <motion.div
                initial={{ opacity: 0, y: pos.openUp ? 4 : -4, scale: 0.96 }}
                animate={{ opacity: 1, y: 0, scale: 1 }}
                exit={{ opacity: 0, y: pos.openUp ? 4 : -4, scale: 0.96 }}
                transition={{ duration: 0.15 }}
                style={{
                  position: 'fixed',
                  left: pos.left,
                  width,
                  maxHeight: pos.maxH,
                  ...(pos.openUp ? { bottom: window.innerHeight - pos.top } : { top: pos.top }),
                }}
                className="z-[70] overflow-y-auto overscroll-contain rounded-btn border border-border bg-surface p-3 text-[11px] leading-relaxed text-secondary shadow-2xl"
                onClick={e => e.stopPropagation()}
              >
                <div className="mb-1.5 font-medium text-foreground">{title}</div>
                {children}
              </motion.div>
            </>
          )}
        </AnimatePresence>,
        document.body,
      )}
    </>
  )
}
