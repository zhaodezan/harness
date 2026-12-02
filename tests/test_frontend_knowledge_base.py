from pathlib import Path


FRONTEND = Path(__file__).parents[1] / "frontend" / "src"


def test_knowledge_base_page_supports_management_upload_and_debug_search():
    source = (FRONTEND / "pages" / "KnowledgeBasePage.tsx").read_text(encoding="utf-8")
    assert "/knowledge-bases" in source
    assert "FormData" in source
    for extension in (".md", ".txt", ".json", ".csv", ".pdf", ".docx"):
        assert extension in source
    assert "测试搜索" in source
    assert "加入对话" not in source
    assert "发送给模型" not in source
    assert "status" in source and "error" in source


def test_app_exposes_knowledge_base_route_and_separate_sidebar_entry():
    source = (FRONTEND / "App.tsx").read_text(encoding="utf-8")
    assert "KnowledgeBasePage" in source
    assert 'path="/knowledge-bases"' in source
    assert "知识库" in source
    assert "长期记忆" in source


def test_agent_config_loads_and_saves_selected_knowledge_bases():
    source = (FRONTEND / "pages" / "AgentConfigPage.tsx").read_text(encoding="utf-8")
    debug = (FRONTEND / "pages" / "AgentDebugChat.tsx").read_text(encoding="utf-8")
    assert "/knowledge-bases" in source
    assert "selected_knowledge_bases" in source
    assert "知识库" in source
    assert "selected_knowledge_bases" in debug
    assert "搜索知识库" not in debug


