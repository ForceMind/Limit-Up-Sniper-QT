import { cn } from '@/lib/cn'

interface Props {
  title: string
  subtitle?: string
  /** 标题右侧、subtitle 之前的额外节点(如状态徽标) */
  titleExtra?: React.ReactNode
  right?: React.ReactNode
  className?: string
}

export function PageHeader({ title, subtitle, titleExtra, right, className }: Props) {
  return (
    <header
      className={cn(

        // 手机上标题和右侧按钮群互相挤压 —— 按钮被压到内容宽度以下, 文字戳出按钮外。
        // 允许换行后, 窄屏时 right 整块落到第二行, 桌面(放得下时)行为不变。
        'px-5 pt-3 pb-2 border-b border-border flex flex-wrap items-center justify-between gap-x-4 gap-y-2',
        className,
      )}
    >
      {/* 标题永远单行(手机端 a): 长 subtitle 曾把「量化模型」挤成两行;
          <768px 时 subtitle 整行落到第二行并截断, 桌面不换行、放不下时截断。 */}
      <div className="flex min-w-0 items-center gap-2 max-md:flex-wrap">
        <h1 className="shrink-0 whitespace-nowrap text-lg font-semibold tracking-tight">{title}</h1>
        {titleExtra}
        {subtitle && <span className="min-w-0 truncate text-xs text-muted max-md:basis-full">{subtitle}</span>}
      </div>
      {right}
    </header>
  )
}
