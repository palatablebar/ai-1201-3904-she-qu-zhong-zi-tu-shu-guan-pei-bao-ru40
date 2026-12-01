"""风控台账：人工解除标记与裁决同步后的状态落账。

证据回执在 loan_manifest 的 service.db 中不可变；本台账只保存操作员的
解除覆盖与每日裁决同步出的材料化状态，独立文件 risk.db，随班次状态目录
一起持久化，进程重启不丢失。
"""

from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3

from ..model import Conflict


INSTALL = '''
CREATE TABLE IF NOT EXISTS risk_overrides (
    subject_kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    release_at INTEGER NOT NULL,
    operator TEXT NOT NULL,
    reason TEXT NOT NULL,
    revision INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY(subject_kind, subject)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS risk_states (
    subject_kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    state TEXT NOT NULL,
    reason TEXT NOT NULL,
    at INTEGER NOT NULL,
    release_at INTEGER,
    PRIMARY KEY(subject_kind, subject)
) WITHOUT ROWID;
'''


class RiskLedger:
    def __init__(self, location):
        self.path = Path(location)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.access() as sql:
            sql.execute('PRAGMA journal_mode=WAL')
            sql.executescript(INSTALL)

    @contextmanager
    def access(self, *, write=False):
        with closing(sqlite3.connect(self.path, timeout=7, isolation_level=None)) as sql:
            sql.execute('PRAGMA foreign_keys=ON')
            if write:
                sql.execute('BEGIN IMMEDIATE')
            with sql:
                yield sql

    def release(self, *, kind, subject, at, operator, reason, revision=None):
        """记录一次人工解除风控；同一主体的修订号必须单调前进。"""
        with self.access(write=True) as sql:
            row = sql.execute(
                'SELECT revision FROM risk_overrides WHERE subject_kind=? AND subject=?',
                (kind, subject)).fetchone()
            previous = row[0] if row else 0
            if revision is None:
                revision = previous + 1
            elif revision <= previous:
                raise Conflict('STALE_RISK_RELEASE')
            marker = {'kind': kind, 'subject': subject, 'release_at': at,
                     'operator': operator, 'reason': reason, 'revision': revision}
            sql.execute(
                'INSERT INTO risk_overrides (subject_kind,subject,release_at,operator,reason,'
                'revision,updated_at) VALUES (?,?,?,?,?,?,?) '
                'ON CONFLICT(subject_kind,subject) DO UPDATE SET release_at=excluded.release_at,'
                'operator=excluded.operator,reason=excluded.reason,revision=excluded.revision,'
                'updated_at=excluded.updated_at',
                (kind, subject, at, operator, reason, revision, at))
            sql.execute(
                'INSERT INTO risk_states (subject_kind,subject,state,reason,at,release_at) '
                'VALUES (?,?,?,?,?,?) ON CONFLICT(subject_kind,subject) DO UPDATE SET '
                'state=excluded.state,reason=excluded.reason,at=excluded.at,release_at=excluded.release_at',
                (kind, subject, 'released', reason, at, at))
        return marker

    def markers(self):
        """返回 ``(kind, subject) -> ReleaseMarker`` 映射。"""
        from .contracts import ReleaseMarker
        result = {}
        with self.access() as sql:
            rows = sql.execute(
                'SELECT subject_kind,subject,release_at,operator,reason,revision '
                'FROM risk_overrides').fetchall()
        for kind, subject, at, operator, reason, revision in rows:
            result[(kind, subject)] = ReleaseMarker(at, kind, subject, operator, reason, revision)
        return result

    def record_sync(self, sync):
        """把"解除后再失败"的同步结果材料化到风控状态表。"""
        with self.access(write=True) as sql:
            sql.execute(
                'INSERT INTO risk_states (subject_kind,subject,state,reason,at,release_at) '
                'VALUES (?,?,?,?,?,?) ON CONFLICT(subject_kind,subject) DO UPDATE SET '
                'state=excluded.state,reason=excluded.reason,at=excluded.at,'
                'release_at=excluded.release_at',
                (sync['kind'], sync['subject'], 'controlled', sync['reason'],
                 sync['at'], sync.get('release_at')))

    def states(self):
        with self.access() as sql:
            rows = sql.execute(
                'SELECT subject_kind,subject,state,reason,at,release_at FROM risk_states '
                'ORDER BY subject_kind,subject').fetchall()
        return [{'kind': kind, 'subject': subject, 'state': state, 'reason': reason,
                 'at': at, 'release_at': release_at}
                for kind, subject, state, reason, at, release_at in rows]
