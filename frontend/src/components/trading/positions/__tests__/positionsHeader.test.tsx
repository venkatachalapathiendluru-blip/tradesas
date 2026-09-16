import { describe, it, expect } from 'vitest'
import { screen } from '@testing-library/react'
import { renderWithProviders } from '../../../../test/utils'
import { PositionsHeader } from '../PositionsHeader'
import { usePositionStore } from '../../../../store/positionStore'

function setConn(state: 'connecting' | 'open' | 'closed') {
  usePositionStore.getState().setConnState(state)
}

describe('PositionsHeader', () => {
  it('renders F&O title and Positions tab', () => {
    setConn('open')
    renderWithProviders(<PositionsHeader tab="positions" onTabChange={() => {}} onRefresh={() => {}} />)
    expect(screen.getByText('Positions')).toBeInTheDocument()
    expect(screen.getByText('Live Positions')).toBeInTheDocument()
  })

  it('shows Orders tab with correct title when active', () => {
    setConn('open')
    renderWithProviders(<PositionsHeader tab="orders" onTabChange={() => {}} onRefresh={() => {}} />)
    expect(screen.getByText('Order History')).toBeInTheDocument()
  })

  it('calls onTabChange when Orders tab is clicked', () => {
    let called = false
    setConn('open')
    renderWithProviders(<PositionsHeader tab="positions" onTabChange={() => { called = true }} onRefresh={() => {}} />)
    screen.getByText('Orders').click()
    expect(called).toBe(true)
  })

  it('shows Explore link to option_chain', () => {
    setConn('open')
    renderWithProviders(<PositionsHeader tab="positions" onTabChange={() => {}} onRefresh={() => {}} />)
    const link = screen.getByText('Explore').closest('a')
    expect(link?.getAttribute('href')).toBe('/option_chain/')
  })

  it('shows streaming status when conn is open', () => {
    setConn('open')
    renderWithProviders(<PositionsHeader tab="positions" onTabChange={() => {}} onRefresh={() => {}} />)
    expect(screen.getByText('STREAMING')).toBeInTheDocument()
  })
})