"""本机计时：绝对时间、暂停累计、唯一活动与一次领取提醒。"""

import time
from uuid import uuid4

from career_agent.workbench.storage import StoreError


def utc_ms():
    return time.time_ns() // 1_000_000


def migrate_timing(db):
    db.execute("""CREATE TABLE timers(
        id TEXT PRIMARY KEY, profile_id TEXT NOT NULL REFERENCES profiles(id),
        mode TEXT NOT NULL, status TEXT NOT NULL, duration_ms INTEGER,
        elapsed_ms INTEGER NOT NULL, started_ms INTEGER, deadline_ms INTEGER,
        created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL, ended_ms INTEGER,
        revision INTEGER NOT NULL, notified INTEGER NOT NULL DEFAULT 0)""")
    db.execute("CREATE UNIQUE INDEX timer_active ON timers(profile_id) WHERE status IN ('running','paused')")
    db.execute("CREATE INDEX timer_history ON timers(profile_id,created_ms)")


class TimerStore:
    def __init__(self, store, clock=None):
        self.store, self.clock = store, clock or utc_ms

    @staticmethod
    def _get(db, owner, timer_id):
        row = db.execute("SELECT * FROM timers WHERE id=? AND profile_id=?", (timer_id, owner)).fetchone()
        if row is None:
            raise StoreError("未找到当前档案的计时记录。", 404)
        return dict(row)

    @staticmethod
    def _elapsed(row, timestamp):
        elapsed = row['elapsed_ms']
        if row['status'] == 'running':
            elapsed += max(0, timestamp - row['started_ms'])
        return min(elapsed, row['duration_ms']) if row['duration_ms'] is not None else elapsed

    def _settle(self, db, row, timestamp):
        if row['status'] == 'running' and row['deadline_ms'] is not None and timestamp >= row['deadline_ms']:
            db.execute("""UPDATE timers SET status='completed',elapsed_ms=duration_ms,started_ms=NULL,
                ended_ms=deadline_ms,updated_ms=?,revision=revision+1 WHERE id=?""", (timestamp, row['id']))
            return self._get(db, row['profile_id'], row['id'])
        return row

    def _snapshot(self, row, timestamp):
        return {**row, 'elapsed_ms': self._elapsed(row, timestamp), 'server_now_ms': timestamp}

    def listing(self, owner):
        with self.store.transaction(write=True) as db:
            self.store._profile(db, owner)
            timestamp = self.clock()
            active = self.active(db, owner, timestamp)
            history = db.execute("SELECT * FROM timers WHERE profile_id=? AND status IN ('completed','stopped') ORDER BY created_ms DESC,id DESC LIMIT 100", (owner,)).fetchall()
            return {'active': active,
                    'history': [self._snapshot(dict(row), timestamp) for row in history], 'server_now_ms': timestamp}

    def active(self, db, owner, timestamp=None):
        timestamp = self.clock() if timestamp is None else timestamp
        row = db.execute("SELECT * FROM timers WHERE profile_id=? AND status IN ('running','paused')", (owner,)).fetchone()
        if row:
            row = self._settle(db, dict(row), timestamp)
            if row['status'] in ('running', 'paused'):
                return self._snapshot(row, timestamp)
        return None

    def start(self, request, *, db=None):
        def operation(db):
            self.store._profile(db, request.profile_id)
            timestamp = self.clock()
            active = db.execute("SELECT * FROM timers WHERE profile_id=? AND status IN ('running','paused')", (request.profile_id,)).fetchone()
            if active:
                active = self._settle(db, dict(active), timestamp)
                if active['status'] in ('running', 'paused'):
                    raise StoreError("当前档案已有运行或暂停的计时，请先结束或继续原计时。", 409)
            duration = {'focus': 1500, 'break': 300}.get(request.mode)
            if request.mode == 'countdown':
                duration = request.duration_seconds
            duration = duration * 1000 if duration is not None else None
            timer_id = uuid4().hex
            db.execute("INSERT INTO timers VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (timer_id, request.profile_id,
                request.mode, 'running', duration, 0, timestamp, timestamp+duration if duration else None,
                timestamp, timestamp, None, 0, 0))
            return {'saved': True, 'timer': self._snapshot(self._get(db, request.profile_id, timer_id), timestamp)}
        return operation(db) if db is not None else self.store._write('timer_start', request.model_dump(), operation)

    def control(self, request, *, db=None):
        def operation(db):
            row = self._get(db, request.profile_id, request.timer_id)
            if row['revision'] != request.revision:
                raise StoreError("计时已在其他页面更新，请重新读取核对。", 409)
            timestamp = self.clock()
            if row['status'] not in ('running', 'paused'):
                raise StoreError("计时已结束；历史记录不能继续或修改。", 409)
            row = self._settle(db, row, timestamp)
            # 到期优先于晚到的暂停/结束，不把到期改成提前结束。
            if row['status'] == 'completed':
                return {'saved': True, 'timer': self._snapshot(row, timestamp)}
            action = request.action
            if (action == 'pause' and row['status'] != 'running') or (action == 'resume' and row['status'] != 'paused'):
                raise StoreError("当前计时状态不适用该操作，请重新读取。", 409)
            elapsed = self._elapsed(row, timestamp)
            status = {'pause': 'paused', 'resume': 'running', 'stop': 'stopped'}[action]
            started = timestamp if action == 'resume' else None
            deadline = timestamp+row['duration_ms']-elapsed if action == 'resume' and row['duration_ms'] is not None else None
            db.execute("""UPDATE timers SET status=?,elapsed_ms=?,started_ms=?,deadline_ms=?,ended_ms=?,
                updated_ms=?,revision=revision+1 WHERE id=?""", (status, elapsed, started, deadline,
                timestamp if action == 'stop' else None, timestamp, row['id']))
            return {'saved': True, 'timer': self._snapshot(self._get(db, request.profile_id, row['id']), timestamp)}
        return operation(db) if db is not None else self.store._write('timer_control', request.model_dump(), operation)

    def notify(self, owner, timer_id):
        # 提醒不重放成功回执：响应丢失宁可漏看，不重复领取。历史状态始终保留。
        with self.store.transaction(write=True) as db:
            row = self._get(db, owner, timer_id)
            row = self._settle(db, row, self.clock())
            claimed = row['status'] == 'completed' and not row['notified']
            if claimed:
                db.execute("UPDATE timers SET notified=1 WHERE id=?", (timer_id,))
            return {'claimed': claimed, 'timer_id': timer_id}
