import gzip
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _tokenizer():
    from tokenizers import Tokenizer

    asset = Path(__file__).with_name('assets') / 'tokenizer.json.gz'
    with gzip.open(asset, 'rt', encoding='utf-8') as source:
        return Tokenizer.from_str(source.read())


def token_offsets(text: str) -> list[tuple[int, int]]:
    encoding = _tokenizer().encode(text, add_special_tokens=False)
    return [(start, end) for start, end in encoding.offsets if start < end]
