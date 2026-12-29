// 对应原 <script>tailwind.config = {...}</script>(Play CDN 运行时配置) 的构建期版本,
// 数值逐字照抄, 不是重新设计。
module.exports = {
  safelist: ['static'],
  content: ["../index.html"],
  theme: {
    extend: {
      fontSize: {
        xs: ['13.5px', '1.55'],
        sm: ['15px', '1.6'],
        base: ['16px', '1.65'],
      },
    },
  },
};
