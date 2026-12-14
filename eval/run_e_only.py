"""Run the approved E batch, retaining the existing evaluation version and ledger."""
import argparse
import collections
import concurrent.futures
import csv
import fcntl
import json
import logging
import multiprocessing
import os
import sys
import threading
import time
from functools import lru_cache

import run

WORKERS = 6


class ThrottledEdgar(run.RetryingEdgar):
    def __init__(self, agent, gate, last):
        super().__init__(agent)
        self.gate, self.last = gate, last

    def wait_for_request_slot(self):
        with self.gate:
            time.sleep(max(0, self.last.value + .21 - time.monotonic()))
            self.last.value = time.monotonic()

    @lru_cache(maxsize=8)
    def report_html(self, source_url):
        return super().report_html(source_url)


class RemoteLedger:
    def __init__(self, pipe, key, selection):
        self.pipe, self.key = pipe, key
        self.selection = {key: selection}

    def rpc(self, action, *args):
        self.pipe.send((action, args))
        ok, value = self.pipe.recv()
        if not ok:
            raise run.StopRun(value)
        return value

    def append(self, event):
        return self.rpc('append', event)

    def call(self, job, stage, payload, snippets, send):
        return self.rpc('call', job, stage, payload, snippets)

    @property
    def requests(self):
        return self.rpc('requests', self.key)


def worker(pipe, gate, last):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    web = run.Web(ThrottledEdgar(os.environ['SEC_USER_AGENT'], gate, last), os.environ['OPENAI_API_KEY'])
    while job := pipe.recv():
        row, key, selection = job
        ledger = RemoteLedger(pipe, key, selection)
        try:
            run.run_one(ledger, web, row, key)
        except run.StopRun as exc:
            if not str(exc).startswith(('/ask HTTP ', '/companies HTTP ', '/filings HTTP ')):
                pipe.send(('fatal', (str(exc),)))
                continue
            ledger.append({**run.metadata(row, key), 'event': 'result', 'status': 'backend_error',
                           'selected': selection and selection['selected'], 'response': {'error': str(exc)},
                           'total_tokens': sum(c['usage']['total_tokens'] for c in ledger.requests.values())})
            print(*key, 'backend_error', str(exc), flush=True)
        except Exception as exc:
            pipe.send(('fatal', (f'{key}: {type(exc).__name__}',)))
            continue
        pipe.send(('done', ()))


def run_workers(jobs, ledger):
    lock = threading.Lock()
    stopped = threading.Event()
    network = run.SEND

    def send(payload, key):
        lock.release()
        try:
            return network(payload, key)
        finally:
            lock.acquire()

    ctx = multiprocessing.get_context('spawn')
    gate, last = ctx.Lock(), ctx.Value('d', 0)
    schedule = iter(jobs)
    children = []
    for _ in range(WORKERS):
        parent, child = ctx.Pipe()
        proc = ctx.Process(target=worker, args=(child, gate, last), daemon=True)
        proc.start()
        child.close()
        children.append((parent, proc))

    def serve(pipe):
        try:
            while not stopped.is_set():
                with lock:
                    job = next(schedule, None)
                    if job is None:
                        return
                    row, key = job
                    selection = ledger.selection.get(key)
                pipe.send((row, key, selection))
                while True:
                    action, args = pipe.recv()
                    if action == 'done':
                        break
                    if action == 'fatal':
                        raise run.StopRun(args[0])
                    with lock:
                        try:
                            if action == 'call':
                                if stopped.is_set():
                                    raise run.StopRun('已停止，进度已保存')
                                value = ledger.call(*args, send)
                            elif action == 'append':
                                value = ledger.append(*args)
                            elif action == 'requests':
                                value = {k: v for k, v in ledger.requests.items() if k[0] == args[0]}
                            else:
                                raise RuntimeError('Unknown worker action')
                            pipe.send((True, value))
                        except run.StopRun as exc:
                            stopped.set()
                            pipe.send((False, str(exc)))
        except BaseException:
            stopped.set()
            raise
        finally:
            try:
                pipe.send(None)
            except (BrokenPipeError, OSError):
                pass

    try:
        with concurrent.futures.ThreadPoolExecutor(WORKERS) as pool:
            futures = [pool.submit(serve, pipe) for pipe, _ in children]
            for f in concurrent.futures.as_completed(futures):
                f.result()
    finally:
        for pipe, proc in children:
            pipe.close()
            proc.join(timeout=3)
            if proc.is_alive():
                proc.terminate()
                proc.join()


