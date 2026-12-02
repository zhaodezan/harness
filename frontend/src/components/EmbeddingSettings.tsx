import { useEffect, useState } from 'react';
import { api } from '../api';

type Status = { provider: 'local' | 'remote'; base_url: string; model: string; model_version: string; dimension: number | null; ready: boolean; local_ready: boolean; installing: boolean; error: string; key_configured: boolean };

export function EmbeddingSettings() {
  const [server, setServer] = useState<Status | null>(null);
  const [provider, setProvider] = useState<'local' | 'remote'>('local');
  const [url, setUrl] = useState('');
  const [model, setModel] = useState('');
  const [version, setVersion] = useState('');
  const [key, setKey] = useState('');
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    api<Status>('/embedding', { signal: controller.signal }).then((state) => {
      setServer(state); setProvider(state.provider); setUrl(state.base_url);
      if (state.provider === 'remote') { setModel(state.model); setVersion(state.model_version); }
    }).catch((reason: Error) => { if (!controller.signal.aborted) setError(reason.message); });
    return () => controller.abort();
  }, []);
  useEffect(() => {
    if (!server?.installing) return;
    const timer = window.setInterval(() => void api<Status>('/embedding').then(setServer).catch((reason: Error) => setError(reason.message)), 1500);
    return () => window.clearInterval(timer);
  }, [server?.installing]);
  const run = async (action: 'test' | 'save' | 'install') => {
    setBusy(true); setError(''); setNotice('');
    try {
      const form = { provider, ...(provider === 'remote' ? { base_url: url, model, model_version: version, ...(key ? { api_key: key } : {}), consent } : {}) };
      if (action === 'test') {
        const result = await api<{ dimension: number }>('/embedding/test', { method: 'POST', body: JSON.stringify(form) });
        setNotice(`连接成功 · ${result.dimension} 维`);
      } else {
        const state = await api<Status>(action === 'install' ? '/embedding/local/install' : '/embedding', {
          method: action === 'install' ? 'POST' : 'PATCH', body: JSON.stringify(action === 'install' ? { confirm: true } : form),
        });
        setServer(state); setKey('');
        setNotice(action === 'install' ? '已安排本地模型下载。' : '已保存；不会更改已绑定的知识库。');
      }
    } catch (reason) { setError((reason as Error).message); }
    finally { setBusy(false); }
  };
  return <section className="plugin-list knowledge-embedding-settings">
    <h2>Embedding 设置</h2><p>供新知识库选择，不会更改已绑定的知识库。全文检索始终在本机运行。</p>
    {server && <p>当前：{server.provider === 'local' ? '本地 · Qwen3-Embedding-0.6B' : `远程 · ${server.model}`} · {server.installing ? '下载中' : server.ready ? '可用' : '未就绪'}</p>}
    {error && <p role="alert">{error}</p>}{server?.error && <p role="alert">{server.error}</p>}{notice && <p role="status">{notice}</p>}
    <label>运行方式<select value={provider} onChange={(e) => { setProvider(e.currentTarget.value as 'local' | 'remote'); setConsent(false); }}>
      <option value="local">本地（默认）</option><option value="remote">远程服务</option></select></label>
    {provider === 'remote' ? <>
      <label>Base URL<input type="url" value={url} onChange={(e) => { setUrl(e.target.value); setConsent(false); }} placeholder="https://example.com/v1"/></label>
      <label>模型名<input value={model} onChange={(e) => { setModel(e.target.value); setConsent(false); }}/></label>
      <label>模型版本（选填）<input value={version} onChange={(e) => { setVersion(e.target.value); setConsent(false); }}/></label>
      <label>API Key（选填）<input type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} placeholder={server?.key_configured ? '已配置，留空保留' : ''}/></label>
      <p>连接测试只发送一段测试文字。在知识库中选择并确认此服务后，建索引会发送文档片段，语义和混合检索会发送查询。</p>
      <label className="knowledge-checkbox"><input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)}/>我同意向此服务发送上述数据</label>
      <button type="button" disabled={busy || !model || !url} onClick={() => void run('test')}>测试连接</button>
    </> : <p>本地模型未安装时仍可使用全文检索。首次下载需要联网。</p>}
    <div className="knowledge-actions">
      <button type="button" disabled={busy || (provider === 'remote' && (!consent || !url || !model))} onClick={() => void run('save')}>保存</button>
      {provider === 'local' && !server?.local_ready && <button type="button" disabled={busy || server?.installing}
        onClick={() => { if (window.confirm('从 Hugging Face 下载 Qwen3-Embedding-0.6B 到本机？不会上传知识库文件。')) void run('install'); }}>下载本地模型</button>}
    </div>
  </section>;
}
