import { create } from 'zustand'
import { persist } from 'zustand/middleware'

export type Index = 'NIFTY' | 'SENSEX' | 'BANKNIFTY'
export type Theme = 'dark' | 'light'

interface AppStore {
  index: Index
  theme: Theme
  sidebarOpen: boolean
  setIndex: (i: Index) => void
  setTheme: (t: Theme) => void
  toggleTheme: () => void
  setSidebarOpen: (v: boolean) => void
}

export const useStore = create<AppStore>()(
  persist(
    (set, get) => ({
      index: 'NIFTY',
      theme: 'dark',
      sidebarOpen: true,
      setIndex: (index) => set({ index }),
      setTheme: (theme) => {
        document.documentElement.setAttribute('data-theme', theme)
        set({ theme })
      },
      toggleTheme: () => {
        const next = get().theme === 'dark' ? 'light' : 'dark'
        document.documentElement.setAttribute('data-theme', next)
        set({ theme: next })
      },
      setSidebarOpen: (v) => set({ sidebarOpen: v }),
    }),
    { name: 'ta-store', partialize: (s) => ({ theme: s.theme, index: s.index }) }
  )
)
