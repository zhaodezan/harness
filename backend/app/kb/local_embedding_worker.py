import logging
import sys
from threading import Lock

import numpy as np

from backend.app.kb.types import MODEL_ID, MODEL_REVISION

_LOG = logging.getLogger(__name__)


def preferred_device(torch):
    for name, backend in (
        ('cuda', getattr(torch, 'cuda', None)),
        ('mps', getattr(getattr(torch, 'backends', None), 'mps', None)),
        ('xpu', getattr(torch, 'xpu', None)),
    ):
        try:
            if backend is not None and backend.is_available():
                return name
        except RuntimeError:
            _LOG.warning('Could not initialize PyTorch %s capability check', name)
    return 'cpu'


def _last_token_vectors(torch, hidden, mask):
    positions = torch.arange(hidden.shape[1], device=hidden.device).expand_as(mask)
    last = positions.masked_fill(mask == 0, -1).max(1).values
    return hidden[torch.arange(hidden.shape[0], device=hidden.device), last].float().cpu().numpy()


class LocalEmbeddingWorker:
    def __init__(self, directory):
        self.directory = directory
        self.lock = Lock()
        self.loaded = None
        self.device = None
        self.batch_limit = None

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
            if self.device is None:
                self.device = preferred_device(torch)
            if self.device == 'cpu':
                return self._encode(torch, AutoModel, AutoTokenizer, texts, kind)
            try:
                return self._encode_accelerated(torch, AutoModel, AutoTokenizer, texts, kind)
            except (RuntimeError, NotImplementedError):
                _LOG.warning('Local Embedding failed on %s; falling back to CPU', self.device, exc_info=True)
                self.loaded = None
                self.device = 'cpu'
            return self._encode(torch, AutoModel, AutoTokenizer, texts, kind)

    def _encode_accelerated(self, torch, model_factory, tokenizer_factory, texts, kind):
        results = []
        start = 0
        while start < len(texts):
            size = min(self.batch_limit or len(texts), len(texts) - start)
            try:
                result = self._encode(torch, model_factory, tokenizer_factory, texts[start:start + size], kind)
            except RuntimeError as error:
                # Shrinking the batch does not help if the model weights themselves do not fit.
                if self.loaded is None or size == 1 or 'out of memory' not in str(error).lower():
                    raise
                self.batch_limit = max(1, size // 2)
            else:
                results.append(result)
                start += size
        return results[0] if len(results) == 1 else np.concatenate(results, axis=0)

    def _encode(self, torch, model_factory, tokenizer_factory, texts, kind):
        if self.loaded is None:
            tokenizer = tokenizer_factory.from_pretrained(self.directory, local_files_only=True, trust_remote_code=False)
            # Eager attention avoids Windows CPU native crashes and CUDA SDPA workspace pressure.
            options = {'attn_implementation': 'eager'} if sys.platform == 'win32' else {}
            if self.device != 'cpu':
                # 0.6B float32 weights alone exceed the VRAM of many entry GPUs.
                options['torch_dtype'] = torch.float16
            model = model_factory.from_pretrained(self.directory, local_files_only=True, trust_remote_code=False,
                                                  use_safetensors=True, **options).to(self.device).eval()
            self.loaded = (tokenizer, model)
        tokenizer, model = self.loaded
        if kind == 'query':
            texts = ['Instruct: Given a user question, retrieve relevant document passages.\nQuery:' + text for text in texts]
        batch = tokenizer(texts, padding=True, truncation=False, return_tensors='pt')
        if batch['input_ids'].shape[1] > model.config.max_position_embeddings:
            raise ValueError('输入超过 Embedding 模型上限')
        batch = batch.to(self.device)
        with torch.inference_mode():
            hidden = model(**batch, use_cache=False).last_hidden_state
            return _last_token_vectors(torch, hidden, batch['attention_mask'])
