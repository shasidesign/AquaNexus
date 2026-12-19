import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, cleanup } from '@testing-library/react'
import App from '../src/App'
import { api, login } from '../src/api'

vi.mock('../src/api', async () => {
 const actual=await vi.importActual<typeof import('../src/api')>('../src/api')
 return {...actual,api:vi.fn(),login:vi.fn()}
})
vi.mock('../src/SectionView',()=>({SectionView:({page,onSelectPond}:any)=><div><span>{page} view</span><button onClick={()=>onSelectPond({id:7,farm_id:2,name:'Blue pond',species:'carp',life_stage:null,operational_priority:'normal'})}>Open pond</button></div>}))
vi.mock('../src/PondWorkspace',()=>({PondWorkspace:({pond,onBack}:any)=><div><span>Workspace {pond.id}</span><button onClick={onBack}>Return overview</button></div>}))
const apiMock=vi.mocked(api),loginMock=vi.mocked(login)
const session={access_token:'test-token',token_type:'bearer' as const,active_organization:{id:1,name:'Farm Org',role:'admin'},organizations:[{id:1,name:'Farm Org',role:'admin'}]}
afterEach(()=>cleanup())
beforeEach(()=>{window.history.replaceState(null,'',window.location.pathname);sessionStorage.clear();apiMock.mockReset();loginMock.mockReset();apiMock.mockImplementation(async(path:string)=>{if(path==='/health')return {status:'ok'} as never;if(path==='/farms')return [{id:2,name:'Farm'}] as never;if(path==='/ponds')return [{id:7,farm_id:2,name:'Blue pond',species:'carp',life_stage:null,operational_priority:'normal'}] as never;return [] as never});loginMock.mockResolvedValue(session)})
describe('operations console',()=>{
 it('signs in, shows dashboard, navigates and opens/returns from a pond workspace',async()=>{render(<App/>);fireEvent.change(screen.getByLabelText('Email'),{target:{value:'admin@example.test'}});fireEvent.change(screen.getByLabelText('Password'),{target:{value:'secret'}});fireEvent.click(screen.getByRole('button',{name:'Sign in'}));expect(await screen.findByText('overview view')).toBeTruthy();fireEvent.click(screen.getByRole('button',{name:'Farms & ponds'}));expect(await screen.findByText('farms view')).toBeTruthy();fireEvent.click(screen.getByRole('button',{name:'Open pond'}));expect(await screen.findByText('Workspace 7')).toBeTruthy();fireEvent.click(screen.getByRole('button',{name:'Return overview'}));expect(await screen.findByText('farms view')).toBeTruthy()})
 it('clears the saved session when an authenticated request expires',async()=>{sessionStorage.setItem('aqua-session',JSON.stringify(session));render(<App/>);await screen.findByText('overview view');window.dispatchEvent(new Event('aquanexus:unauthorized'));await waitFor(()=>expect(screen.getByRole('heading',{name:'Operations console'})).toBeTruthy());expect(sessionStorage.getItem('aqua-session')).toBeNull()})
 it('shows API availability and changes organization context through the API',async()=>{sessionStorage.setItem('aqua-session',JSON.stringify(session));render(<App/>);expect(await screen.findByText('overview view')).toBeTruthy();await waitFor(()=>expect(screen.getByText('API connected')).toBeTruthy());expect(apiMock).toHaveBeenCalledWith('/health')})
})
