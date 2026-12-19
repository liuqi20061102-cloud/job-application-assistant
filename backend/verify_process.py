"""Spawn independent SQLite clients against disposable data only."""
import multiprocessing as mp
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from assistant.store import Store, Conflict
from tests.test_core import job

WORKERS, ROUNDS = 4, 100
CTX = mp.get_context('spawn')


def task(store, index, hr='demo'):
    record = store.upsert(job(job_id=f'job-{index}', hr_id=hr))
    store.update(record['id'], status='待沟通')
    return store.action(record['id'], 'greeting', {'text': f'示例任务 {index}'} )['id']


def state(store, key):
    return tuple(store.db.execute(
        'SELECT state,receipt FROM actions WHERE id=?', (key,)).fetchone())


def worker(root, keys, barrier, pipe):
    store = Store(root, recover=False)
    results = []
    for key in keys:
        barrier.wait(timeout=20)
        try:
            store.claim(key)
            results.append(1)
        except Conflict:
            results.append(0)
    store.db.close()
    pipe.send(results)
    pipe.close()


def race(root, plans):
    barrier = CTX.Barrier(len(plans))
    children, readers = [], []
    try:
        for plan in plans:
            reader, writer = CTX.Pipe(duplex=False)
            child = CTX.Process(target=worker, args=(root, plan, barrier, writer))
            child.start()
            writer.close()
            children.append(child)
            readers.append(reader)
        for child in children:
            child.join(timeout=45)
            assert child.exitcode == 0, child.exitcode
        return [reader.recv() for reader in readers]
    finally:
        for reader in readers:
            reader.close()
        for child in children:
            if child.is_alive():
                child.kill()
                child.join(timeout=5)


def crash(root, key, perform):
    store = Store(root, recover=False)
    store.claim(key)
    if perform:
        # Separate durable effect; no receipt is committed to the task store.
        Path(root, 'effect').write_text(key, encoding='utf8')
    os._exit(17)


def must_reject(fn, *args):
    try:
        fn(*args)
    except Conflict:
        return
    raise AssertionError('duplicate operation was accepted')


def main():
    if not __debug__:
        raise RuntimeError('Run without -O to enable assertions')
    with TemporaryDirectory() as root:
        store = Store(root)
        store.save_setting('paused', False)
        keys = [task(store, i) for i in range(ROUNDS)]
        outcomes = race(root, [keys] * WORKERS)
        assert all(sum(column) == 1 for column in zip(*outcomes, strict=True))
        assert len(outcomes[0]) == ROUNDS
        assert all(state(store,k)[0] == 'claimed' for k in keys)
        print(f'{WORKERS} processes, {ROUNDS} rounds, {sum(map(sum,outcomes))} wins; one per round')
        pair = [task(store, 'same', hr) for hr in ('a','b')]
        assert sum(map(sum, race(root, [[k] for k in pair]))) == 1
        assert sum(state(store,k)[0] == 'claimed' for k in pair) == 1
        assert all(state(store,k)[0] == 'claimed' for k in keys)
        print('Same job, two contacts: one win; late connections preserved existing claims')
        store.db.close()

    with TemporaryDirectory() as root:
        store = Store(root)
        store.save_setting('paused', False)
        for did_run in [False, True]:
            key = task(store, did_run)
            store.db.close()
            child = CTX.Process(target=crash, args=(root, key, did_run))
            child.start()
            child.join(timeout=20)
            if child.is_alive():
                child.kill()
                child.join(timeout=5)
            assert child.exitcode == 17
            store = Store(root)
            assert state(store,key)[0] == 'uncertain'
            must_reject(store.claim, key)
            effect = Path(root, 'effect')
            assert effect.exists() == did_run
            if did_run:
                assert effect.read_text(encoding='utf8') == key
            store.resolve(key, did_run)
            if did_run:
                must_reject(store.claim, key)
                assert state(store,key)[0] == 'confirmed'
            else:
                store.claim(key)
                store.receipt(key, 'confirmed', 'first')
                must_reject(store.receipt, key, 'confirmed', 'second')
                assert state(store,key) == ('confirmed','first')
        print('Crash before effect / lost receipt after effect: both blocked until review')
        print('Duplicate receipt: rejected; original evidence preserved')
        key = task(store, 'locked')
        other = sqlite3.connect(Path(root, 'applications.sqlite3'))
        store.db.execute('PRAGMA busy_timeout=50')
        other.execute('BEGIN IMMEDIATE')
        try:
            store.claim(key)
        except sqlite3.OperationalError as error:
            assert error.sqlite_errorcode == sqlite3.SQLITE_BUSY
        else:
            raise AssertionError('expected writer lock')
        finally:
            other.rollback()
            other.close()
        assert state(store,key)[0] == 'pending'
        assert not store.db.execute('SELECT 1 FROM send_reservations WHERE action_id=?',(key,)).fetchone()
        store.claim(key)
        assert state(store,key)[0] == 'claimed'
        print('Write contention: SQLITE_BUSY, no reservation; explicit retry succeeded')
        keys = [task(store, i) for i in range(40)]
        outcomes = race(root,[keys[i:]+keys[:i] for i in range(WORKERS)])
        assert sum(map(sum,outcomes)) == len(keys)
        assert all(state(store,k)[0] == 'claimed' for k in keys)
        print('40 tasks, 160 attempts: 40 wins, no missing or repeated claims')
        store.db.close()


if __name__ == '__main__':
    main()
