import { lazy, Suspense, useState, useRef, useEffect } from 'react'
import { Link } from 'react-router-dom'
import {
  Layout,
  Input,
  Button,
  Space,
  Spin,
  Tooltip,
  Empty,
  Tag,
  theme,
} from 'antd'
import {
  SendOutlined,
  StopOutlined,
  ClearOutlined,
  CodeOutlined,
  DesktopOutlined,
  AppstoreOutlined,
} from '@ant-design/icons'
import { useChatStore } from '../store/chat'
import { useAuthStore } from '../store/auth'
import FileTree from '../components/FileTree'
import Terminal from '../components/Terminal'
import TaskBoard from '../components/TaskBoard'
import api from '../api/client'
import type { ConnectionMode } from '../api/client'

const { Sider, Content } = Layout
const CodeEditor = lazy(() => import('../components/CodeEditor'))

type RightPanel = 'editor' | 'terminal' | 'tasks'
type ActiveConnection = { mode: ConnectionMode; model_name: string; host?: string; configured: boolean; error?: string }
const modeNames = { cloud: '云端模型', lan: '内网模型', mock: '演示模式' }

export default function Chat() {
  const { messages, isStreaming, projectId, projectRevision, sendMessage, stop, clear } = useChatStore()
  const user = useAuthStore((s) => s.user)
  const canShell = user?.role === 'admin' || user?.role === 'dev'

  const [input, setInput] = useState('')
  const [connection, setConnection] = useState<ActiveConnection>()
  const [connectionError, setConnectionError] = useState('')
  const [selectedFile, setSelectedFile] = useState<string | null>(null)
  const [rightPanel, setRightPanel] = useState<RightPanel>('editor')
  const latest = messages[messages.length - 1]
  const terminalOutput = latest?.meta?.build_log ?? ''
  const endRef = useRef<HTMLDivElement>(null)
  const { token: themeToken } = theme.useToken()

  useEffect(() => {
    setSelectedFile(null)
  }, [projectId])

  useEffect(() => {
    const request = new AbortController()
    api.get<unknown, ActiveConnection>('/gateway/connection', { signal: request.signal }).then((data) => {
      if (!request.signal.aborted) {
        setConnection(data)
        setConnectionError(data.error || '')
      }
    }).catch(() => {
      if (!request.signal.aborted) {
        setConnection(undefined)
        setConnectionError('暂时无法读取模型连接，刷新页面后重试。')
      }
    })
    return () => request.abort()
  }, [isStreaming])

  // 自动滚动到底
  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages])

  const onSend = () => {
    const text = input.trim()
    if (!user || !text || isStreaming || !connection?.configured) return
    setInput('')
    void sendMessage(text, canShell, connection.mode)
  }

  const sidebar = (
    <Sider width={240} style={{ background: themeToken.colorBgContainer, overflow: 'auto' }}>
      <FileTree projectId={projectId} revision={projectRevision} onSelectFile={setSelectedFile} />
    </Sider>
  )

  const rightPanelContent = (
    <div style={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      <div
        style={{
          display: 'flex',
          gap: 8,
          padding: '6px 12px',
          borderBottom: `1px solid ${themeToken.colorBorderSecondary}`,
          background: themeToken.colorFillQuaternary,
        }}
      >
        <Tooltip title="代码">
          <Button
            size="small"
            type={rightPanel === 'editor' ? 'primary' : 'text'}
            icon={<CodeOutlined />}
            onClick={() => setRightPanel('editor')}
          />
        </Tooltip>
        {canShell && (
          <Tooltip title="终端回放">
            <Button
              size="small"
              type={rightPanel === 'terminal' ? 'primary' : 'text'}
              icon={<DesktopOutlined />}
              onClick={() => setRightPanel('terminal')}
            />
          </Tooltip>
        )}
        <Tooltip title="任务看板">
          <Button
            size="small"
            type={rightPanel === 'tasks' ? 'primary' : 'text'}
            icon={<AppstoreOutlined />}
            onClick={() => setRightPanel('tasks')}
          />
        </Tooltip>
      </div>
      <div style={{ flex: 1, overflow: 'hidden' }}>
        {rightPanel === 'editor' && (
          projectId && selectedFile ? (
            <Suspense fallback={<Spin />}>
              <CodeEditor key={JSON.stringify([projectId, selectedFile, projectRevision])}
                projectId={projectId} filePath={selectedFile} revision={projectRevision} />
            </Suspense>
          ) : <Empty description="从左侧选择文件查看代码" />
        )}
        {rightPanel === 'terminal' && canShell && (
          <Terminal projectId={projectId} output={terminalOutput} />
        )}
        {rightPanel === 'tasks' && (
          <TaskBoard messages={messages} projectId={projectId} isStreaming={isStreaming} />
        )}
        {rightPanel === 'terminal' && !canShell && (
          <div style={{ padding: 24, textAlign: 'center' }}>
            <Empty description="readonly 角色无终端权限" />
          </div>
        )}
      </div>
    </div>
  )

  return (
    <Layout style={{ height: 'calc(100vh - 64px)' }}>
      {sidebar}
      <Content style={{ display: 'flex', flexDirection: 'column', padding: 0, background: themeToken.colorBgLayout }}>
        <div
          style={{
            flex: 1,
            display: 'flex',
            flexDirection: 'column',
            minWidth: 0,
          }}
        >
          <Space wrap style={{ padding: '8px 16px' }}>
            {connection ? <Tag color={connection.mode === 'cloud' ? 'blue' : 'default'}>
              {modeNames[connection.mode]}{connection.mode === 'mock' ? '' : ` · ${connection.model_name}`}
            </Tag> : '正在读取模型连接'}
            {connectionError || (connection?.mode === 'cloud'
              ? `任务需求和相关代码上下文会发送至 ${connection.host || '模型供应商'}。` : '')}
            {user?.role === 'admin' && <Link to="/admin?tab=model">配置模型</Link>}
          </Space>
          {/* 消息列表 */}
          <div style={{ flex: 1, overflow: 'auto', padding: 16 }}>
            {messages.length === 0 ? (
              <Empty
                style={{ marginTop: 80 }}
                description={canShell ? '提交自然语言需求开始生成项目' : '输入问题开始对话'}
                image={Empty.PRESENTED_IMAGE_SIMPLE}
              />
            ) : (
              messages.map((m, i) => (
                <div
                  key={i}
                  style={{
                    marginBottom: 16,
                    display: 'flex',
                    justifyContent: m.role === 'user' ? 'flex-end' : 'flex-start',
                  }}
                >
                  <div
                    style={{
                      maxWidth: '80%',
                      padding: '8px 12px',
                      borderRadius: 8,
                      background:
                        m.role === 'user'
                          ? themeToken.colorPrimary
                          : themeToken.colorBgContainer,
                      color: m.role === 'user' ? '#fff' : themeToken.colorText,
                      border: `1px solid ${themeToken.colorBorderSecondary}`,
                      whiteSpace: 'pre-wrap',
                      wordBreak: 'break-word',
                    }}
                  >
                    <div style={{ whiteSpace: 'pre-wrap' }}>{m.content}</div>
                    {m.meta?.fix_rounds !== undefined && (
                      <div style={{ marginTop: 8 }}>
                        <Tag color="orange">修复 {m.meta.fix_rounds} 轮</Tag>
                      </div>
                    )}
                  </div>
                </div>
              ))
            )}
            <div ref={endRef} />
          </div>

          {/* 输入框 */}
          <div
            style={{
              borderTop: `1px solid ${themeToken.colorBorderSecondary}`,
              padding: 12,
              background: themeToken.colorBgContainer,
            }}
          >
            <Space.Compact style={{ width: '100%' }}>
              <Input
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onPressEnter={onSend}
                placeholder={canShell ? '描述要生成或修改的项目' : '输入问题'}
                disabled={isStreaming || !user || !connection?.configured}
                size="large"
              />
              {isStreaming ? (
                <Button danger size="large" icon={<StopOutlined />} onClick={stop}>
                  停止
                </Button>
              ) : (
                <Button type="primary" size="large" disabled={!user || !input.trim() || !connection?.configured} icon={<SendOutlined />} onClick={onSend}>
                  发送
                </Button>
              )}
              <Tooltip title="清空">
                <Button size="large" icon={<ClearOutlined />} onClick={clear} />
              </Tooltip>
            </Space.Compact>
          </div>
        </div>
        <div style={{ width: '55%', height: '100%', borderLeft: `1px solid ${themeToken.colorBorderSecondary}` }}>
          {rightPanelContent}
        </div>
      </Content>
    </Layout>
  )
}
