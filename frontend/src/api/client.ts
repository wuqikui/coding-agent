import axios from 'axios'
import { createParser } from 'eventsource-parser'

const api = axios.create({ baseURL: '/api', timeout: 120000 })

// 请求拦截器：附加 JWT
api.interceptors.request.use((config) => {
  const token = localStorage.getItem('token')
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})

// 响应拦截器：统一错误处理
api.interceptors.response.use(
  (res) => res.data,
  (err) => {
    const msg = err.response?.data?.error || err.message || '请求失败'
    return Promise.reject(new Error(msg))
  },
)

export default api

export type ConnectionMode = 'mock' | 'lan' | 'cloud'

// --- SSE 流式聊天 ---
export interface AgentMeta {
  files?: string[]
  build_log?: string
  build_status?: string
  build_components?: { type: string; path: string; status: string }[]
  fix_rounds?: number
  rounds?: number
  status?: string
}

interface AgentChunk {
  project_id: string
  node: string
  content: string
  meta?: AgentMeta
}

export async function* streamChat(
  messages: { role: string; content: string }[],
  opts: { projectId: string | null; signal: AbortSignal; connectionMode: ConnectionMode },
) {
  const res = await fetch('/api/agent/generate', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${localStorage.getItem('token')}`,
    },
    body: JSON.stringify({ messages, stream: true, project_id: opts.projectId, connection_mode: opts.connectionMode }),
    signal: opts.signal,
  })
  if (!res.ok) {
    const error = await res.json().catch(() => null)
    throw new Error(error?.error || `SSE 连接失败: ${res.status}`)
  }
  if (!res.body) throw new Error('生成响应为空')
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  const events: (AgentChunk | '[DONE]')[] = []
  const parser = createParser((event) => {
    if (event.type === 'event') {
      events.push(event.data === '[DONE]' ? '[DONE]' : JSON.parse(event.data))
    }
  })
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) throw new Error('生成连接提前结束')
      parser.feed(decoder.decode(value, { stream: true }))
      for (const event of events.splice(0)) {
        if (event === '[DONE]') return
        if (event.node === 'error') throw new Error(event.content || '生成失败')
        yield event
      }
    }
  } finally {
    void reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}
