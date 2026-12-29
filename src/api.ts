type Position = {
  code:string; name?:string; qty:number; available_qty:number; cost_price:number
  last_price:number; market_value:number; pnl:number; pnl_pct:number
}
type Trade = {
  side:string; code:string; name?:string; qty:number; price:number; fee:number; date:string; time?:string
}
type Account = {
  cash:number; total_asset:number; total_pnl:number; total_pnl_pct:number; market_value:number
  positions:Position[]; recent_trades:Trade[]
}
export type Model = { id:string; name:string; status:'candidate'|'running'|'archived' }
export const QK = {paperAccount:['paper','account'], models:['models']}
export function toast(message:string, kind:'success'|'error') {
  const el = document.getElementById('notice')!
  el.className = kind === 'error' ? 'text-bull' : 'text-secondary'
  el.textContent = message
}

async function request<T>(path:string, body?:object, method='POST'):Promise<T> {
  const r = await fetch('/api/' + path, body ? {
    method, headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
  } : {})
  const data = await r.json()
  if (!r.ok) throw new Error(data.reason || '请求失败')
  return data
}
function order(side:string) {
  return (code:string, price:number, qty:number) =>
    request<{status:string;reason?:string}>('paper/'+side,{code,price,qty})
}
export const api = {
  paperAccount:()=>request<Account>('paper/account'),
  paperBuy:order('buy'), paperSell:order('sell'),
  models:async()=>(await request<{models:Model[]}>('models')).models,
  modelsImport:(body:Record<string,unknown>)=>request<{imported:number;skipped:number;failed:number}>('models/import',body),
  remove:(id:string)=>request('models/'+id,{},'DELETE'),
  account:(id:string)=>request<Account>('models/'+id+'/account'),
  status:(id:string,status:Model['status'])=>request<Model>('models/'+id+'/status',{status}),
  evaluate:(id:string)=>request<{signal:string}>('models/'+id+'/evaluate',{code:'000001',price:10})
}
