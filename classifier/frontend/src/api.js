export async function api(service,path,method='GET',body) {
  const base=service==='b'?import.meta.env.VITE_BOM_URL||'http://127.0.0.1:5001':import.meta.env.VITE_CLASSIFIER_URL||'http://127.0.0.1:5000';
  const response=await fetch(base+path,{method,headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});
  const data=await response.json().catch(()=>({error:'Некорректный ответ сервера'}));
  if(!response.ok) throw Object.assign(new Error(data.error||data.message||'Ошибка '+response.status),{data,status:response.status});
  return data;
}
export const C=(p,m,b)=>api('c',p,m,b);
export const B=(p,m,b)=>api('b',p,m,b);
