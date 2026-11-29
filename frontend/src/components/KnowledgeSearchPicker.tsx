import { KNOWLEDGE_MODES } from '../knowledgeSearch';
import type { KnowledgeChoice, KnowledgeMode, KnowledgeSelection } from '../knowledgeSearch';

export function KnowledgeModePicker({ value, onChange, disabled }: {
  value: KnowledgeMode; onChange: (mode: KnowledgeMode) => void; disabled?: boolean;
}) {
  return <label className="knowledge-mode-picker"><span>检索方式</span><select value={value} disabled={disabled}
    onChange={(event) => onChange(event.currentTarget.value as KnowledgeMode)}>
    {KNOWLEDGE_MODES.map(([key, label]) => <option key={key} value={key}>{label}</option>)}
  </select></label>;
}

export function KnowledgeSearchPicker({ options, value, onChange, disabled }: {
  options: KnowledgeChoice[]; value: KnowledgeSelection; onChange: (value: KnowledgeSelection) => void; disabled?: boolean;
}) {
  const selected = options.some((item) => item.id === value.id) ? value.id : '';
  return <div className="knowledge-composer-picker">
    <label><span>知识库</span><select aria-label="当前知识库" disabled={disabled} value={selected}
      onChange={(event) => onChange({ ...value, id: event.currentTarget.value })}>
      <option value="">未选择</option>{options.map((choice) => <option value={choice.id} key={choice.id}>{choice.name}</option>)}
    </select></label>
    {selected && <><KnowledgeModePicker disabled={disabled} value={value.mode} onChange={(mode) => onChange({ ...value, mode })}/>
      <span className="knowledge-privacy" title="使用云端聊天模型时，命中片段会发给该模型；远程 Embedding 的语义和混合检索还会将查询发给 Embedding 服务。">资料发送说明 ⓘ</span></>}
  </div>;
}
