import { useEffect, useRef, useState } from 'react'

/** 以 CSS 3D 分层展示神经元激活，支持拖拽旋转。 */

interface Graph { layers: [string, number][]; edges: [number, number, number, number, number][] }
interface NeuronFrame { node_act?: Record<string, number[]>; mean_score?: number }

const SLAB_SPACING = 128
const SLAB_W = 208
const SLAB_H = 128

export function Neural3DStack({ graph, frame }: {
  graph: Graph; frame: NeuronFrame | undefined
}) {
  const [rot, setRot] = useState({ x: -16, y: -26 })
  const [dragging, setDragging] = useState(false)
  const dragRef = useRef<{ startX: number; startY: number; rot: { x: number; y: number } } | null>(null)
  const autoRef = useRef(true)

  // setPulse 会带着整个 LiveMarketScorePanel(含100行表格+3个echarts实例)一起
  // 60fps 重渲染。挪进这个组件自己内部, 每帧重渲染的范围缩小到只有这个立体图,
  // 与下方自转用同一个 rAF 循环(省一个独立的定时器)。
  const [pulse, setPulse] = useState(0)

  // 松手后自动缓慢转动, 制造持续的空间感(与"呼吸"是两回事: 呼吸是数值在动,
  // 自转是让人感知到这是一个可以绕着看的立体物, 不是一张贴图)
  useEffect(() => {
    let raf = 0
    const t0 = performance.now()
    const tick = (now: number) => {
      if (autoRef.current && !dragRef.current) {
        setRot(r => ({ x: r.x, y: r.y + 0.06 }))
      }
      setPulse(((now - t0) % 2600) / 2600)
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [])

  const onPointerDown = (e: React.PointerEvent) => {
    (e.target as HTMLElement).setPointerCapture(e.pointerId)
    autoRef.current = false
    setDragging(true)
    dragRef.current = { startX: e.clientX, startY: e.clientY, rot: { ...rot } }
  }
  const onPointerMove = (e: React.PointerEvent) => {
    const d = dragRef.current
    if (!d) return
    setRot({
      x: Math.max(-60, Math.min(60, d.rot.x - (e.clientY - d.startY) * 0.35)),
      y: d.rot.y + (e.clientX - d.startX) * 0.35,
    })
  }
  const endDrag = () => {
    dragRef.current = null
    autoRef.current = true
    setDragging(false)
  }

  const n = graph.layers.length
  return (
    <div
      className="relative select-none touch-none"
      style={{ height: 260, perspective: 1300 }}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={endDrag}
      onPointerLeave={endDrag}
    >
      <div
        className="absolute inset-0"
        style={{
          transformStyle: 'preserve-3d',
          transform: `translate(-50%, -50%) rotateX(${rot.x}deg) rotateY(${rot.y}deg)`,
          left: '50%', top: '50%', width: 0, height: 0,
          transition: dragging ? 'none' : 'transform 60ms linear',
        }}
      >
        {graph.layers.map(([name, count], i) => {
          const z = (i - (n - 1) / 2) * SLAB_SPACING
          const depthFade = 1 - Math.abs(i - (n - 1) / 2) / n * 0.35
          const label = (
            <div
              className="absolute -top-5 left-0 right-0 text-center text-[10px] font-medium"
              style={{ color: 'hsl(var(--fg-secondary))' }}
            >
              {name}
            </div>
          )
          // 输出层只有1个神经元, 不能套"网格铺满整块板"那套(1x1网格=整块实心, 离

          // 真实bug)。改成一个居中的发光球, 大小与其它层的单元格一个量级。
          if (name === 'out') {
            const glow = 0.55 + 0.35 * Math.sin(pulse * Math.PI * 2 + i)
            return (
              <div
                key={name}
                className="absolute rounded-full"
                style={{
                  width: 22, height: 22, left: -11, top: -11,
                  transform: `translateZ(${z}px)`,
                  background: `hsl(var(--accent) / ${0.7 + glow * 0.3})`,
                  boxShadow: `0 0 ${8 + glow * 10}px hsl(var(--accent) / ${0.6 + glow * 0.4})`,
                  opacity: depthFade,
                }}
              >
                {label}
              </div>
            )
          }
          const acts = frame?.node_act?.[name] ?? []
          const maxA = Math.max(...acts, 1e-6)
          const cols = 2 ** Math.ceil(Math.log2(Math.sqrt(Math.max(1, count))))
          const rows = Math.ceil(count / cols)
          return (
            <div
              key={name}
              className="absolute rounded-lg"
              style={{
                width: SLAB_W, height: SLAB_H,
                left: -SLAB_W / 2, top: -SLAB_H / 2,
                transform: `translateZ(${z}px)`,
                transformStyle: 'preserve-3d',
                background: 'hsl(var(--surface) / 0.72)',
                border: '1px solid hsl(var(--border) / 0.9)',
                boxShadow: '0 1px 0 hsl(var(--border) / 0.4) inset',
                backdropFilter: 'blur(2px)',
                opacity: depthFade,
              }}
            >
              {label}
              <div
                className="w-full h-full grid gap-[2px] p-2"
                style={{ gridTemplateColumns: `repeat(${cols}, 1fr)` }}
              >
                {Array.from({ length: cols * rows }, (_, idx) => {
                  if (idx >= count) return <div key={idx} />
                  const a = (acts[idx] ?? 0) / maxA
                  const breathe = 0.65 + 0.35 * Math.sin(pulse * Math.PI * 2 + idx * 0.55 + i)
                  const glow = a * breathe
                  return (
                    <div
                      key={idx}
                      className="rounded-[2px]"
                      style={{
                        background: `hsl(var(--accent) / ${0.08 + glow * 0.75})`,
                        boxShadow: glow > 0.45
                          ? `0 0 ${3 + glow * 5}px hsl(var(--accent) / ${0.5 + glow * 0.4})`
                          : 'none',
                      }}
                    />
                  )
                })}
              </div>
            </div>
          )
        })}
      </div>
      <div
        className="absolute bottom-1 right-1 text-[10px] px-1.5 py-0.5 rounded"
        style={{ color: 'hsl(var(--fg-muted))' }}
      >
        拖拽旋转 · 松手自转
      </div>
    </div>
  )
}
