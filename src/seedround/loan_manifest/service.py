from collections import Counter
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3

from ..model import Conflict, ContractError, Missing, encoded
from .contracts import Exposure


INSTALL = '''
CREATE TABLE IF NOT EXISTS decisions (
    release INTEGER NOT NULL, ticket TEXT NOT NULL, at INTEGER NOT NULL,
    destination TEXT NOT NULL, token TEXT NOT NULL, contents TEXT NOT NULL,
    PRIMARY KEY(release,ticket)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS correspondence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket TEXT NOT NULL, release INTEGER NOT NULL, verified_at INTEGER NOT NULL,
    handle TEXT NOT NULL UNIQUE, outcome INTEGER NOT NULL,
    seed_key TEXT, taxon TEXT,
    FOREIGN KEY(release,ticket) REFERENCES decisions(release,ticket)
);
CREATE INDEX IF NOT EXISTS feedback_watermark ON correspondence(release,verified_at);
'''

CORRESPONDENCE_COLUMNS = {
    'seed_key': 'TEXT',
    'taxon': 'TEXT',
}


def migrate_correspondence(sql):
    """把旧的 (release,ticket) 主键回执表升级为每条回执一行。

    旧模型一张配包决定只能挂一条结果回执；失败回执按种源归因后，同一决定
    可能收回多条回执，因此改用自增主键，``handle`` 仍保证事件幂等。
    """
    columns = sql.execute('PRAGMA table_info(correspondence)').fetchall()
    names = {row[1] for row in columns}
    for name, declaration in CORRESPONDENCE_COLUMNS.items():
        if name not in names:
            sql.execute(f'ALTER TABLE correspondence ADD COLUMN {name} {declaration}')
    if 'id' in names:
        return
    sql.executescript('''
CREATE TABLE correspondence_new (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket TEXT NOT NULL, release INTEGER NOT NULL, verified_at INTEGER NOT NULL,
    handle TEXT NOT NULL UNIQUE, outcome INTEGER NOT NULL,
    seed_key TEXT, taxon TEXT,
    FOREIGN KEY(release,ticket) REFERENCES decisions(release,ticket)
);
INSERT INTO correspondence_new (ticket,release,verified_at,handle,outcome,seed_key,taxon)
    SELECT ticket,release,verified_at,handle,outcome,seed_key,taxon FROM correspondence;
DROP TABLE correspondence;
ALTER TABLE correspondence_new RENAME TO correspondence;
CREATE INDEX IF NOT EXISTS feedback_watermark ON correspondence(release,verified_at);
''')


class Files:
    def __init__(self, location):
        self.location = Path(location)
        self.location.parent.mkdir(exist_ok=True,parents=True)
        with self.access() as sql:
            sql.execute('PRAGMA journal_mode=WAL')
            sql.executescript(INSTALL)
            migrate_correspondence(sql)

    @contextmanager
    def access(self, *, write=False):
        with closing(sqlite3.connect(self.location,timeout=7,isolation_level=None)) as sql:
            sql.execute('PRAGMA foreign_keys=ON')
            if write:
                sql.execute('BEGIN IMMEDIATE')
            with sql:
                yield sql


def document(sql, epoch, nonce):
    query = 'SELECT at,destination,token,contents FROM decisions WHERE release=? AND ticket=?'
    return sql.execute(query,(epoch,nonce)).fetchone()


def previous(sql, trial):
    phase = document(sql,trial.epoch,trial.request_id)
    if not phase:
        return None
    *_, check, response = phase
    if check!=trial.request_hash:
        raise Conflict('REUSED_REQUEST_ID')
    return json.loads(response)


