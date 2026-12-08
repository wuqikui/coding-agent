import { create } from 'zustand'
import api, { streamChat } from '../api/client'
import type { AgentMeta, ConnectionMode } from '../api/client'

export interface ChatMessage {
  role: 'user' | 'assistant' | 'system'
  content: string
  meta?: AgentMeta
}

interface ChatState {
  messages: ChatMessage[]
  isStreaming: boolean
  projectId: string | null
  projectRevision: number
  sendMessage: (content: string, generate: boolean, connectionMode: ConnectionMode) => Promise<void>
  stop: () => void
  clear: () => void
}

let abortController: AbortController | null = null

export const useChatStore = create<ChatState>((set, get) => ({
  messages: [],
  isStreaming: false,
  projectId: null,
  projectRevision: 0,
  sendMessage: async (content, generate, connectionMode) => {
    const { messages, projectId, isStreaming } = get()
    if (isStreaming) return
    const request = new AbortController()
    abortController = request
    const conversation: ChatMessage[] = [...messages, { role: 'user', content }]
    let assistantContent = ''
    let assistantMeta: AgentMeta = {}
    set({ messages: [...conversation, { role: 'assistant', content: '' }], isStreaming: true })

    try {
      const input = conversation.map(({ role, content }) => ({ role, content }))
      if (!generate) {
        const response = await api.post<unknown, { choices: { message: { content: string } }[] }>(
          '/gateway/chat', { messages: input, connection_mode: connectionMode }, { signal: request.signal },
        )
        if (abortController === request) {
          set({ messages: [...conversation, { role: 'assistant', content: response.choices[0].message.content }] })
        }
        return
      }
      for await (const chunk of streamChat(input, { projectId, connectionMode, signal: request.signal })) {
        if (abortController !== request) return
        if (chunk.content) assistantContent += (assistantContent ? '\n\n' : '') + chunk.content
        if (chunk.meta) assistantMeta = { ...assistantMeta, ...chunk.meta }
        set((s) => ({
          messages: [...conversation, { role: 'assistant', content: assistantContent, meta: assistantMeta }],
          projectId: chunk.project_id,
          projectRevision: s.projectRevision + (chunk.node === 'writer' || chunk.node === 'finalizer' ? 1 : 0),
        }))
      }
    } catch (error) {
      if (abortController === request) {
        const detail = error instanceof Error ? error.message : '请求失败'
        set({ messages: [...conversation, {
          role: 'assistant', content: [assistantContent, `生成请求失败：${detail}`].filter(Boolean).join('\n\n'),
          meta: { ...assistantMeta, status: 'failed' },
        }] })
      }
    } finally {
      if (abortController === request) {
        abortController = null
        set({ isStreaming: false })
      }
    }
  },
  stop: () => {
    abortController?.abort()
    abortController = null
    set({ isStreaming: false })
  },
  clear: () => {
    get().stop()
    set({ messages: [], projectId: null, projectRevision: 0 })
  },
}))
