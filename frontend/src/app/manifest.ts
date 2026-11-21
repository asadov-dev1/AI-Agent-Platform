import type { MetadataRoute } from 'next';

export default function manifest(): MetadataRoute.Manifest {
  return {
    id: '/chat',
    name: 'AI Agent Platform',
    short_name: 'AI Agents',
    description: 'Secure multi-agent platform interface',
    start_url: '/chat',
    scope: '/',
    display: 'standalone',
    background_color: '#050303',
    theme_color: '#050303',
    icons: [
      { src: '/icons/icon-192.png', sizes: '192x192', type: 'image/png' },
      { src: '/icons/icon-512.png', sizes: '512x512', type: 'image/png' },
      { src: '/icons/icon-maskable-512.png', sizes: '512x512', type: 'image/png', purpose: 'maskable' },
    ],
    shortcuts: [
      { name: 'New chat', url: '/chat' },
      { name: 'Notifications', url: '/notifications' },
      { name: 'Goals', url: '/goals' },
      { name: 'Workspaces', url: '/workspaces' },
    ],
  };
}
