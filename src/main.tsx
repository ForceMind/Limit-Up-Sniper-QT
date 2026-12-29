import {createRoot} from 'react-dom/client'
import {QueryClient,QueryClientProvider,useQuery,useMutation} from '@tanstack/react-query'
import {ManualPaper} from './ManualPaper'
import {api, QK, toast, type Model} from './api'
import './index.css'

const client = new QueryClient({defaultOptions:{queries:{retry:1}}})
const labels = {candidate:'候选',running:'试运行',archived:'已归档'}
function LifecycleActions({m}:{m:Model}) {
  const remove = useMutation({
    mutationFn:()=>api.remove(m.id),
    onSuccess:()=>client.invalidateQueries({queryKey:QK.models}),
    onError:(e:Error)=>toast(e.message,'error')
  })
  const change = useMutation({
    mutationFn:(s:Model['status'])=>api.status(m.id,s),
    onSuccess:()=>client.invalidateQueries({queryKey:QK.models}),
    onError:(e:Error)=>toast(e.message,'error')
  })
  const evaluate = useMutation({
    mutationFn:()=>api.evaluate(m.id),
    onSuccess:r=>{
      client.invalidateQueries({queryKey:['account',m.id]})
      toast(m.name+' · 000001 @ 10 · '+r.signal,'success')
    },
    onError:(e:Error)=>toast(e.message,'error')
  })
  return <fieldset disabled={change.isPending || evaluate.isPending || remove.isPending} className="flex gap-3 text-bull">
    {m.status==='candidate' ? <>
      <button onClick={()=>change.mutate('running')}>开始试运行</button>
      <button onClick={()=>{if(confirm('确认归档？')) change.mutate('archived')}}>归档</button>
    </> : <button onClick={()=>change.mutate('candidate')}>{m.status==='archived'?'重新启用':'停止试运行'}</button>}
    {m.status==='running' && <button onClick={()=>evaluate.mutate()}>验证示例行情</button>}
    {m.status==='archived' && <button onClick={()=>{
      if(confirm('确认删除该模型及其模拟记录？')) remove.mutate()
    }}>删除</button>}
  </fieldset>
}
function ModelAccount({id}:{id:string}) {
  const q=useQuery({queryKey:['account',id],queryFn:()=>api.account(id)})
  return <span className="text-secondary">{q.isPending?'加载中…':q.isError?
    <button onClick={()=>q.refetch()}>账户加载失败，点击重试</button>:
    '模拟资产 '+q.data.total_asset.toFixed(2)+' · 持仓 '+q.data.positions.length+' 只'}</span>
}
function ModelList() {
  const refresh=()=>client.invalidateQueries({queryKey:QK.models})
  const importFile = useMutation({
    mutationFn: (payload: Record<string, unknown>) => api.modelsImport(payload),
    onSuccess: (r) => {
      const skipped = r.skipped ? `,跳过已存在 ${r.skipped} 个` : ''
      const failed = r.failed ? `,失败 ${r.failed} 个` : ''
      toast(`已导入 ${r.imported} 个模型${skipped}${failed}`, r.failed ? 'error' : 'success')
      refresh()
    },
    onError: (e: Error) => toast(e.message, 'error'),
  })
  const pickModelFile = () => {
    const el = document.createElement('input')
    el.type = 'file'
    el.accept = '.json,application/json'
    el.onchange = async () => {
      const f = el.files?.[0]
      if (!f) return
      if (f.size > 65536) return toast('文件超过 64 KiB', 'error')
      try {
        importFile.mutate(JSON.parse(await f.text()))
      } catch {
        toast('文件不是合法的 JSON', 'error')
      }
    }
    el.click()
  }


  const q=useQuery({queryKey:QK.models,queryFn:api.models})
  return <section className="rounded-card border border-border bg-surface p-5 text-sm">
    <h2 className="font-semibold mb-3">模型管理</h2>
    <button disabled={importFile.isPending} onClick={pickModelFile}
      className="rounded border border-border px-3 py-1 mb-3">
      {importFile.isPending ? '导入中…' : '导入模型'}
    </button>
    {q.isPending?'加载中…':q.isError?<button onClick={()=>q.refetch()}>加载失败，点击重试</button>:
      !q.data.length?'还没有模型':q.data.map(m=>
        <div key={m.id} className="flex flex-wrap items-center gap-4">
          <strong>{m.name}</strong><span>{labels[m.status]}</span><ModelAccount id={m.id}/><LifecycleActions m={m}/>
        </div>)}
  </section>
}
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={client}>
    <div className="mx-auto max-w-6xl space-y-4 p-4">
      <h1 className="font-semibold text-lg">QT · 手动模拟盘</h1>
      <p className="text-sm text-secondary">本地演示 · 重启清空记录 · 按最近一次模拟成交价估值</p>
      <div role="status" id="notice"/>
      <ManualPaper/><ModelList/>
    </div>
  </QueryClientProvider>
)
