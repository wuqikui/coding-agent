import { useEffect, useState } from 'react'
import { Alert, Button, Card, Form, Input, Radio, Select, Space, Spin } from 'antd'
import api from '../api/client'
import type { ConnectionMode } from '../api/client'

interface ConnectionValues {
  mode: ConnectionMode
  model_name?: string
  base_url?: string
  api_key?: string
}

interface ConnectionSettings extends ConnectionValues {
  cloud_allowed: boolean
  api_key_configured: boolean
  presets: { label: string; base_url: string }[]
  error?: string
}

export default function ModelConnection({ onSaved }: { onSaved: () => void }) {
  const [form] = Form.useForm<ConnectionValues>()
  const mode = Form.useWatch('mode', form)
  const baseUrl = Form.useWatch('base_url', form)
  const [settings, setSettings] = useState<ConnectionSettings>()
  const [feedback, setFeedback] = useState<{ kind: 'success' | 'error'; text: string }>()
  const [busy, setBusy] = useState<'test' | 'save'>()
  const [verified, setVerified] = useState(false)

  useEffect(() => {
    let mounted = true
    api.get<unknown, ConnectionSettings>('/admin/model-connection').then((data) => {
      if (!mounted) return
      setSettings(data)
      form.setFieldsValue({ mode: data.mode, model_name: data.model_name, base_url: data.base_url })
    }).catch((error) => {
      if (mounted) setFeedback({ kind: 'error', text: error.message })
    })
    return () => { mounted = false }
  }, [form])

  const submit = async (action: 'test' | 'save') => {
    let values: ConnectionValues
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    setBusy(action)
    setFeedback(undefined)
    const payload = values.mode === 'mock' ? { mode: 'mock' } : {
      ...values, api_key: values.api_key || undefined,
    }
    try {
      if (action === 'test') {
        await api.post('/admin/model-connection/test', payload)
        setVerified(true)
        setFeedback({ kind: 'success', text: '连接测试通过，可以启用。' })
      } else {
        const data = await api.put<unknown, ConnectionSettings>('/admin/model-connection', payload)
        setSettings(data)
        form.setFieldValue('api_key', '')
        setVerified(false)
        setFeedback({ kind: 'success', text: '已启用，下一次任务将使用此连接。' })
        onSaved()
      }
    } catch (error) {
      setVerified(false)
      setFeedback({ kind: 'error', text: error instanceof Error ? error.message : '模型连接操作失败' })
    } finally {
      setBusy(undefined)
    }
  }

  if (!settings) return <Card title="模型连接">{feedback ? <Alert type="error" message={feedback.text} /> : <Spin />}</Card>
  const sameSavedEndpoint = settings.api_key_configured && mode === settings.mode
    && baseUrl?.replace(/\/$/, '') === settings.base_url?.replace(/\/$/, '')
  const selectedPreset = settings.presets.find(({ base_url }) => base_url === baseUrl)

  return (
    <Card title="模型连接" size="small">
      {settings.error && <Alert type="warning" message={settings.error} style={{ marginBottom: 16 }} />}
      <Form form={form} layout="vertical" style={{ maxWidth: 620 }} disabled={!!busy}
        onValuesChange={() => { setVerified(false); setFeedback(undefined) }}>
        <Form.Item name="mode" label="使用方式" rules={[{ required: true }]}>
          <Radio.Group optionType="button" options={[
            { label: '云端模型', value: 'cloud', disabled: !settings.cloud_allowed },
            { label: '内网模型', value: 'lan' },
            { label: '演示模式', value: 'mock' },
          ]} onChange={() => form.setFieldsValue({ base_url: '', model_name: '', api_key: '' })} />
        </Form.Item>
        {!settings.cloud_allowed && (
          <Alert type="info" message="此实例关闭了云端模型。个人部署可在服务端设置 ALLOW_CLOUD_INFERENCE=true。" style={{ marginBottom: 16 }} />
        )}
        {mode === 'cloud' && <>
          <Alert type="info" showIcon message="启用后，任务需求和选用的代码上下文会发给该供应商。测试仅发送一条简短提示。" style={{ marginBottom: 16 }} />
          <Form.Item label="供应商">
            <Select value={selectedPreset?.base_url ?? 'custom'} options={[
              ...settings.presets.map(({ label, base_url }) => ({ label, value: base_url })),
              { label: '自定义 OpenAI 兼容服务', value: 'custom' },
            ]} onChange={(value) => {
              form.setFieldsValue({ base_url: value === 'custom' ? '' : value, model_name: '', api_key: '' })
              setVerified(false)
              setFeedback(undefined)
            }} />
          </Form.Item>
        </>}
        {mode && mode !== 'mock' && <>
          <Form.Item name="base_url" label="Base URL" rules={[{ required: true, message: '填写模型服务地址' }]}>
            <Input placeholder={mode === 'lan' ? 'http://192.168.1.20:8000/v1' : 'https://模型服务地址/v1'} />
          </Form.Item>
          <Form.Item name="model_name" label="模型名或推理接入点 ID" rules={[{ required: true, message: '填写模型名或接入点 ID' }]}>
            <Input />
          </Form.Item>
          <Form.Item name="api_key" label={mode === 'lan' ? 'API Key（选填）' : 'API Key'}
            rules={[{ required: mode === 'cloud' && !sameSavedEndpoint, message: '填写 API Key' }]}>
            <Input.Password autoComplete="new-password" placeholder={sameSavedEndpoint ? '已配置，留空保留' : undefined} />
          </Form.Item>
        </>}
        <Space wrap>
          {mode !== 'mock' && <Button onClick={() => void submit('test')} loading={busy === 'test'}>测试连接</Button>}
          <Button type="primary" onClick={() => void submit('save')} loading={busy === 'save'}
            disabled={(mode !== 'mock' && !verified) || (mode === 'cloud' && !settings.cloud_allowed)}>
            保存并启用
          </Button>
        </Space>
        {feedback && <Alert type={feedback.kind} message={feedback.text} showIcon style={{ marginTop: 12 }} />}
      </Form>
    </Card>
  )
}