def export(rows, ledger, folder):
    lookup = {r['financebench_id']: r for r in rows}
    out = folder / 'manual-grading'
    out.mkdir(exist_ok=True)
    # Preserve previous human judgments if a report is refreshed.
    def save(name, records):
        h = run.HEADERS[:2] + ['推理类型（question_reasoning）'] + run.HEADERS[2:]
        path = out / name
        old = {}
        if path.exists():
            with path.open(encoding='utf-8-sig', newline='') as f:
                reader = csv.reader(f)
                if next(reader) != h:
                    raise run.StopRun('人工表列名已变化，未覆盖。')
                old = {r[0]: r for r in reader}
        for r in records:
            r.insert(2, lookup[r[0]]['question_reasoning'])
            if r[0] in old and any(old[r[0]][-3:]):
                if r[:-3] != old[r[0]][:-3] or (any(r[-3:]) and r[-3:] != old[r[0]][-3:]):
                    raise run.StopRun('人工表已有评分或批注，未覆盖。')
                r[-3:] = old[r[0]][-3:]
        run.write_csv(path, h, records)

    for arm in 'AB':
        path = folder / 'retry-4096' / (arm + '-complete.csv')
        if not path.exists():
            continue
        with path.open(encoding='utf-8-sig', newline='') as f:
            header, *records = csv.reader(f)
        assert header == run.HEADERS
        save(arm + '.csv', records)
    events = []
    gap = []
    problems = []
    for repeat in range(1, 4):
        grading = []
        for row in rows:
            qid = row['financebench_id']
            if row['doc_type'] != '10k':
                if repeat == 1:
                    gap.append([qid, row['company'], row['fiscal_year'], row['doc_type'], '工具不支持该文档类型'])
                continue
            r = ledger.completed.get((qid, 'E', repeat), {})
            response = r.get('response', {})
            answer = response.get('answer', '')
            status = r.get('status', 'pending')
            grading.append([qid, row['question_type'], row['doc_type'], row['question'], row['answer'], answer, '', '', ''])
            if status != 'pending':
                events.append(r)
            if status != 'pending' and (status != 'completed' or not answer.strip()):
                problems.append([qid, repeat, status, '是' if not answer.strip() else '否',
                                 response.get('error', response.get('reason', ''))])
        save(f'E-{repeat}.csv', grading)
    run.write_csv(out / 'E-coverage-gaps.csv', ['题号', '公司', '财年', '文档类型', '原因'], gap)
    run.write_csv(out / 'E-problems.csv', ['题号', '轮次', '状态', '最终回答为空', '错误或原因'], problems)
    run.write_file(out / 'E-raw.jsonl', ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in events).encode())
    print('E', len(events), f'scheduled/on-scope out of {3 * sum(row["doc_type"] == "10k" for row in rows)}; problems', len(problems),
          'tokens (response usage)', sum(r['total_tokens'] for r in events), flush=True)
    print('UTC usage', ledger.used.get(run.utc()[:10], 0), 'limit', ledger.limit, flush=True)


def main(action, ids):
    with (run.RUNS / '.lock').open('a') as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        version = run.digest(run.manifest())[:20]
        rows = run.prepare()
        assert len(rows) == 150 and sum(r['doc_type'] == '10k' for r in rows) == 112
        quota = min(2_500_000, int(os.environ.get('DAILY_TOKEN_QUOTA', '2500000')))
        eligible = {r['financebench_id'] for r in rows if r['doc_type'] == '10k'}
        if ids - eligible:
            raise run.StopRun(f'试跑题号无效：{sorted(ids - eligible)}')
        run_id = run.digest({'version': version, 'ids': sorted(ids)})[:20] if ids else version
        ledger = run.Ledger(run.RUNS / 'requests.jsonl', run_id, quota)
        folder = run.RUNS / run_id
        run.write_file(folder / 'manifest.json', json.dumps({
            **run.manifest(), 'source_version': version, 'preview_ids': sorted(ids),
        }, indent=2).encode())
        print(f'E run {run_id}, source {version}', flush=True)
        export_rows = [row for row in rows if not ids or row['financebench_id'] in ids]
        if action == 'report':
            export(export_rows, ledger, folder)
            return
        run.load_api_key()
        assert os.environ.get('SEC_USER_AGENT', '').strip()
        jobs = [(r, k) for r, k in run.jobs(export_rows, set()) if k[1] == 'E' and r['doc_type'] == '10k' and k not in ledger.completed]
        jobs.sort(key=lambda pair: pair[0]['doc_name'])
        print('Pending E runs:', len(jobs), flush=True)
        try:
            run_workers(jobs, ledger)
        finally:
            export(export_rows, ledger, folder)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('report', 'run'))
    parser.add_argument('--ids', nargs='+', type=lambda value: 'financebench_id_' + value.removeprefix('financebench_id_'))
    args = parser.parse_args()
    try:
        main(args.action, set(args.ids or []))
    except (run.StopRun, KeyboardInterrupt) as exc:
        sys.exit(str(exc) or '已中断，进度已保存')
