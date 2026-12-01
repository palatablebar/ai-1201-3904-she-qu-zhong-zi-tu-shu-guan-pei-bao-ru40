"""风控班次编排：裁决回执 → 复用现有配包 → 主篮 + 探索位。

本模块不重新实现检索、信号、品控、日历或排序，只在 ``Inquiry.decide``
外面加一层风险准入：主篮剔除被裁决为 CONTROLLED 或改走探索位的主体，
探索位只允许样本不足科属/种源的候选进入。
"""

from dataclasses import asdict

from ..loan_manifest.contracts import RunKey
from ..model import Request
from .adjudicate import (
    adjudicate,
    control_view,
    exploration_keys,
    main_denials,
)
from .contracts import BoardPacket, DailyPacket, ReleasePacket, window_bounds


def _key_group_map(desk, release):
    groups = desk.receipts.key_groups()
    # 当前登记是权威来源；已删除条目仍可由历史决定的 items 补全科属。
    groups.update({key: row['group'] for key, row in release.rows.items()})
    return groups


def _evaluate(desk, at, risk_raw):
    release = desk.catalog.read()
    from .contracts import RiskPolicy
    policy = RiskPolicy.parse(risk_raw, release.policy.get('risk', {}))
    events = desk.receipts.risk_events(at)
    key_group = _key_group_map(desk, release)
    markers = desk.risk.markers()
    sources, taxa, syncs = adjudicate(events, release.rows, key_group, policy, at, markers)
    return release, policy, sources, taxa, syncs


def _risk_annotation(key, group, sources, taxa):
    source = sources.get(key) or {}
    taxon = taxa.get(group) or {}
    return {
        'source_state': source.get('effective'),
        'source_verdict': source.get('computed'),
        'source_reasons': source.get('reasons', []),
        'samples': source.get('samples'),
        'failures': source.get('failures'),
        'streak': source.get('streak'),
        'taxon_state': taxon.get('effective'),
        'taxon_verdict': taxon.get('computed'),
        'taxon_reasons': taxon.get('reasons', []),
    }


def _annotate(decision, sources, taxa):
    for item in decision.get('items', []):
        item['risk'] = _risk_annotation(item['key'], item.get('group'), sources, taxa)
    return decision


def _allocate(desk, request, release, *, deny_keys=(), deny_reasons=None, allow_keys=None):
    # 延迟导入：flow 顶层装配 Desk，避免与本模块形成导入环。
    from ..flow import Inquiry
    inquiry = Inquiry(request, release, RunKey.build(request, release))
    stats = inquiry.ingest(desk.receipts)
    return inquiry.decide(stats, deny_keys=deny_keys, deny_reasons=deny_reasons,
                          allow_keys=allow_keys)


def daily_round(desk, patch):
    packet = DailyPacket.parse(patch)
    release, policy, sources, taxa, syncs = _evaluate(desk, packet.at, packet.risk)

    # "解除风控后再失败"的同步结果落账，保证之后任何入口看到的状态一致。
    for sync in syncs:
        desk.risk.record_sync(sync)

    exploration = exploration_keys(release.rows, sources, taxa)
    denials = main_denials(sources, exploration)

    request_body = dict(packet.request_body)
    request_body['at'] = packet.at
    request = Request.parse(request_body)

    main_decision = _allocate(desk, request, release,
                              deny_keys=tuple(denials), deny_reasons=denials)
    _annotate(main_decision, sources, taxa)

    explore_body = asdict(request)
    explore_body.update(packet.exploration or {})
    explore_body['at'] = packet.at
    explore_body['limit'] = policy.exploration_slots
    explore_request = Request.parse(explore_body)
    exploration_decision = _allocate(desk, explore_request, release,
                                     allow_keys=exploration)
    _annotate(exploration_decision, sources, taxa)

    controls = control_view(sources, taxa, syncs)
    main_keys = [item['key'] for item in main_decision.get('items', [])]
    explore_keys = [item['key'] for item in exploration_decision.get('items', [])]
    blocked = sorted(key for key, code in denials.items() if code == 'RISK_CONTROLLED_SOURCE')

    return {
        'at': packet.at,
        'epoch': release.epoch,
        'version': release.version,
        'clock_window': window_bounds(packet.at, policy),
        'risk_policy': policy.as_dict(),
        'status': 'ready' if main_decision.get('items') or exploration_decision.get('items')
        else 'no_match',
        # 当天可领结果（主篮条目）与探索位条目，顶层直接可取。
        'items': main_decision.get('items', []),
        'exploration_items': exploration_decision.get('items', []),
        'main_basket': main_decision,
        'exploration_slots': exploration_decision,
        'exploration': exploration_decision.get('items', []),
        'exploration_candidates': list(exploration),
        'main_keys': main_keys,
        'exploration_keys': explore_keys,
        'blocked_keys': blocked,
        'adjudication': {'sources': sources, 'taxa': taxa},
        'risk_controls': controls,
        'syncs': syncs,
        'summary': {
            'main_count': len(main_keys),
            'exploration_count': len(explore_keys),
            'controlled_sources': blocked,
            'sparse_taxa': sorted(group for group, verdict in taxa.items()
                                  if verdict['computed'] == 'EXPERIMENT'),
            'window_cleared_sources': sorted(key for key, verdict in sources.items()
                                             if verdict['disposition'] == 'window_cleared'),
            'sync_count': len(syncs),
        },
    }


def risk_board_round(desk, patch):
    packet = BoardPacket.parse(patch)
    release, policy, sources, taxa, syncs = _evaluate(desk, packet.at, packet.risk)
    return {
        'at': packet.at,
        'epoch': release.epoch,
        'version': release.version,
        'clock_window': window_bounds(packet.at, policy),
        'risk_policy': policy.as_dict(),
        'sources': sources,
        'taxa': taxa,
        'risk_controls': control_view(sources, taxa, syncs),
        'syncs_pending': syncs,
        'ledger_states': desk.risk.states(),
    }


def release_control(desk, patch):
    packet = ReleasePacket.parse(patch)
    if packet.expected_epoch is not None and desk.catalog.read().epoch != packet.expected_epoch:
        from ..model import Conflict
        raise Conflict('STALE_EPOCH')
    marker = desk.risk.release(
        kind=packet.kind, subject=packet.subject, at=packet.at,
        operator=packet.operator, reason=packet.reason, revision=packet.revision)
    return {'action': 'release', **marker}


# 便于外部按业务语汇导入的函数别名。
run_daily_round = daily_round
build_daily_basket = daily_round
adjudicate_daily = daily_round
evaluate_risk_board = risk_board_round
lift_risk_control = release_control
