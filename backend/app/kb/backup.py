import json
import re
import stat
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from backend.app.kb.storage import original_path
from backend.app.knowledge_documents import MAX_UPLOAD_BYTES

MAX_ARCHIVE = 1024 * 1024 * 1024
MAX_MANIFEST = 64 * 1024 * 1024


def create_archive(data_dir, manifest, originals):
    fd = tempfile.NamedTemporaryFile(suffix='.zip', delete=False)
    path = Path(fd.name)
    fd.close()
    try:
        with ZipFile(path, 'w', compression=ZIP_DEFLATED) as archive:
            data = json.dumps(manifest, ensure_ascii=False).encode()
            if len(data) > MAX_MANIFEST:
                raise ValueError('备份清单过大')
            archive.writestr('manifest.json', data)
            total = len(data)
            for row in originals:
                source = original_path(data_dir, row['knowledge_base_id'], row['stored_path'])
                if source and source.is_file():
                    content = source.read_bytes()
                    total += len(content)
                    if len(content) > MAX_UPLOAD_BYTES or total > MAX_ARCHIVE:
                        raise ValueError('知识库备份超过大小限制')
                    archive.writestr(f"originals/{row['id']}", content)
        return path
    except Exception:
        path.unlink(missing_ok=True)
        raise


def read_archive(file):
    try:
        with ZipFile(file) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]
            if len(names) != len(set(names)) or 'manifest.json' not in names or len(names) > 100001:
                raise ValueError('备份包含重复或无效成员')
            if sum(entry.file_size for entry in entries) > MAX_ARCHIVE:
                raise ValueError('备份超过大小限制')
            for entry in entries:
                mode = entry.external_attr >> 16
                if entry.is_dir() or stat.S_IFMT(mode) not in (0, stat.S_IFREG) or entry.flag_bits & 1:
                    raise ValueError('备份包含不支持的成员')
                if entry.filename == 'manifest.json':
                    if entry.file_size > MAX_MANIFEST:
                        raise ValueError('备份清单过大')
                elif not re.fullmatch(r'originals/[0-9a-f]{32}', entry.filename) or entry.file_size > MAX_UPLOAD_BYTES:
                    raise ValueError('备份原件名称或大小无效')
            manifest = json.loads(archive.read('manifest.json'))
            if not isinstance(manifest, dict):
                raise ValueError('备份清单格式无效')
            documents = {row['id'] for row in manifest.get('knowledge_documents', [])}
            originals = {}
            for name in names:
                if name == 'manifest.json':
                    continue
                document_id = name.split('/')[1]
                if document_id not in documents:
                    raise ValueError('备份原件没有对应文档记录')
                originals[document_id] = archive.read(name)
            return manifest, originals
    except (BadZipFile, KeyError, TypeError, RuntimeError, NotImplementedError) as error:
        raise ValueError('备份 ZIP 格式无效') from error
