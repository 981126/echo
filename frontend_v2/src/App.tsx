import { lazy, Suspense, type ReactNode } from 'react'
import { createHashRouter, RouterProvider, Navigate } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { TooltipProvider } from '@/components/ui/tooltip'
import { Toaster } from '@/components/ui/toaster'
import { AppShell } from '@/components/layout/app-shell'
import { getToken } from '@/lib/token'
import { Skeleton } from '@/components/ui/skeleton'

const LoginPage = lazy(() => import('@/pages/login'))
const PrompterPage = lazy(() => import('@/pages/prompter'))

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { staleTime: 15_000, retry: 1, refetchOnWindowFocus: false }
  }
})

function RequireAuth({ children }: { children: ReactNode }) {
  if (!getToken()) return <Navigate to="/login" replace />
  return <>{children}</>
}

function Page({ children }: { children: ReactNode }) {
  return (
    <Suspense fallback={<Skeleton className="h-40 w-full" />}>{children}</Suspense>
  )
}

const router = createHashRouter([
  {
    path: '/login',
    element: (
      <Page>
        <LoginPage />
      </Page>
    )
  },
  {
    // R-214/R-215：提词器 + 内置录像——**顶层路由，不进 AppShell**（无导航/顶栏，真正全屏）
    path: '/prompter/:draftId',
    element: (
      <RequireAuth>
        <Page>
          <PrompterPage />
        </Page>
      </RequireAuth>
    )
  },
  {
    path: '/',
    // 使用路由自身的按需加载，避免主页面已下载还要等待第二层 Suspense 首次提交。
    hydrateFallbackElement: <Skeleton className="h-40 w-full" />,
    element: (
      <RequireAuth>
        <AppShell />
      </RequireAuth>
    ),
    children: [
      { index: true, element: <Navigate to="/dashboard" replace /> },
      { path: 'topics', lazy: async () => ({ Component: (await import('@/pages/topics')).default }) },
      { path: 'dashboard', lazy: async () => ({ Component: (await import('@/pages/dashboard')).default }) },
      { path: 'videos', lazy: async () => ({ Component: (await import('@/pages/videos')).default }) },
      { path: 'video-review', lazy: async () => ({ Component: (await import('@/pages/video-review')).default }) },
      { path: 'drafts', lazy: async () => ({ Component: (await import('@/pages/drafts')).default }) },
      { path: 'inspiration', lazy: async () => ({ Component: (await import('@/pages/inspiration')).default }) },
      { path: 'benchmark', lazy: async () => ({ Component: (await import('@/pages/benchmark')).default }) },
      { path: 'creators', lazy: async () => ({ Component: (await import('@/pages/creators')).default }) },
      { path: 'persona', lazy: async () => ({ Component: (await import('@/pages/persona')).default }) },
      { path: 'prompts', lazy: async () => ({ Component: (await import('@/pages/prompts')).default }) },
      { path: 'chat', lazy: async () => ({ Component: (await import('@/pages/chat')).default }) },
      { path: '*', element: <Navigate to="/dashboard" replace /> }
    ]
  }
])

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <TooltipProvider delayDuration={200}>
        <RouterProvider router={router} />
        <Toaster />
      </TooltipProvider>
    </QueryClientProvider>
  )
}