def test_first_import_in_real_browser(tmp_path, monkeypatch):
    import os
    import shutil
    import socket
    import subprocess
    import time

    import pytest
    from fastapi.testclient import TestClient

    from backend.app.main import create_app
    from backend.app.routes import knowledge_bases

    original_save = knowledge_bases.save_original
    retry_fixture = b'Retry may save the file even if the response is lost.'
    save_fails_once = True

    def save_upload(data_dir, base_id, name, data):
        nonlocal save_fails_once
        if data == retry_fixture and save_fails_once:
            save_fails_once = False
            raise OSError('Temporary storage failure')
        return original_save(data_dir, base_id, name, data)

    monkeypatch.setattr(knowledge_bases, 'save_original', save_upload)

    pw = pytest.importorskip('playwright.sync_api')
    frontend = FRONTEND.parent
    vite = frontend / 'node_modules' / 'vite' / 'bin' / 'vite.js'
    node = shutil.which('node')
    if not node or not vite.exists():
        pytest.skip('Node and installed frontend dependencies are required')
    edge = Path(os.environ.get('PROGRAMFILES(X86)', r'C:\Program Files (x86)')) / 'Microsoft/Edge/Application/msedge.exe'
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    server = subprocess.Popen([node, str(vite), '--host', '127.0.0.1', '--port', str(port), '--strictPort'],
                              cwd=frontend, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 15
        while True:
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=.2):
                    break
            except OSError:
                if server.poll() is not None or time.monotonic() >= deadline:
                    pytest.fail('Temporary Vite server did not start')
                time.sleep(.1)
        app = create_app(tmp_path / 'h.db', data_dir=tmp_path / 'data')
        with TestClient(app) as client, pw.sync_playwright() as driver:
            try:
                browser = driver.chromium.launch(headless=True, executable_path=str(edge) if edge.exists() else None)
            except pw.Error as error:
                pytest.skip(f'No usable browser for Playwright: {error}')
            try:
                page = browser.new_page(viewport={'width': 580, 'height': 850})
                page.set_default_timeout(6000)
                mutations, pending = [], []
                base = client.post('/api/knowledge-bases', json={'name': 'First import QA'}).json()
                root = f"/api/knowledge-bases/{base['id']}"
                separators = [r'\n', '\n', '\r\n']
                assert client.patch(root + '/settings', json={'separators': separators}).is_success
                drop_next_direct_response = False

                def forward(route, drop_response=False):
                    request = route.request
                    path = '/api/' + request.url.split('/api/', 1)[1]
                    headers = {key: val for key, val in request.headers.items() if key == 'content-type'}
                    response = client.request(request.method, path, headers=headers, content=request.post_data_buffer)
                    if drop_response:
                        assert response.is_success
                        route.abort('connectionreset')
                        return
                    route.fulfill(status=response.status_code, body=response.content,
                                  headers={k: v for k, v in response.headers.items() if k != 'content-length'})

                def api_route(route):
                    nonlocal drop_next_direct_response
                    if route.request.method != 'GET':
                        mutations.append(route.request.url)
                    if route.request.url.endswith('/first-import'):
                        pending.append(route)
                    elif drop_next_direct_response and route.request.method == 'POST' and route.request.url.endswith('/documents'):
                        drop_next_direct_response = False
                        forward(route, drop_response=True)
                    else:
                        forward(route)

                page.route('**/api/**', api_route)
                page.goto(f'http://127.0.0.1:{port}/knowledge-bases')
                picker = page.locator('input[type=file]')
                dialog = page.get_by_role('dialog', name='首次导入')
                pw.expect(picker).to_be_enabled()
                text = b'First sample shows real passages across chunk boundaries. ' * 40
                picker.set_input_files([{'name': 'first.txt', 'mimeType': 'text/plain', 'buffer': text},
                                        {'name': 'next.txt', 'mimeType': 'text/plain', 'buffer': b'This is the second sample.'}])
                pw.expect(dialog).to_be_visible()
                pw.expect(dialog.get_by_label('向量索引', exact=True)).to_have_value('off')
                dialog.get_by_label('重叠 token 数').fill('4')
                dialog.get_by_label('每块 token 上限').fill('16')
                dialog.get_by_role('button', name='预览切分').click()
                pw.expect(dialog.get_by_text('第 1 块', exact=False)).to_be_visible()
                pw.expect(dialog.locator('mark').first).to_be_visible()
                dialog.get_by_label('预览文件').select_option('1')
                pw.expect(dialog.get_by_text('预览已过期')).to_be_visible()
                dialog.get_by_role('button', name='重新预览').click()
                pw.expect(dialog.get_by_text('This is the second sample.', exact=True)).to_be_visible()
                dialog.get_by_label('每块 token 上限').fill('20')
                pw.expect(dialog.get_by_text('预览已过期')).to_be_visible()
                pw.expect(dialog.get_by_text('This is the second sample.', exact=True)).to_have_count(0)
                page.keyboard.press('Escape')
                pw.expect(dialog).not_to_be_visible()
                assert not client.get(root).json()['index_settings_locked']
                assert client.get(root + '/documents').json() == []
                assert all(url.endswith('/chunk-preview') for url in mutations)

                page.locator('.knowledge-upload').dispatch_event('drop', {'dataTransfer': page.evaluate_handle('''() => {
                  const transfer = new DataTransfer();
                  transfer.items.add(new File(['Indexed from drag and drop. '.repeat(65)], 'dropped.txt', {type: 'text/plain'}));
                  transfer.items.add(new File(['Retry may save the file even if the response is lost.'], 'retry.txt', {type: 'text/plain'}));
                  return transfer;
                }''')})
                pw.expect(dialog).to_be_visible()
                dialog.get_by_label('分块策略').select_option('symbols')
                dialog.get_by_label('重叠 token 数').fill('3')
                dialog.get_by_label('每块 token 上限').fill('12')
                confirm = dialog.get_by_role('button', name='确认配置并导入')
                confirm.click()
                pw.expect(dialog.get_by_role('button', name='正在导入…')).to_be_disabled()
                page.keyboard.press('Escape')
                pw.expect(dialog).to_be_visible()
                assert len(pending) == 1
                forward(pending.pop())
                pw.expect(dialog).not_to_be_visible()
                pw.expect(page.get_by_text('已处理 1 / 1 个文件', exact=False)).to_be_visible()
                pw.expect(page.get_by_text('retry.txt', exact=False)).to_be_visible()
                state = client.get(root).json()
                assert state['index_settings_locked']

                drop_next_direct_response = True
                retained = page.get_by_role('region', name='导入异常的文件')
                retry = retained.get_by_role('button', name='重试 retry.txt')
                retry.click()
                pw.expect(retry).to_be_disabled()
                pw.expect(retained.get_by_text('无法确认保存结果', exact=False)).to_be_visible()
                assert sum(doc['filename'] == 'retry.txt' for doc in client.get(root + '/documents').json()) == 1

                assert state['settings']['separators'] == separators
                picker.set_input_files({'name': 'direct.txt', 'mimeType': 'text/plain', 'buffer': b'Another file.'})
                pw.expect(page.get_by_text('direct.txt', exact=True)).to_be_visible()
                pw.expect(dialog).not_to_be_visible()
                assert sum(url.endswith('/first-import') for url in mutations) == 1
                assert mutations[-1].endswith('/documents')

                open_details = page.get_by_role('button', name='查看 dropped.txt 的切分与元数据')
                open_details.click()
                details = page.get_by_role('dialog', name='文件切分与元数据')
                pw.expect(details.get_by_text('dropped.txt', exact=True)).to_be_visible()
                pw.expect(details.get_by_text('提取字符数', exact=True)).to_be_visible()
                pw.expect(details.get_by_role('link', name='打开原件')).to_have_attribute('href', f'{root}/documents/{next(doc["id"] for doc in client.get(root + "/documents").json() if doc["filename"] == "dropped.txt")}/original')
                pw.expect(details.get_by_text('第 1 块', exact=True)).to_be_visible()
                pw.expect(details.get_by_text('第 1 行', exact=True).first).to_be_visible()
                pw.expect(details.locator('mark').first).to_be_visible()
                pw.expect(details.get_by_role('article')).to_have_count(10)
                details.get_by_role('button', name='下一页').click()
                pw.expect(details.get_by_text('第 11 块', exact=True)).to_be_visible()
                pw.expect(details.get_by_role('article').first.locator('mark')).to_be_visible()
                details.get_by_role('button', name='上一页').click()
                pw.expect(details.get_by_text('第 1 块', exact=True)).to_be_visible()
                page.keyboard.press('Escape')
                pw.expect(details).not_to_be_visible()
                pw.expect(open_details).to_be_focused()
                assert mutations[-1].endswith('/documents')

                page.get_by_role('button', name='高级设置').click()
                pw.expect(page.get_by_label('每块 token 上限')).to_be_disabled()
                neighbors = page.get_by_label('每侧相邻块数')
                pw.expect(neighbors).to_be_enabled()
                neighbors.fill('1')
                page.get_by_role('button', name='保存召回设置').click()
                pw.expect(page.get_by_text('召回设置已保存，下一次检索生效')).to_be_visible()
                stored = client.get(root).json()
                assert stored['settings']['neighbor_blocks'] == 1 and stored['settings']['strategy'] == 'symbols'
                assert stored['active_generation'] == state['active_generation']
            finally:
                browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)
