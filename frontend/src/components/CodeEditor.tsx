import { useEffect, useState } from 'react'
import { Button, Spin, Empty, Typography, message, theme } from 'antd'
import Editor, { loader } from '@monaco-editor/react'
import * as monaco from 'monaco-editor'
import EditorWorker from 'monaco-editor/editor/editor.worker.js?worker'
import CssWorker from 'monaco-editor/language/css/css.worker.js?worker'
import HtmlWorker from 'monaco-editor/language/html/html.worker.js?worker'
import JsonWorker from 'monaco-editor/language/json/json.worker.js?worker'
import TsWorker from 'monaco-editor/language/typescript/ts.worker.js?worker'
import api from '../api/client'

globalThis.MonacoEnvironment = {
  getWorker(_module, label) {
    if (label === 'json') return new JsonWorker()
    if (['css', 'scss', 'less'].includes(label)) return new CssWorker()
    if (['html', 'handlebars', 'razor'].includes(label)) return new HtmlWorker()
    if (['typescript', 'javascript'].includes(label)) return new TsWorker()
    return new EditorWorker()
  },
}
loader.config({ monaco })

const { Text } = Typography

interface Props {
  projectId: string | null
  filePath: string | null
  revision: number
}

function detectLanguage(path: string): string {
  const ext = path.split('.').pop()?.toLowerCase() || ''
  const map: Record<string, string> = {
    ts: 'typescript',
    tsx: 'typescript',
    js: 'javascript',
    jsx: 'javascript',
    json: 'json',
    py: 'python',
    cpp: 'cpp',
    cc: 'cpp',
    cxx: 'cpp',
    c: 'c',
    h: 'cpp',
    hpp: 'cpp',
    rs: 'rust',
    go: 'go',
    java: 'java',
    kt: 'kotlin',
    md: 'markdown',
    yml: 'yaml',
    yaml: 'yaml',
    dockerfile: 'dockerfile',
    sh: 'shell',
    toml: 'ini',
    ini: 'ini',
    txt: 'plaintext',
  }
  if (path.endsWith('CMakeLists.txt')) return 'cmake'
  if (path.endsWith('Makefile')) return 'makefile'
  if (path.endsWith('Dockerfile')) return 'dockerfile'
  return map[ext] || 'plaintext'
}

export default function CodeEditor({ projectId, filePath, revision }: Props) {
  const [content, setContent] = useState('')
  const [savedContent, setSavedContent] = useState('')
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const { token: themeToken } = theme.useToken()

  useEffect(() => {
    if (!projectId || !filePath) {
      setContent('')
      return
    }
    const request = new AbortController()
    setLoading(true)
    setError('')
    api
      .get(`/agent/projects/${projectId}/file`, { params: { path: filePath }, signal: request.signal })
      .then((res: any) => {
        if (!request.signal.aborted) {
          const loaded = res?.content ?? ''
          setContent(loaded)
          setSavedContent(loaded)
        }
      })
      .catch(() => {
        if (!request.signal.aborted) setError('读取文件失败')
      })
      .finally(() => {
        if (!request.signal.aborted) setLoading(false)
      })
    return () => request.abort()
  }, [projectId, filePath, revision])

  const save = async () => {
    setSaving(true)
    try {
      await api.post('/tools/file/write', { project_id: projectId, path: filePath, content })
      setSavedContent(content)
      message.success('已保存')
    } catch (error) {
      message.error(error instanceof Error ? error.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  if (!projectId || !filePath || error) {
    return (
      <div style={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Empty description={error || '从左侧选择文件查看代码'} />
      </div>
    )
  }

  if (loading) {
    return (
      <div style={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Spin />
      </div>
    )
  }

  return (
    <div style={{ height: '100%', display: 'flex', flexDirection: 'column', background: themeToken.colorBgContainer }}>
      <div
        style={{
          padding: '8px 12px',
          borderBottom: `1px solid ${themeToken.colorBorderSecondary}`,
          background: themeToken.colorFillQuaternary,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
        }}
      >
        <Text code>{filePath}</Text>
        <Button size="small" onClick={save} loading={saving} disabled={content === savedContent}>保存</Button>
      </div>
      <div style={{ flex: 1 }}>
        <Editor
          language={detectLanguage(filePath)}
          value={content}
          onChange={(v) => setContent(v ?? '')}
          options={{
            readOnly: false,
            minimap: { enabled: true },
            fontSize: 13,
            automaticLayout: true,
            tabSize: 2,
            scrollBeyondLastLine: false,
          }}
        />
      </div>
    </div>
  )
}
