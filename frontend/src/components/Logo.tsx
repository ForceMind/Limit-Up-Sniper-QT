// 涨停狙击手品牌 logo:红色圆角方块 + 白色上升折线(与原产品 favicon 同款)
//
// 概念:
//   - 红色底:涨停 / A股红涨的品牌色 (#DC2626)
//   - 白色折线冲顶 + 端点圆:行情突破、"狙击"涨停的瞬间
interface LogoProps {
  className?: string
  size?: number
  style?: React.CSSProperties
}

export function Logo({ className, size = 32, style }: LogoProps) {
  return (
    <svg
      viewBox="0 0 100 100"
      width={size}
      height={size}
      className={className}
      style={style}
      role="img"
      aria-label="涨停狙击手 Limit-Up Sniper"
    >
      <rect width="100" height="100" rx="20" fill="#DC2626" />
      <path
        d="M20 70 L40 50 L60 60 L80 30"
        stroke="white"
        strokeWidth="8"
        fill="none"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx="80" cy="30" r="6" fill="white" />
    </svg>
  )
}
