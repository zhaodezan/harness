import sys
from contextlib import nullcontext
from types import SimpleNamespace

import numpy as np
import pytest

from backend.app.kb import local_embedding_worker as worker_module


@pytest.mark.parametrize('cuda,mps,xpu,expected', [
    (True, True, True, 'cuda'), (False, True, False, 'mps'),
    (False, False, True, 'xpu'), (False, False, False, 'cpu'),
])
def test_selects_an_accelerator_supported_by_torch(cuda, mps, xpu, expected):
    fake = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: cuda),
                            backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: mps)),
                            xpu=SimpleNamespace(is_available=lambda: xpu))
    assert worker_module.preferred_device(fake) == expected


@pytest.mark.parametrize('failure', [None, 'accelerator unavailable', 'out of memory'])
def test_local_worker_device_and_batch_fallback(tmp_path, monkeypatch, failure):
    calls = []
    fake_torch = SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True), float16='fp16', inference_mode=nullcontext)
    monkeypatch.setitem(sys.modules, 'torch', fake_torch)

    class Batch(dict):
        def to(self, device):
            calls.append(('batch', device, len(self['input_ids'])))
            return self

    class Model:
        config = SimpleNamespace(max_position_embeddings=32)

        def to(self, device):
            calls.append(('model', device))
            self.device = device
            return self

        def eval(self):
            return self

        def __call__(self, *, input_ids, attention_mask, use_cache):
            assert not use_cache
            if self.device == 'cuda' and failure and (failure != 'out of memory' or len(input_ids) > 2):
                raise RuntimeError(failure)
            return SimpleNamespace(last_hidden_state=np.repeat(input_ids, 2, axis=1))

    def load_model(_directory, **options):
        calls.append(('attention', options.get('attn_implementation'), options.get('torch_dtype')))
        return Model()

    def tokenizer(texts, **kwargs):
        return Batch(input_ids=np.array([[int(text)] for text in texts]), attention_mask=None)

    monkeypatch.setitem(sys.modules, 'transformers', SimpleNamespace(
        AutoModel=SimpleNamespace(from_pretrained=load_model),
        AutoTokenizer=SimpleNamespace(from_pretrained=lambda *args, **kwargs: tokenizer)))
    monkeypatch.setattr(worker_module, 'sys', SimpleNamespace(platform='win32'))
    monkeypatch.setattr(worker_module, '_last_token_vectors', lambda _torch, hidden, _mask: hidden.astype('float32'))

    worker = worker_module.LocalEmbeddingWorker(tmp_path)
    assert worker.encode(['1', '2', '3', '4'], 'document').tolist() == [[1., 1.], [2., 2.], [3., 3.], [4., 4.]]
    assert calls[:3] == [('attention', 'eager', 'fp16'), ('model', 'cuda'), ('batch', 'cuda', 4)]
    if failure == 'accelerator unavailable':
        assert calls[3:] == [('attention', 'eager', None), ('model', 'cpu'), ('batch', 'cpu', 4)]
    elif failure == 'out of memory':
        assert calls[3:] == [('batch', 'cuda', 2), ('batch', 'cuda', 2)]
    else:
        assert calls[3:] == []
