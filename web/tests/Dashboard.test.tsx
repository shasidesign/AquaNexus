import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { api } from '../src/api'
import { SectionView } from '../src/SectionView'
vi.mock('../src/api',async()=>({...await vi.importActual('../src/api'),api:vi.fn()}))
const apiMock=vi.mocked(api)
afterEach(()=>{cleanup();vi.resetAllMocks()})
describe('live dashboard',()=>{
 it('renders counts and pond health from API responses',async()=>{apiMock.mockImplementation(async(path:string)=>{if(path.includes('/ponds/3/status'))return {pond_id:3,name:'Reed pond',health:'critical',open_alerts:1,latest:{ts:'2026-02-01T00:00:00Z',dissolved_oxygen:1.4},engine:{ready:true}} as never;if(path.startsWith('/alerts'))return [{id:1,pond_id:3,status:'open',kind:'water',severity:'critical',start_ts:'2026-02-01T00:00:00Z'}] as never;if(path==='/health')return {status:'ok'} as never;return [] as never});render(<SectionView page="overview" token="t" role="operator" farms={[{id:1,name:'Farm'}]} ponds={[{id:3,farm_id:1,name:'Reed pond',species:'carp',life_stage:null,operational_priority:'normal'}]} onSelectPond={()=>{}} onRefresh={()=>{}}/>);expect(screen.getByText('PONDS')).toBeTruthy();await waitFor(()=>expect(screen.getByText('critical')).toBeTruthy());expect(screen.getByText('DO 1.4 mg/L')).toBeTruthy();expect(screen.getByText('CRITICAL PONDS').parentElement?.querySelector('strong')?.textContent).toBe('1')})
})
