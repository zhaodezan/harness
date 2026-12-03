import json

from backend.app.db import database_connection

ACTIVE = {'queued', 'running'}


def initialize_evaluation_schema(db):
    db.execute('''CREATE TABLE evaluation_suites (
        id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, name TEXT NOT NULL, cases_json TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    db.execute('''CREATE TABLE evaluation_runs (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('agent','harness')),
        status TEXT NOT NULL CHECK(status IN ('queued','running','completed','error','cancelled','interrupted')),
        snapshot_json TEXT NOT NULL, results_json TEXT NOT NULL DEFAULT '[]',
        comparison_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, finished_at TEXT)''')
    db.execute("CREATE UNIQUE INDEX evaluation_single_run ON evaluation_runs ((1)) WHERE status IN ('queued','running')")
    db.execute('CREATE INDEX evaluation_run_history ON evaluation_runs(kind, created_at DESC)')


def migrate_rag_evaluations(db):
    db.execute('''CREATE TABLE rag_evaluation_suites (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, base_id TEXT NOT NULL,
        settings_json TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
    db.execute('''CREATE TABLE evaluation_runs_v30 (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('agent','harness','rag')),
        status TEXT NOT NULL CHECK(status IN ('queued','running','completed','error','cancelled','interrupted')),
        snapshot_json TEXT NOT NULL, results_json TEXT NOT NULL DEFAULT '[]',
        comparison_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, finished_at TEXT)''')
    columns = 'rowid,id,kind,status,snapshot_json,results_json,comparison_json,created_at,finished_at'
    db.execute(f'INSERT INTO evaluation_runs_v30({columns}) SELECT {columns} FROM evaluation_runs')
    db.execute('DROP TABLE evaluation_runs')
    db.execute('ALTER TABLE evaluation_runs_v30 RENAME TO evaluation_runs')
    db.execute("CREATE UNIQUE INDEX evaluation_single_run ON evaluation_runs ((1)) WHERE status IN ('queued','running')")
    db.execute('CREATE INDEX evaluation_run_history ON evaluation_runs(kind, created_at DESC)')


def migrate_evaluation_dimensions(db):
    db.execute('''CREATE TABLE evaluation_dimensions (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, scenario_type TEXT NOT NULL,
        description TEXT NOT NULL, prompt TEXT NOT NULL)''')
    db.execute('''INSERT INTO evaluation_dimensions(id,name,scenario_type,description,prompt)
                  VALUES(?,?,?,?,?)''', (
        'a9f5a804a58e4c95936b310477db86c0', '准确性', '智能客服-产品问答',
        '衡量智能客服回答与官方知识库、标准话术的匹配程度，包括信息的正确性、专业术语 / 流程 / 参数的精准度，以及模糊信息的规范标注情况。',
        '5 分：与官方知识库 / 标准话术完全一致；术语、流程、参数 / 预警无错；模糊信息标注前提 / 版本并给出依据\n'
        '3 分：核心结论正确，但次要细节（非关键参数、流程微差）轻微出入，不影响用户理解\n'
        '1 分：关键结论与知识库不符 / 错误；混淆产品 / 术语 / 流程；关键信息凭猜测且未标注',
    ))


def migrate_evaluation_tasks(db):
    db.execute('''CREATE TABLE evaluation_runs_v36 (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('agent','harness','rag','task')),
        status TEXT NOT NULL CHECK(status IN ('queued','running','completed','error','cancelled','interrupted')),
        snapshot_json TEXT NOT NULL, results_json TEXT NOT NULL DEFAULT '[]',
        comparison_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, finished_at TEXT)''')
    columns = 'rowid,id,kind,status,snapshot_json,results_json,comparison_json,created_at,finished_at'
    db.execute(f'INSERT INTO evaluation_runs_v36({columns}) SELECT {columns} FROM evaluation_runs')
    db.execute('DROP TABLE evaluation_runs')
    db.execute('ALTER TABLE evaluation_runs_v36 RENAME TO evaluation_runs')
    db.execute("CREATE UNIQUE INDEX evaluation_single_run ON evaluation_runs ((1)) WHERE status IN ('queued','running')")
    db.execute('CREATE INDEX evaluation_run_history ON evaluation_runs(kind, created_at DESC)')


def read_run(path, run_id):
    with database_connection(path) as db:
        row = db.execute('SELECT * FROM evaluation_runs WHERE id=?', (run_id,)).fetchone()
    if row is None:
        return None
    report = dict(row)
    for name in ('snapshot', 'results', 'comparison'):
        report[name] = json.loads(report.pop(name + '_json'))
    return report


def interrupt_runs(path):
    with database_connection(path) as db:
        db.execute("UPDATE evaluation_runs SET status='interrupted',finished_at=CURRENT_TIMESTAMP WHERE status IN ('queued','running')")


def _reference(row):
    return {'id': row['id'], 'statuses': {case['id']: case['status'] for case in json.loads(row['results_json'])}}


def references_for(db, version):
    rows = db.execute('''SELECT id,results_json FROM evaluation_runs WHERE kind='harness' AND status='completed'
        AND json_extract(snapshot_json,'$.suite_version')=? ORDER BY rowid DESC''', (version,))
    previous = baseline = first = None
    for row in rows:
        reference = _reference(row)
        previous = previous or reference
        if reference['statuses'] and all(status == 'passed' for status in reference['statuses'].values()):
            baseline = reference
            break
        first = reference
    return {'previous': previous, 'baseline': baseline or first, 'provisional': baseline is None and first is not None}


def compare_case(reference, case_id, status):
    previous = (reference.get('previous') or {}).get('statuses', {}).get(case_id)
    baseline = (reference.get('baseline') or {}).get('statuses', {}).get(case_id)
    trend = {('passed', 'failed'): 'new_failure', ('failed', 'failed'): 'persistent_failure',
             ('failed', 'passed'): 'fixed'}.get((previous, status))
    return {'trend': trend, 'regression': baseline == 'passed' and status == 'failed'}
