from threading import Lock

from backend.app.kb.types import MODEL_ID, MODEL_REVISION


class LocalEmbeddingWorker:
    def __init__(self, directory):
        self.directory = directory
        self.lock = Lock()
        self.loaded = None

    def install(self):
        from huggingface_hub import snapshot_download
        from transformers import AutoModel  # Verify optional runtime is present before downloading.
        import torch

        with self.lock:
            snapshot_download(repo_id=MODEL_ID, revision=MODEL_REVISION, local_dir=self.directory,
                              allow_patterns=['config.json', 'tokenizer*', 'vocab.json', 'merges.txt', '*.safetensors'])
            (self.directory / '.ready').write_text(MODEL_REVISION, encoding='ascii')

    @property
    def ready(self):
        try:
            return (self.directory / '.ready').read_text(encoding='ascii') == MODEL_REVISION
        except OSError:
            return False

    def encode(self, texts, kind):
        import torch
        from transformers import AutoModel, AutoTokenizer

        with self.lock:
            if self.loaded is None:
                tokenizer = AutoTokenizer.from_pretrained(self.directory, local_files_only=True, trust_remote_code=False)
                model = AutoModel.from_pretrained(self.directory, local_files_only=True, trust_remote_code=False,
                                                  use_safetensors=True).eval()
                self.loaded = (tokenizer, model)
            tokenizer, model = self.loaded
            if kind == 'query':
                texts = ['Instruct: Given a user question, retrieve relevant document passages.\nQuery:' + text for text in texts]
            batch = tokenizer(texts, padding=True, truncation=False, return_tensors='pt')
            if batch['input_ids'].shape[1] > model.config.max_position_embeddings:
                raise ValueError('输入超过 Embedding 模型上限')
            with torch.inference_mode():
                hidden = model(**batch).last_hidden_state
                positions = torch.arange(hidden.shape[1], device=hidden.device).expand_as(batch['attention_mask'])
                last = positions.masked_fill(batch['attention_mask'] == 0, -1).max(1).values
                return hidden[torch.arange(hidden.shape[0], device=hidden.device), last].float().cpu().numpy()
