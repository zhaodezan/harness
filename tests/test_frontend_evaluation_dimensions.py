import os
from pathlib import Path
import shutil
import socket
import subprocess
import time

import pytest


@pytest.fixture
def vite_url():
    frontend = Path(__file__).resolve().parents[1] / 'frontend'
    vite = frontend / 'node_modules' / 'vite' / 'bin' / 'vite.js'
    node = shutil.which('node')
    if not node or not vite.is_file():
        pytest.skip('Node and frontend dependencies are required')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    with subprocess.Popen([node, str(vite), '--host', '127.0.0.1', '--port', str(port), '--strictPort'],
                          cwd=frontend, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as server:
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
            yield f'http://127.0.0.1:{port}'
        finally:
            server.terminate()


def test_dimension_editor_returns_to_filtered_list(vite_url):
    pw = pytest.importorskip('playwright.sync_api')
    edge = Path(os.environ.get('PROGRAMFILES(X86)', r'C:\Program Files (x86)')) / 'Microsoft/Edge/Application/msedge.exe'
    dimension = {'id': 'd1', 'name': '准确性', 'scenario_type': '产品问答', 'description': '衡量正确性', 'prompt': '5 分：正确'}
    other = {**dimension, 'id': 'd2', 'name': '及时性', 'scenario_type': '售后'}
    save_requests = []

    def mock_api(route):
        request = route.request
        path = request.url.split('/api/', 1)[1].split('?', 1)[0]
        if path == 'evaluations/dimensions':
            route.fulfill(json=[dimension, other])
        elif path == 'evaluations/dimensions/d1' and request.method == 'PUT':
            save_requests.append(request.post_data_json)
            if len(save_requests) == 1:
                route.fulfill(status=503, json={'detail': '暂时无法保存'})
            else:
                route.fulfill(json={**request.post_data_json, 'id': 'd1'})
        else:
            route.fulfill(json=[])

    with pw.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(executable_path=str(edge) if edge.is_file() else None)
        except pw.Error as error:
            pytest.skip(f'No usable browser for Playwright: {error}')
        try:
            page = browser.new_page(viewport={'width': 600, 'height': 600})
            page.route('**/api/**', mock_api)
            page.goto(vite_url + '/evaluations')
            page.get_by_role('button', name='测评维度管理', exact=True).click()
            scenario = page.get_by_label('按场景类型筛选')
            scenario.select_option('产品问答')
            edit = page.get_by_role('button', name='编辑', exact=True)
            edit.click()
            dialog = page.get_by_role('dialog', name='编辑维度')
            pw.expect(dialog).to_be_visible(timeout=3000)
            back = dialog.get_by_role('button', name='返回列表')
            pw.expect(back).to_be_in_viewport()
            dialog.get_by_role('textbox', name='维度名称').fill('未保存的改名')
            page.keyboard.press('Escape')
            pw.expect(dialog).to_be_hidden()
            pw.expect(edit).to_be_focused()
            pw.expect(scenario).to_have_value('产品问答')
            pw.expect(page.get_by_role('rowheader', name='准确性')).to_be_visible()
            assert save_requests == []

            edit.click()
            back.click()
            pw.expect(dialog).to_be_hidden()

            edit.click()
            dialog.get_by_role('textbox', name='维度名称').fill('准确性新版')
            save = dialog.get_by_role('button', name='保存维度')
            save.click()
            pw.expect(dialog.get_by_role('alert')).to_have_text('暂时无法保存')
            pw.expect(dialog.get_by_role('textbox', name='维度名称')).to_have_value('准确性新版')
            save.click()
            pw.expect(dialog).to_be_hidden()
            pw.expect(page.get_by_role('rowheader', name='准确性新版')).to_be_visible()
            pw.expect(edit).to_be_focused()
            pw.expect(scenario).to_have_value('产品问答')
        finally:
            browser.close()


def test_can_scroll_to_new_dimension_at_end_of_long_list(vite_url):
    pw = pytest.importorskip('playwright.sync_api')
    edge = Path(os.environ.get('PROGRAMFILES(X86)', r'C:\Program Files (x86)')) / 'Microsoft/Edge/Application/msedge.exe'
    fields = {'scenario_type': '产品问答', 'description': '衡量正确性', 'prompt': '5 分：正确'}
    dimensions = [{**fields, 'id': str(i), 'name': f'维度 {i}'} for i in range(1, 31)]

    def mock_api(route):
        if route.request.method == 'POST':
            dimensions.append({**route.request.post_data_json, 'id': 'new'})
            route.fulfill(status=201, json=dimensions[-1])
        else:
            route.fulfill(json=dimensions)

    with pw.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(executable_path=str(edge) if edge.is_file() else None)
        except pw.Error as error:
            pytest.skip(f'No usable browser for Playwright: {error}')
        try:
            page = browser.new_page(viewport={'width': 600, 'height': 600})
            page.route('**/api/evaluations/dimensions', mock_api)
            page.goto(vite_url + '/evaluations')
            page.get_by_role('button', name='测评维度管理', exact=True).click()
            page.get_by_role('button', name='新增维度', exact=True).click()
            dialog = page.get_by_role('dialog', name='新增维度')
            dialog.get_by_role('textbox', name='维度名称').fill('末尾新增维度')
            dialog.get_by_label('场景类型').fill(fields['scenario_type'])
            dialog.get_by_role('textbox', name='维度描述').fill(fields['description'])
            dialog.get_by_role('textbox', name='Prompt').fill(fields['prompt'])
            dialog.get_by_role('button', name='保存维度').click()
            pw.expect(dialog).to_be_hidden()
            row = page.get_by_role('rowheader', name='末尾新增维度', exact=True)
            pw.expect(row).to_be_attached()

            page.get_by_role('rowheader', name='维度 1', exact=True).hover()
            page.mouse.wheel(0, 10000)
            pw.expect(row).to_be_in_viewport(timeout=3000)
        finally:
            browser.close()


def test_dataset_tab_manages_ordered_multiline_cases(vite_url):
    pw = pytest.importorskip('playwright.sync_api')
    edge = Path(os.environ.get('PROGRAMFILES(X86)', r'C:\Program Files (x86)')) / 'Microsoft/Edge/Application/msedge.exe'
    root = '**/api/evaluations/datasets'
    records = {str(index): {'id': str(index), 'name': f'已有测评集 {index}', 'cases': [
        {'input': '已有输入', 'reference_output': '已有输出'},
    ]} for index in range(1, 31)}
    rejected_once = False
    writes = []

    def mock_api(route):
        nonlocal rejected_once
        request = route.request
        suffix = request.url.split('/api/evaluations/datasets', 1)[1]
        dataset_id = suffix.removeprefix('/')
        if request.method == 'GET':
            route.fulfill(json=records[dataset_id] if dataset_id else [
                {'id': item['id'], 'name': item['name']} for item in reversed(records.values())
            ])
        elif request.method == 'DELETE':
            writes.append('DELETE')
            del records[dataset_id]
            route.fulfill(status=204)
        else:
            writes.append(request.method)
            if not rejected_once:
                rejected_once = True
                route.fulfill(status=503, json={'detail': '暂时无法保存'})
                return
            dataset_id = dataset_id or str(len(records) + 1)
            records[dataset_id] = {'id': dataset_id, **request.post_data_json}
            route.fulfill(status=201 if request.method == 'POST' else 200, json=records[dataset_id])

    with pw.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(executable_path=str(edge) if edge.is_file() else None)
        except pw.Error as error:
            pytest.skip(f'No usable browser for Playwright: {error}')
        with browser:
            page = browser.new_page(viewport={'width': 600, 'height': 600})
            page.route('**/api/**', lambda route: route.fulfill(json=[]))
            page.route(root, mock_api)
            page.route(root + '/*', mock_api)
            page.goto(vite_url + '/evaluations')
            tab = page.get_by_role('button', name='测评集管理', exact=True)
            tab.click(timeout=4000)
            create = page.get_by_role('button', name='新建测评集')
            table = page.get_by_role('table', name='测评集列表')
            create.click()
            dialog = page.get_by_role('dialog', name='新建测评集')
            dialog.get_by_label('测评集名称').fill('售后问答')
            first_input = '  如何退货？\n订单已签收。\n'
            first_output = '查看退货条件。\n  核实商品类别。'
            cases_table = dialog.get_by_role('table', name='用例录入表')
            headers = cases_table.get_by_role('columnheader')
            pw.expect(headers).to_have_text(['序号', '用户输入（input）', '期望输出（reference_output）', '操作'])
            case_rows = cases_table.locator('tbody').get_by_role('row')
            pw.expect(case_rows).to_have_count(1)
            first = case_rows.nth(0)
            first.get_by_role('textbox', name='用例 1 用户输入').fill(first_input)
            first.get_by_role('textbox', name='用例 1 期望输出').fill(first_output)
            dialog.get_by_role('button', name='添加用例').click()
            pw.expect(case_rows).to_have_count(2)
            second = case_rows.nth(1)
            second_input = second.get_by_role('textbox', name='用例 2 用户输入')
            pw.expect(second_input).to_be_focused()
            pw.expect(second_input).to_be_in_viewport()
            second_input.fill('如何查订单？')
            second_output = second.get_by_label('期望输出', exact=False)
            over_limit = '期望输出\n' + '字' * 8000
            second_output.click()
            page.keyboard.insert_text(over_limit)
            pw.expect(second_output).to_have_value(over_limit)
            save = dialog.get_by_role('button', name='保存测评集')
            save.click()
            pw.expect(dialog.get_by_role('alert')).to_have_text('用例 2 的期望输出不能超过 8000 个字符。')
            pw.expect(second_output).to_have_value(over_limit)
            assert writes == []
            second_output.fill('打开「订单」')
            save.click()
            pw.expect(dialog.get_by_role('alert')).to_have_text('暂时无法保存')
            pw.expect(second.get_by_label('用户输入', exact=False)).to_have_value('如何查订单？')
            pw.expect(dialog.get_by_role('button', name='返回列表')).to_be_in_viewport()
            save.click()
            pw.expect(dialog).to_be_hidden()
            pw.expect(create).to_be_focused()
            pw.expect(table.get_by_role('row').nth(1)).to_contain_text('售后问答')

            page.reload()
            tab.click()
            row = table.get_by_role('row').filter(has_text='售后问答')
            row.get_by_role('button', name='查看').click()
            view = page.get_by_role('dialog', name='查看测评集')
            preview = view.get_by_role('table', name='测评用例列表')
            pw.expect(preview.get_by_role('columnheader')).to_have_text(['序号', '用户输入（input）', '期望输出（reference_output）'])
            preview_rows = preview.locator('tbody').get_by_role('row')
            pw.expect(preview_rows).to_have_count(2)
            pw.expect(preview.get_by_role('rowheader')).to_have_text(['1', '2'])
            assert preview_rows.nth(0).get_by_role('cell').all_text_contents() == [first_input, first_output]
            assert preview_rows.nth(1).get_by_role('cell').all_text_contents() == ['如何查订单？', '打开「订单」']
            pw.expect(view.get_by_role('textbox')).to_have_count(0)
            page.keyboard.press('Escape')
            pw.expect(view).to_be_hidden()

            edit_button = row.get_by_role('button', name='编辑')
            edit_button.click()
            editor = page.get_by_role('dialog', name='编辑测评集')
            edit_rows = editor.get_by_role('table', name='用例录入表').locator('tbody').get_by_role('row')
            pw.expect(edit_rows.nth(0).get_by_role('textbox', name='用例 1 用户输入')).to_have_value(first_input)
            editor.get_by_label('测评集名称').fill('不保存')
            page.keyboard.press('Escape')
            pw.expect(editor).to_be_hidden()
            pw.expect(edit_button).to_be_focused()
            assert writes == ['POST', 'POST']

            edit_button.click()
            editor.get_by_label('测评集名称').fill('售后新版')
            edit_rows.nth(0).get_by_role('button', name='移除用例 1').click()
            pw.expect(edit_rows).to_have_count(1)
            pw.expect(edit_rows.nth(0).get_by_role('rowheader')).to_have_text('1')
            pw.expect(edit_rows.nth(0).get_by_role('textbox', name='用例 1 用户输入')).to_have_value('如何查订单？')
            pw.expect(edit_rows.nth(0).get_by_role('button', name='移除用例 1')).to_be_disabled()
            editor.get_by_role('button', name='保存测评集').click()
            pw.expect(editor).to_be_hidden()
            updated = table.get_by_role('row').filter(has_text='售后新版')
            pw.expect(updated).to_be_visible()
            assert records['31']['cases'] == [{'input': '如何查订单？', 'reference_output': '打开「订单」'}]

            delete = updated.get_by_role('button', name='删除')
            page.once('dialog', lambda event: event.dismiss())
            delete.click()
            pw.expect(updated).to_be_visible()
            page.once('dialog', lambda event: event.accept())
            delete.click()
            pw.expect(updated).to_have_count(0)
            page.reload()
            tab.click()
            first_row = table.get_by_role('row').nth(1)
            pw.expect(first_row.get_by_role('cell', name='1', exact=True)).to_be_visible()
            pw.expect(first_row.get_by_role('rowheader')).to_have_text('已有测评集 30')
            pw.expect(table.get_by_role('rowheader', name='售后新版')).to_have_count(0)
            first_row.get_by_role('rowheader').hover()
            page.mouse.wheel(0, 10000)
            pw.expect(table.get_by_role('rowheader', name='已有测评集 1', exact=True)).to_be_in_viewport()

            page.get_by_role('button', name='测评维度管理', exact=True).click()
            pw.expect(page.get_by_role('heading', name='测评维度管理')).to_be_visible()
            page.get_by_role('button', name='Harness 评测', exact=True).click()
            pw.expect(page.get_by_role('heading', name='Harness 内置回归')).to_be_visible()
            page.unroute(root, mock_api)
            page.route(root, lambda route: route.fulfill(json=[]))
            tab.click()
            pw.expect(page.get_by_text('还没有测评集，可以点击「新建测评集」。')).to_be_visible()


def test_dataset_grid_pastes_excel_cells_and_moves_by_keyboard(vite_url):
    pw = pytest.importorskip('playwright.sync_api')
    edge = Path(os.environ.get('PROGRAMFILES(X86)', r'C:\Program Files (x86)')) / 'Microsoft/Edge/Application/msedge.exe'

    def paste(cell, text):
        cell.evaluate('''(node, text) => {
          const clipboardData = new DataTransfer();
          clipboardData.setData('text/plain', text);
          node.dispatchEvent(new ClipboardEvent('paste', {clipboardData, bubbles: true, cancelable: true}));
        }''', text)

    with pw.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(executable_path=str(edge) if edge.is_file() else None)
        except pw.Error as error:
            pytest.skip(f'No usable browser for Playwright: {error}')
        with browser:
            page = browser.new_page(viewport={'width': 600, 'height': 600})
            page.route('**/api/**', lambda route: route.fulfill(json=[]))
            page.goto(vite_url + '/evaluations')
            page.get_by_role('button', name='测评集管理', exact=True).click()
            page.get_by_role('button', name='新建测评集', exact=True).click()
            dialog = page.get_by_role('dialog', name='新建测评集')
            grid = dialog.get_by_role('table', name='用例录入表')
            rows = grid.locator('tbody').get_by_role('row')
            a1 = grid.get_by_role('textbox', name='用例 1 用户输入')
            b1 = grid.get_by_role('textbox', name='用例 1 期望输出')
            a2 = grid.get_by_role('textbox', name='用例 2 用户输入')
            b2 = grid.get_by_role('textbox', name='用例 2 期望输出')

            a1.click()
            paste(a1, '如何退货？\t"第一行\r\n  第二行含""引号"""\r\n如何查订单？\t打开订单\r\n')
            pw.expect(rows).to_have_count(2)
            pw.expect(a1).to_have_value('如何退货？')
            pw.expect(b1).to_have_value('第一行\n  第二行含"引号"')
            pw.expect(a2).to_have_value('如何查订单？')
            pw.expect(b2).to_have_value('打开订单')

            a1.press('Tab')
            pw.expect(b1).to_be_focused()
            b1.press('Tab')
            pw.expect(grid.get_by_role('button', name='移除用例 1')).to_be_focused()
            b1.press('Enter')
            pw.expect(b2).to_be_focused()
            b2.press('Shift+Tab')
            pw.expect(a2).to_be_focused()
            a2.press('End')
            a2.press('Shift+Enter')
            page.keyboard.insert_text('补充内容')
            pw.expect(a2).to_have_value('如何查订单？\n补充内容')

            paste(b1, '甲\t乙')
            pw.expect(dialog.get_by_role('alert')).to_contain_text('第一列')
            pw.expect(b1).to_have_value('第一行\n  第二行含"引号"')
            paste(a1, ('甲\t乙\n' * 101))
            pw.expect(dialog.get_by_role('alert')).to_contain_text('100')
            pw.expect(rows).to_have_count(2)
            page.once('dialog', lambda event: event.dismiss())
            paste(a1, '新输入\t新输出')
            pw.expect(a1).to_have_value('如何退货？')
            page.once('dialog', lambda event: event.accept())
            pw.expect(b2).to_have_value('打开订单')


def test_agent_task_creation_and_completed_report(vite_url):
    pw = pytest.importorskip('playwright.sync_api')
    edge = Path(os.environ.get('PROGRAMFILES(X86)', r'C:\Program Files (x86)')) / 'Microsoft/Edge/Application/msedge.exe'
    root = '**/api/evaluations/tasks'
    summary = {'id': 't1', 'name': '售后测试', 'agent_name': '客服助手', 'dataset_name': '售后问题',
               'status': 'completed', 'total': 2, 'finished': 2}
    options = {
        'agents': [{'id': 'a1', 'name': '客服助手', 'model': 'agent', 'base_url': 'https://agent.example/v1', 'revision': 'a' * 64}],
        'models': [{'id': 'm1', 'name': '评分服务', 'model': 'judge', 'base_url': 'https://judge.example/v1', 'revision': 'b' * 64}],
        'datasets': [{'id': 'd1', 'name': '售后问题', 'case_count': 2}],
        'dimensions': [{'id': 'dx', 'name': '准确性', 'scenario_type': '售后'}, {'id': 'dy', 'name': '完整性', 'scenario_type': '售后'}],
        'max_dimensions': 10,
    }
    detail = {**summary, 'judge_name': '评分服务', 'judge_model': 'judge', 'cases': [], 'results': [], 'report': {
        'total_score': 14, 'max_score': 20, 'average_score': 3.5, 'scored': 4, 'expected': 4,
        'dimensions': [{'id': 'dx', 'name': '准确性', 'average_score': 3, 'scored': 2},
                       {'id': 'dy', 'name': '完整性', 'average_score': 4, 'scored': 2}],
    }}
    created = []
    entries = []

    def task_api(route):
        if route.request.method == 'POST':
            created.append(route.request.post_data_json)
            entries.append(summary)
            route.fulfill(status=202, json={'id': 't1'})
        else:
            route.fulfill(json=entries)

    def detail_api(route):
        if route.request.method == 'DELETE':
            entries.clear()
            route.fulfill(status=204)
        else:
            route.fulfill(json=detail)

    with pw.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(executable_path=str(edge) if edge.is_file() else None)
        except pw.Error as error:
            pytest.skip(f'No usable browser for Playwright: {error}')
        with browser:
            page = browser.new_page(viewport={'width': 620, 'height': 620})
            page.route('**/api/**', lambda route: route.fulfill(json=[]))
            page.route(root, task_api)
            page.route(root + '/options', lambda route: route.fulfill(json=options))
            page.route(root + '/t1', detail_api)
            page.goto(vite_url + '/evaluations')
            page.get_by_role('button', name='测评任务', exact=True).click(timeout=5000)
            page.get_by_role('button', name='创建任务', exact=True).click()
            editor = page.get_by_role('dialog', name='创建测评任务')
            editor.get_by_label('任务名称').fill('售后测试')
            editor.get_by_label('测评对象').select_option('a1')
            editor.get_by_label('测评集', exact=True).select_option('d1')
            editor.get_by_label('评分模型', exact=True).select_option('m1')
            editor.get_by_role('checkbox', name='准确性', exact=False).check()
            editor.get_by_role('checkbox', name='完整性', exact=False).check()
            start = editor.get_by_role('button', name='创建并运行', exact=True)
            pw.expect(start).to_be_disabled()
            pw.expect(editor.get_by_text('https://judge.example/v1', exact=True)).to_be_visible()
            editor.get_by_role('checkbox', name='同意发送本任务的数据', exact=False).check()
            start.click()
            pw.expect(editor).to_be_hidden()
            assert created[0]['dimension_ids'] == ['dx', 'dy'] and created[0]['acknowledged'] is True
            table = page.get_by_role('table', name='测评任务列表')
            pw.expect(table.get_by_role('columnheader')).to_have_text(['序号', '任务', '测评对象', '测评集', '状态', '操作'])
            row = table.get_by_role('row').filter(has_text='售后测试')
            pw.expect(row).to_contain_text('已完成')
            row.get_by_role('button', name='详情').click()
            report = page.get_by_role('dialog', name='测评任务详情')
            pw.expect(report.get_by_role('heading', name='测评报告')).to_be_visible()
            pw.expect(report.get_by_text('14 / 20', exact=True)).to_be_visible()
            pw.expect(report.get_by_text('3.5 / 5', exact=True)).to_be_visible()
            pw.expect(report.get_by_role('figure', name='各维度平均分')).to_be_visible()
            pw.expect(report.get_by_role('table', name='维度分数明细').get_by_role('row').filter(has_text='准确性')).to_contain_text('3 / 5')
            report.get_by_role('button', name='返回列表').click()
            page.once('dialog', lambda event: event.accept())
            row.get_by_role('button', name='删除').click()
            pw.expect(row).to_have_count(0)
