import { useRef, useState } from 'react';
import { errorMessage, mapsApi, type MapSummary } from './api';

type Props = { map?: MapSummary; onRestored: (map: MapSummary) => void };
export function MapTransfer({ map, onRestored }: Props) {
  const [file, setFile] = useState<File>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const input = useRef<HTMLInputElement>(null);
  const run = async (action: () => Promise<void>) => {
    setPending(true); setError(''); setNotice('');
    try { await action(); } catch (err) { setError(errorMessage(err)); } finally { setPending(false); }
  };
  return <details className="km-card km-transfer"><summary>地图备份与恢复</summary>
    <p className="km-muted">ZIP 含原件、地图结构和链接，请妥善保存。恢复创建新地图，不覆盖现有地图，不使用模型，也不与知识库备份混用。</p>
    {map && <button type="button" disabled={pending} onClick={() => void run(async () => {
      const blob = await mapsApi.backup(map.id);
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url; link.download = `${map.name.replace(/[\\/:*?"<>|]/g, '_')}-知识地图.zip`;
      document.body.appendChild(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setNotice('已开始下载。');
    })}>下载此地图的 ZIP</button>}
    <form className="km-row" onSubmit={event => { event.preventDefault(); if (!file) return; void run(async () => {
      const restored = await mapsApi.restore(file);
      setFile(undefined); if (input.current) input.current.value = ''; onRestored(restored);
    }); }}>
      <label>恢复地图 ZIP <input ref={input} type="file" accept=".zip,application/zip" disabled={pending} onChange={event => setFile(event.target.files?.[0])} /></label>
      <button type="submit" disabled={!file || pending}>恢复为新地图</button>
    </form>
    {pending && <p role="status">正在处理备份…</p>}{notice && <p role="status">{notice}</p>}{error && <p role="alert">{error}</p>}
  </details>;
}
