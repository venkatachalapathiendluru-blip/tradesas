import { Outlet } from 'react-router-dom'
import { Sidebar } from './Sidebar'
import { GlobalTopBar } from './GlobalTopBar'
import { MobileNav } from './MobileNav'

export function Layout() {
  return (
    <div className="flex h-screen w-screen overflow-hidden bg-[var(--bg)]">
      <Sidebar />
      <div className="flex flex-col flex-1 min-w-0 overflow-hidden">
        <GlobalTopBar />
        <main className="flex-1 overflow-y-auto">
          <Outlet />
        </main>
        <MobileNav />
      </div>
    </div>
  )
}
