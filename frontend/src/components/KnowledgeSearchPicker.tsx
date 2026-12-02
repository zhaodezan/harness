import { availableKnowledgeMode, KNOWLEDGE_MODES } from '../knowledgeSearch';
import type { KnowledgeChoice, KnowledgeMode, KnowledgeSelection } from '../knowledgeSearch';

export function KnowledgeModePicker({ value, onChange, disabled, modes }: {
  value: KnowledgeMode; onChange: (mode: KnowledgeMode) => void; disabled?: boolean; modes?: KnowledgeMode[];
}) {
  return <label className="knowledge-mode-picker"><span>检索方式</span><select value={modes?.includes(value) === false ? 'lexical' : value} disabled={disabled}
    onChange={(event) => onChange(event.currentTarget.value as KnowledgeMode)}>
    {KNOWLEDGE_MODES.filter(([key]) => !modes || modes.includes(key)).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
  </select></label>;
}

export function KnowledgeSearchPicker({ options, value, onChange, disabled }: {
  options: KnowledgeChoice[]; value: KnowledgeSelection; onChange: (value: KnowledgeSelection) => void; disabled?: boolean;
}) {
  const choice = options.find((item) => item.id === value.id);
  const selected = choice?.id ?? '';
  const remote = choice?.remote_embedding === true || (typeof choice?.remote_embedding === 'object' && choice.remote_embedding?.authorized);
  return <div className="knowledge-composer-picker">
    <label><span>知识库</span><select aria-label="当前知识库" disabled={disabled} value={selected}
      onChange={(event) => { const id = event.currentTarget.value; onChange({ id, mode: availableKnowledgeMode(options.find((item) => item.id === id), value.mode) }); }}>
      <option value="">未选择</option>{options.map((choice) => <option value={choice.id} key={choice.id}>{choice.name}</option>)}
    </select></label>
    {selected && <><KnowledgeModePicker modes={choice?.search_modes} disabled={disabled} value={value.mode} onChange={(mode) => onChange({ ...value, mode })}/>
      <span className="knowledge-privacy" title={remote ? '云端聊天模型会收到命中片段；本库的语义和混合检索会向远程 Embedding 服务发送查询。' : '使用云端聊天模型时，命中片段会发给该模型。'}>资料发送说明 ⓘ</span></>}
  </div>;
}
