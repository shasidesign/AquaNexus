import { useCallback, useEffect, useState, useSyncExternalStore } from 'react'
import './App.css'
import { api, login as apiLogin, type Session, type Farm, type Pond } from './api'
import { BrandMark, NavIcon } from './NavIcons'
import { PondWorkspace } from './PondWorkspace'
import { SectionView } from './SectionView'

type Page = 'overview'|'farms'|'analytics'|'sensors'|'alerts'|'notifications'|'settings'
function subscribeHash(listener:()=>void){window.addEventListener('hashchange',listener);return()=>window.removeEventListener('hashchange',listener)}
function pageFromHash(hash:string):Page{const id=hash.slice(1).split('/')[0];return ['overview','farms','analytics','sensors','alerts','notifications','settings'].includes(id)?id as Page:'overview'}
function pondFromHash(hash:string):number|null{const match=hash.match(/^#pond\/(\d+)$/);return match?Number(match[1]):null}
const pages: {id:Page;label:string}[]=[
  {id:'overview',label:'Overview'},
  {id:'farms',label:'Farms & ponds'},
  {id:'analytics',label:'Analytics'},
  {id:'sensors',label:'Sensors & devices'},
  {id:'alerts',label:'Alerts'},
  {id:'notifications',label:'Notifications'},
  {id:'settings',label:'Settings'},
]
function restore():Session|null{try{const raw=sessionStorage.getItem('aqua-session');return raw?JSON.parse(raw) as Session:null}catch{return null}}

export default function App(){
  const hash=useSyncExternalStore(subscribeHash,()=>window.location.hash,()=>''),page=pageFromHash(hash),pendingPond=pondFromHash(hash)
  const [session,setSession]=useState<Session|null>(restore)
  const [email,setEmail]=useState('')
  const [password,setPassword]=useState('')
  const [farms,setFarms]=useState<Farm[]>([])
  const [ponds,setPonds]=useState<Pond[]>([])
  const [selected,setSelected]=useState<Pond|null>(null)
  const [returnPage,setReturnPage]=useState<Page>('overview')
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [apiState,setApiState]=useState<'checking'|'online'|'offline'>('checking')
  const [reload,setReload]=useState(0)
  const [orgReadyKey,setOrgReadyKey]=useState<string|null>(null)
  const [orgDataError,setOrgDataError]=useState('')

  const orgRequestKey=session?`${session.access_token}:${session.active_organization?.id??''}`:''
  const orgDataLoading=!!session&&orgReadyKey!==orgRequestKey
  const selectedPond=selected&&selected.id===pendingPond?selected:ponds.find(p=>p.id===pendingPond)??null
  const routeError=pendingPond!==null&&!orgDataLoading&&!orgDataError&&!ponds.some(p=>p.id===pendingPond)?`Pond ${pendingPond} is not available in this organization.`:''

  const logout=useCallback(()=>{
    sessionStorage.removeItem('aqua-session')
    setSession(null)
    setSelected(null)
    setFarms([])
    setPonds([])
    window.location.hash='overview'
  },[])

  const save=(s:Session)=>{sessionStorage.setItem('aqua-session',JSON.stringify(s));setSession(s)}

  useEffect(()=>{
    const expired=()=>logout()
    window.addEventListener('aquanexus:unauthorized',expired)
    return()=>window.removeEventListener('aquanexus:unauthorized',expired)
  },[logout])

  useEffect(()=>{
    let live=true
    api<{status:string}>('/health').then(()=>live&&setApiState('online')).catch(()=>live&&setApiState('offline'))
    return()=>{live=false}
  },[reload,session])

  useEffect(()=>{
    if(!session)return
    let live=true
    const c=new AbortController()
    const key=`${session.access_token}:${session.active_organization?.id??''}`
    Promise.all([
      api<Farm[]>('/farms',session.access_token,{signal:c.signal}),
      api<Pond[]>('/ponds',session.access_token,{signal:c.signal}),
    ]).then(([f,p])=>{
      if(live){setFarms(f);setPonds(p);setOrgDataError('');setOrgReadyKey(key)}
    }).catch(e=>{
      if(live&&!(e instanceof DOMException&&e.name==='AbortError')){setOrgDataError((e as Error).message);setOrgReadyKey(key)}
    })
    return()=>{live=false;c.abort()}
  },[session,reload])

  async function login(e:React.FormEvent){
    e.preventDefault()
    setBusy(true)
    setError('')
    try{
      const s=await apiLogin(email,password)
      setPassword('')
      save(s)
      setError('')
    }catch(e){
      setError((e as Error).message)
    }finally{
      setBusy(false)
    }
  }

  async function switchOrg(id:number){
    if(!session||id===session.active_organization?.id)return
    setBusy(true)
    setError('')
    setSelected(null)
    setFarms([])
    setPonds([])
    window.location.hash='overview'
    try{
      save(await api<Session>(`/auth/select-organization/${id}`,session.access_token,{method:'POST'}))
    }catch(e){
      setError((e as Error).message)
      setFarms([])
      setPonds([])
    }finally{
      setBusy(false)
    }
  }

  if(!session){
    return (
      <main className="login">
        <div className="login-hero">
          <div className="brand"><BrandMark /><span>AQUA</span>NEXUS</div>
          <div className="login-kicker">Aquaculture Intelligence Platform</div>
          <h2>Monitor every pond with precision and clarity.</h2>
          <p>
            Enterprise water-quality monitoring combining real-time telemetry,
            self-calibrating anomaly detection, rolling-origin forecasting, and
            independent critical dissolved-oxygen safety alerts.
          </p>
          <div className="login-features">
            <div className="login-feature">
              <strong>Live Telemetry</strong>
              <span>DO, pH, temperature &amp; TAN</span>
            </div>
            <div className="login-feature">
              <strong>Pond Intelligence</strong>
              <span>1h, 6h &amp; 24h forecasts</span>
            </div>
            <div className="login-feature">
              <strong>Safety First</strong>
              <span>Multi-tenant &amp; audited</span>
            </div>
          </div>
        </div>
        <form onSubmit={login}>
          <div className="brand"><BrandMark /><span>AQUA</span>NEXUS</div>
          <h1>Operations console</h1>
          <p>Sign in with your AquaNexus account.</p>
          <label>
            Email
            <input type="email" autoComplete="username" required value={email} onChange={e=>setEmail(e.target.value)} />
          </label>
          <label>
            Password
            <input type="password" autoComplete="current-password" required value={password} onChange={e=>setPassword(e.target.value)} />
          </label>
          {error&&<div role="alert" className="error">{error}</div>}
          <button disabled={busy}>{busy?'Signing in…':'Sign in'}</button>
        </form>
      </main>
    )
  }

  return (
    <div className="layout" data-section={selectedPond ? 'pond' : page}>
      <aside>
        <div className="brand"><BrandMark /><span>AQUA</span>NEXUS</div>
        <small>OPERATIONS</small>
        <nav aria-label="Main navigation">
          {pages.map(x=>(
            <button
              key={x.id}
              type="button"
              title={x.label}
              aria-label={x.label}
              aria-current={page===x.id&&!selectedPond?'page':undefined}
              className={page===x.id&&!selectedPond?'active':''}
              onClick={()=>{setSelected(null);window.location.hash=x.id}}
            >
              <NavIcon id={x.id} />
              {x.label}
            </button>
          ))}
        </nav>
        <div className="profile">
          <span>{email||'Signed in'}</span>
          <button className="quiet" onClick={logout}>Sign out</button>
        </div>
      </aside>
      <main>
        <header>
          <div className="header-org">
            <small>
              AQUANEXUS / {selectedPond ? `POND · ${selectedPond.name}` : (pages.find(x=>x.id===page)?.label ?? 'OVERVIEW').toUpperCase()}
            </small>
            <select aria-label="Active organization" value={session.active_organization?.id??''} onChange={e=>void switchOrg(Number(e.target.value))}>
              {session.organizations.map(o=><option key={o.id} value={o.id}>{o.name} · {o.role}</option>)}
            </select>
          </div>
          <span className={`live ${apiState}`} role="status">
            <i />
            API {apiState==='online'?'connected':apiState==='offline'?'unavailable':'checking'}
          </span>
          <button className="mobile-logout" onClick={logout}>Sign out</button>
        </header>
        <section>
          {(error||routeError)&&(
            <div className="error" role="alert">
              {error||routeError}
              <button onClick={()=>setReload(x=>x+1)}>Retry</button>
            </div>
          )}
          {busy&&<p className="muted" aria-live="polite">Loading organization…</p>}
          {orgDataLoading?(
            <p className="muted" role="status">Loading farms and ponds...</p>
          ):orgDataError?(
            <div className="error" role="alert">
              Organization data unavailable: {orgDataError}
              <button onClick={()=>setReload(x=>x+1)}>Retry</button>
            </div>
          ):selectedPond?(
            <PondWorkspace
              pond={selectedPond}
              token={session.access_token}
              role={session.active_organization?.role??'operator'}
              onBack={()=>{setSelected(null);window.location.hash=returnPage}}
            />
          ):(
            <SectionView
              key={`${page}-${session.active_organization?.id}`}
              page={page}
              token={session.access_token}
              role={session.active_organization?.role??'operator'}
              farms={farms}
              ponds={ponds}
              onSelectPond={p=>{setReturnPage(page);setSelected(p);window.location.hash=`pond/${p.id}`}}
              onRefresh={()=>setReload(x=>x+1)}
            />
          )}
        </section>
      </main>
    </div>
  )
}
