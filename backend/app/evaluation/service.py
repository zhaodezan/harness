import asyncio
import json
import logging
import time
from uuid import uuid4

from backend.app.db import database_connection
from backend.app.evaluation.store import compare_case, interrupt_runs, references_for

_LOG = logging.getLogger(__name__)


class RunBusy(RuntimeError):
    pass


class EvaluationService:
    def __init__(self, path):
        self.path = path
        self.task = None
        self.run_id = None
        interrupt_runs(path)

    def start(self, kind, snapshot, cases, runner, *, timeout):
        run_id = uuid4().hex
        with database_connection(self.path) as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute("SELECT 1 FROM evaluation_runs WHERE status IN ('queued','running')").fetchone():
                raise RunBusy
            comparison = references_for(db, snapshot['suite_version']) if kind == 'harness' else {}
            db.execute('INSERT INTO evaluation_runs(id,kind,status,snapshot_json,comparison_json) VALUES(?,?,?,?,?)',
                       (run_id, kind, 'queued', json.dumps(snapshot), json.dumps(comparison)))
        self.run_id = run_id
        self.task = asyncio.create_task(self._run(run_id, kind, cases, comparison, runner, timeout))
        return run_id

    def _finish(self, run_id, status):
        with database_connection(self.path) as db:
            db.execute("UPDATE evaluation_runs SET status=?,finished_at=CURRENT_TIMESTAMP WHERE id=? AND status IN ('running','queued')", (status, run_id))

    async def _run(self, run_id, kind, cases, comparison, runner, timeout):
        try:
            with database_connection(self.path) as db:
                db.execute("UPDATE evaluation_runs SET status='running' WHERE id=? AND status='queued'", (run_id,))
            results = []
            for case in cases:
                started = time.monotonic()
                try:
                    async with asyncio.timeout(timeout):
                        outcome = await runner(case)
                except TimeoutError:
                    outcome = {'status': 'error', 'reason': '用例运行超时'}
                except Exception as exc:
                    _LOG.warning('Evaluation case runner error: %s', type(exc).__name__)
                    outcome = {'status': 'error', 'reason': '用例执行器出错，未计为评测失败'}
                result = {'id': case['id'], 'name': case['name'], **outcome,
                          'duration_ms': round((time.monotonic() - started) * 1000)}
                if kind == 'harness':
                    result.update(compare_case(comparison, case['id'], outcome['status']))
                results.append(result)
                with database_connection(self.path) as db:
                    db.execute("UPDATE evaluation_runs SET results_json=? WHERE id=? AND status='running'", (json.dumps(results), run_id))
            self._finish(run_id, 'error' if any(r['status'] == 'error' for r in results) else 'completed')
        except asyncio.CancelledError as exc:
            self._finish(run_id, 'interrupted' if exc.args == ('interrupted',) else 'cancelled')
            raise
        except Exception as exc:
            _LOG.warning('Evaluation run error: %s', type(exc).__name__)
            self._finish(run_id, 'error')

    async def cancel(self, run_id):
        return await self._stop(run_id, 'cancelled')

    async def _stop(self, run_id, status):
        task = self.task
        if run_id != self.run_id or task is None or task.done():
            return False
        # Let the active case unwind (including transports and temporary files)
        # before releasing the SQLite slot to another run.
        if not task.cancelling():
            task.cancel(status)
        await asyncio.gather(task, return_exceptions=True)
        self._finish(run_id, status)
        return True

    async def close(self):
        if self.run_id:
            await self._stop(self.run_id, 'interrupted')
