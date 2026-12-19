import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { AlertsPage } from '../src/SectionView'
vi.mock('../src/api',async()=>({...await vi.importActual('../src/api'),api:vi.fn()}))
afterEach(()=>{cleanup();vi.resetAllMocks()})
describe('alert loading and empty states',()=>{
 it('displays an empty state and status filter',()=>{render(<AlertsPage alerts={[]} loading={false} error="" token="t" ponds={[]} admin={false} refresh={()=>{}}/>);expect(screen.getByText('No alerts match this filter.')).toBeTruthy();fireEvent.change(screen.getByLabelText('Show'),{target:{value:'resolved'}})})
 it('displays API errors accessibly',()=>{render(<AlertsPage alerts={[]} loading={false} error="Not authorized" token="t" ponds={[]} admin={false} refresh={()=>{}}/>);expect(screen.getByRole('alert').textContent).toContain('Not authorized')})
 it('shows an accessible loading state',()=>{render(<AlertsPage alerts={[]} loading token="t" ponds={[]} admin={false} refresh={()=>{}}/>);expect(screen.getByText('Loading alerts...')).toBeTruthy()})
})
