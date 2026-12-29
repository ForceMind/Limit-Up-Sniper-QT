<script setup lang="ts">
/**
 * 「这一页的数据来自公开快照」说明条 —— 未登录时 useSnapshot 从 /api/front/snapshot
 * (401) 回退到 /api/front/public_snapshot, 回退必须说出来(本仓铁律2「静默回退就是撒谎」)。
 *
 * 口径与新闻页那条(NewsView.vue 里 news.fromPublic 的 stub-banner)一致: 说清
 * **哪个接口要登录**、**当前数据实际来自哪个接口**、**这一页因此少了什么**。新闻页那条
 * 是 /api/quant/news 专属措辞, 这里是 snapshot 的, 所以是两条而不是把那条抽出来复用。
 *
 * pageNote 必填, 不给默认值: 三页被公开投影影响的程度不一样(概览还剩真数据, 持仓和
 * 策略一点不剩), 写一句放之四海皆准的话就等于没说 —— 用户会照着它去找页面上没有的东西。
 */
defineProps<{
  /** 这一页在未登录下具体成了什么样, 一句话, 由调用页给 */
  pageNote: string
}>()
</script>

<template>
  <div class="stub-banner">
    <b>未登录</b>
    <span>
      /api/front/snapshot 需要登录(本次返回 401), 当前数据取自公开快照
      /api/front/public_snapshot: 它按字段白名单只给公共数据, 账户 / 持仓 / 跟随策略
      这些用户态字段是空壳(后端标 requires_login)。{{ pageNote }}
    </span>
  </div>
</template>