class Receipts:
    def __init__(self, area):
        self.data = Files(area)

    def save(self, request, channel, reply):
        payload = {'run':request.request_id,'version':request.version,'epoch':request.epoch,**reply}
        with self.data.access(write=True) as sql:
            inserted = sql.execute('INSERT INTO decisions VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING',
                                   (request.epoch,request.request_id,request.at,channel,request.request_hash,encoded(payload)))
            if not inserted.rowcount:
                return previous(sql,request)
        return payload

    def replay(self, request):
        with self.data.access() as sql:
            return previous(sql,request)

    def record_outcome(self, payload):
        result = Exposure.parse(payload)
        with self.data.access(write=True) as store:
            related = document(store,result.epoch,result.run)
            if not related:
                raise Missing('EXPOSURE_NOT_FOUND')
            arrival, destination, _, _ = related
            if result.at<arrival:
                raise ContractError('OUTCOME_PRECEDES_REQUEST')
            state = (result.run,result.epoch,result.at,result.event,int(result.failed),
                     result.key,result.taxon)
            written = store.execute(
                'INSERT INTO correspondence (ticket,release,verified_at,handle,outcome,seed_key,taxon) '
                'VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING', state).rowcount
            if not written:
                former = store.execute(
                    'SELECT ticket,release,verified_at,handle,outcome,seed_key,taxon '
                    'FROM correspondence WHERE handle=?',(result.event,)).fetchone()
                if former != state:
                    raise Conflict('OUTCOME_ALREADY_RECORDED')
        return {'event':result.event,'duplicate':not written,'route':destination}

    def risk_events(self, cutoff):
        """All failure receipts at or before the shift cutoff, across activations.

        Returns attributed and unattributed rows; the adjudication engine decides
        which rows can be bound to a seed source (key) or taxon (group).
        """
        with self.data.access() as store:
            rows = store.execute(
                'SELECT handle,verified_at,outcome,seed_key,taxon,ticket,release '
                'FROM correspondence WHERE verified_at<? ORDER BY verified_at,handle',
                (cutoff,)).fetchall()
        return [{'event':handle,'at':when,'failed':bool(failed),'key':seed_key,
                 'taxon':taxon,'run':ticket,'epoch':release}
                for handle,when,failed,seed_key,taxon,ticket,release in rows]

    def key_groups(self):
        """Key -> group declarations carried by already-saved decisions."""
        groups = {}
        with self.data.access() as store:
            rows = store.execute('SELECT contents FROM decisions').fetchall()
        for (contents,) in rows:
            try:
                payload = json.loads(contents)
            except (ValueError, TypeError):
                continue
            for item in payload.get('items', ()):
                key = item.get('key')
                group = item.get('group')
                if isinstance(key, str) and isinstance(group, str):
                    groups.setdefault(key, group)
        return groups

    def observations(self, version, start, cutoff):
        command = '''SELECT destination,count(*),sum(outcome) FROM correspondence c JOIN decisions d
                     ON c.release=d.release AND c.ticket=d.ticket WHERE c.release=? AND c.verified_at>=?
                     AND c.verified_at<? GROUP BY destination'''
        with self.data.access() as store:
            reported = store.execute(command,(version,start,cutoff)).fetchall()
        return {label:{'total':records,'failed':issues} for label,records,issues in reported}

    def summary(self, sequence):
        aggregate = Counter()
        routes = Counter()
        with self.data.access() as state:
            for label,contents in state.execute('SELECT destination,contents FROM decisions WHERE release=?',(sequence,)):
                routes[label] += 1
                aggregate.update(json.loads(contents).get('filtered',{}))
        return {'requests':routes.total(),'routes':dict(routes),'filtered':dict(aggregate)}

    def recall_decision(self, epoch, ticket):
        with self.data.access() as db:
            old = document(db,epoch,ticket)
            if old is None:
                raise Missing('RUN_NOT_FOUND')
        moment, lane, digest, data = old
        return {'at':moment,'route':lane,'run':ticket,'epoch':epoch,'response':json.loads(data)}

    def timeline(self, version, after, limit):
        with self.data.access() as db:
            stored = db.execute('SELECT ticket,at,destination FROM decisions WHERE release=? AND at>=? ORDER BY at,ticket LIMIT ?',
                                (version,after,limit)).fetchall()
        return [{'run':ticket,'route':name,'at':timestamp} for ticket,timestamp,name in stored]
