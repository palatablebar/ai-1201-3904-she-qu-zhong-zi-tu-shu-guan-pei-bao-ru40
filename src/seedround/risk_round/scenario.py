"""风控班次的可重放场景：发布登记 → 每条回执挂一个配包决定 → 收回回执
→ 人工解除 → 当天裁决配包。

M6 的 correspondence 以 (activation epoch, run) 为主键，一张配包决定对应
一条结果回执；因此场景为每条失败回执创建一个独立 run（同一班次、同一查询
模板、不同 request_id），回执再通过 ``key``/``taxon`` 归因到种源与科属。

``risk-demo`` 命令与回归测试共用本模块，保证文档示例与测试的裁决口径一致。
所有时间戳来自 ``sample_data/risk/shift.json``，不依赖墙钟，适合班次重放。
"""

import json
from pathlib import Path

from ..model import Request


RISK_SAMPLE_DIR = Path(__file__).resolve().parents[3] / 'sample_data' / 'risk'


def load_risk_sample(name):
    return json.loads((RISK_SAMPLE_DIR / name).read_text(encoding='utf-8'))


def replay_shift(desk, packet=None, *, register=None):
    """在给定 Desk（通常指向临时目录）上重放完整风控班次并返回裁决结果。"""
    packet = packet if packet is not None else load_risk_sample('shift.json')
    register = register if register is not None else load_risk_sample('register.json')

    publication = desk.catalog.promote(register)
    template = dict(packet['anchor'])
    # 模板本身先过一遍契约校验，失败时给出与线上一致的错误。
    Request.parse(template)

    runs = []
    outcomes = []
    for event in packet.get('events', []):
        run_id = f"risk-run-{event['event']}"
        run_body = dict(template, request_id=run_id)
        decision = desk.find(run_body)
        receipt = dict(event)
        receipt['run'] = run_id
        receipt['epoch'] = decision['epoch']
        outcomes.append(desk.receipts.record_outcome(receipt))
        runs.append({'request_id': run_id, 'epoch': decision['epoch'],
                     'version': decision['version'],
                     'items': [item['key'] for item in decision.get('items', [])]})

    release_reply = None
    if packet.get('release'):
        release_reply = desk.risk_release(dict(packet['release']))

    daily = desk.daily(packet)
    return {
        'publication': publication,
        'anchor_template': {key: template.get(key) for key in ('query', 'at', 'facets', 'limit')},
        'runs': runs,
        'outcomes': outcomes,
        'release': release_reply,
        'daily': daily,
    }
