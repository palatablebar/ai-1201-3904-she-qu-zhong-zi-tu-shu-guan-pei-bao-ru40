"""失败回执裁决引擎（纯函数，无 IO）。

三个裁决轴：

1. 样本是否足够 —— 窗口内回执数达到 ``RiskPolicy.min_samples`` 才允许
   作出"判死"级的 CONTROL；样本不足且出现失败时一律走 EXPERIMENT，
   一次失败不能把实验科属/种源踢出配包。
2. 失败是否连续 —— 窗口末端的连续失败条数达到 ``streak_limit``，或证据
   充分且失败率持续越过 ``failure_rate``，即"持续越界"，种源不得留在主篮。
3. 事故是否滑出窗口 —— 窗口为左闭右开 ``[at-window, at)``；最近一次失败
   也早于窗口起点时，事故视为滑出，不再支撑风控。

人工解除风控（release 标记）是操作员覆盖：解除后、没有更新的失败回执时
种源回到主篮；解除时刻之后只要再出现一条失败，覆盖立即失效并重新
CONTROLLED（主篮与风控状态在同一次裁决中同步）。
"""

# 证据裁决（只看回执与阈值）
CONTROL = 'CONTROL'
EXPERIMENT = 'EXPERIMENT'
WATCH = 'WATCH'
CLEAR = 'CLEAR'
INACTIVE = 'INACTIVE'

# 生效状态（叠加人工风控台账后）
CONTROLLED = 'controlled'
RELEASED = 'released'
EXPLORATION = 'exploration'
OBSERVE = 'observe'
CLEAR_STATE = 'clear'

# 配包处置
BLOCKED = 'main_blocked'
EXPLORE = 'exploration'
WATCH_MAIN = 'main_watch'
RELEASED_MAIN = 'released_main'
WINDOW_CLEARED = 'window_cleared'
MAIN_ELIGIBLE = 'main_eligible'

DENY_CONTROLLED = 'RISK_CONTROLLED_SOURCE'
DENY_EXPLORATION = 'RISK_SPARSE_EVIDENCE'


def window_stats(events, at, window_seconds):
    """聚合单个主体在裁决窗口内的回执。"""
    start = max(0, at - window_seconds)
    inside = sorted(
        (event for event in events if start <= event['at'] < at),
        key=lambda event: (event['at'], str(event.get('event', ''))),
    )
    failures = sum(1 for event in inside if event['failed'])
    streak = 0
    for event in reversed(inside):
        if event['failed']:
            streak += 1
        else:
            break
    inside_failure_times = [event['at'] for event in inside if event['failed']]
    all_failure_times = [event['at'] for event in events if event['failed']]
    latest_failure = max(inside_failure_times, default=None)
    latest_any = max((event['at'] for event in inside), default=None)
    slid_out = bool(all_failure_times and max(all_failure_times) < start)
    return {
        'window_start': start,
        'samples': len(inside),
        'failures': failures,
        'successes': len(inside) - failures,
        'error_rate': round(failures / len(inside), 6) if inside else None,
        'streak': streak,
        'last_failure_at': latest_failure,
        'last_event_at': latest_any,
        'incident_slid_out': slid_out,
    }


def _subject_events(events, kind, subject, key_group):
    """把回执绑定到种源 key 或科属 group。"""
    bound = []
    for event in events:
        key = event.get('key')
        taxon = event.get('taxon')
        if kind == 'source':
            if key == subject:
                bound.append(event)
        else:
            group = taxon if taxon is not None else key_group.get(key)
            if group == subject:
                bound.append(event)
    return bound


def _verdict(kind, subject, events, policy, at, marker):
    stats = window_stats(events, at, policy.window_seconds)
    sufficient = stats['samples'] >= policy.min_samples
    rate_breach = (
        sufficient
        and stats['failures'] >= policy.min_failures
        and stats['error_rate'] is not None
        and stats['error_rate'] >= policy.failure_rate
    )
    persistent = stats['streak'] >= policy.streak_limit or rate_breach

    reasons = []
    if stats['samples'] == 0:
        computed = INACTIVE
        reasons.append('NO_RECEIPT_IN_WINDOW')
    elif sufficient and persistent:
        computed = CONTROL
        reasons.append('SUFFICIENT_SAMPLES')
        if stats['streak'] >= policy.streak_limit:
            reasons.append('CONSECUTIVE_FAILURES')
        if rate_breach:
            reasons.append('FAILURE_RATE_ABOVE_LIMIT')
    elif not sufficient and stats['failures'] > 0:
        # 样本不足：哪怕只有一次失败，也不能判死；转探索位观察。
        computed = EXPERIMENT
        reasons.append('INSUFFICIENT_SAMPLES')
        reasons.append('SINGLE_FAILURE_CANNOT_CONDEMN')
    elif stats['streak'] > 0:
        computed = WATCH
        reasons.append('FAILURES_BELOW_CONTROL_THRESHOLD')
    else:
        computed = CLEAR
        reasons.append('NO_FAILURE_IN_WINDOW')

    if stats['incident_slid_out']:
        reasons.append('INCIDENT_SLID_OUT_OF_WINDOW')

    post_release_failure = False
    sync = None
    if marker is not None:
        post_release_failure = any(
            event['failed'] and event['at'] > marker.release_at for event in events
        )

    if marker is not None and post_release_failure:
        effective = CONTROLLED
        disposition = BLOCKED
        deny = DENY_CONTROLLED if kind == 'source' else None
        reasons.append('FAILURE_AFTER_RELEASE')
        sync = {
            'kind': kind, 'subject': subject, 'from': RELEASED, 'to': CONTROLLED,
            'reason': 'POST_RELEASE_FAILURE', 'release_at': marker.release_at,
            'failure_at': max(event['at'] for event in events
                              if event['failed'] and event['at'] > marker.release_at),
            'at': at, 'operator': marker.operator,
        }
    elif marker is not None and computed == CONTROL:
        # 人工解除仍然有效：解除后没有新的失败，主篮恢复该种源。
        effective = RELEASED
        disposition = RELEASED_MAIN
        deny = None
        reasons.append('RISK_CONTROL_RELEASED_BY_OPERATOR')
    elif computed == CONTROL:
        effective = CONTROLLED
        disposition = BLOCKED
        deny = DENY_CONTROLLED if kind == 'source' else None
    elif computed == EXPERIMENT:
        effective = EXPLORATION
        disposition = EXPLORE
        deny = DENY_EXPLORATION if kind == 'source' else None
    elif computed == WATCH:
        effective = OBSERVE
        disposition = WATCH_MAIN
        deny = None
    elif computed == INACTIVE and stats['incident_slid_out']:
        effective = CLEAR_STATE
        disposition = WINDOW_CLEARED
        deny = None
    else:
        effective = CLEAR_STATE
        disposition = MAIN_ELIGIBLE
        deny = None

    verdict = {
        'kind': kind,
        'subject': subject,
        'computed': computed,
        'effective': effective,
        'disposition': disposition,
        'deny_code': deny,
        'evidence_sufficient': sufficient,
        'persistent': persistent,
        'post_release_failure': post_release_failure,
        'release_at': getattr(marker, 'release_at', None),
        'release_operator': getattr(marker, 'operator', None),
        'reasons': reasons,
        **stats,
    }
    return verdict, sync


def adjudicate(events, rows, key_group, policy, at, markers):
    """裁决当前登记中的全部种源与科属，以及回执里出现的新主体。

    返回 ``(sources, taxa, syncs)``：两个 ``主体 -> 裁决字典`` 映射与
    本次需要落账的"解除后再失败"同步记录。
    """
    source_subjects = set(rows)
    taxon_subjects = {row['group'] for row in rows.values()}
    for event in events:
        if event.get('key'):
            source_subjects.add(event['key'])
        if event.get('taxon'):
            taxon_subjects.add(event['taxon'])
        if event.get('key') and key_group.get(event['key']):
            taxon_subjects.add(key_group[event['key']])
    taxon_subjects.discard(None)

    sources, taxa, syncs = {}, {}, []
    for key in sorted(source_subjects):
        marker = markers.get(('source', key))
        events_for = _subject_events(events, 'source', key, key_group)
        verdict, sync = _verdict('source', key, events_for, policy, at, marker)
        verdict['taxon'] = rows.get(key, {}).get('group') or key_group.get(key)
        sources[key] = verdict
        if sync:
            syncs.append(sync)

    for group in sorted(taxon_subjects):
        marker = markers.get(('taxon', group))
        events_for = _subject_events(events, 'taxon', group, key_group)
        verdict, sync = _verdict('taxon', group, events_for, policy, at, marker)
        taxa[group] = verdict
        if sync:
            syncs.append(sync)

    return sources, taxa, syncs


def exploration_keys(rows, sources, taxa):
    """探索位候选：自身证据不足的种源，或属于样本不足科属的全部种源。

    已被证据充分裁决 CONTROLLED 的种源（含解除后复发）永远不进探索位，
    避免劣种借探索通道回流。
    """
    keys = []
    for key, row in sorted(rows.items()):
        source = sources.get(key)
        taxon = taxa.get(row['group'])
        controlled = bool(source and source['effective'] == CONTROLLED)
        if controlled:
            continue
        sparse_source = bool(source and source['computed'] == EXPERIMENT)
        sparse_taxon = bool(taxon and taxon['computed'] == EXPERIMENT)
        if sparse_source or sparse_taxon:
            keys.append(key)
    return tuple(keys)


def main_denials(sources, exploration):
    """主篮剔除表：硬风控种源 + 改走探索位的稀疏证据种源。"""
    denials = {}
    for key, verdict in sources.items():
        if verdict['disposition'] == BLOCKED and verdict['deny_code']:
            denials[key] = verdict['deny_code']
    for key in exploration:
        denials.setdefault(key, DENY_EXPLORATION)
    return denials


def control_view(sources, taxa, syncs):
    """风控状态视图：只列出处于 controlled/released 的种源与科属。"""
    sync_index = {(item['kind'], item['subject']): item for item in syncs}
    controls = []
    for kind, table in (('source', sources), ('taxon', taxa)):
        for subject, verdict in sorted(table.items()):
            if verdict['effective'] not in (CONTROLLED, RELEASED):
                continue
            entry = {
                'kind': kind,
                'subject': subject,
                'state': verdict['effective'],
                'computed': verdict['computed'],
                'reason': verdict['reasons'][-1] if verdict['reasons'] else '',
                'samples': verdict['samples'],
                'failures': verdict['failures'],
                'streak': verdict['streak'],
                'error_rate': verdict['error_rate'],
                'last_failure_at': verdict['last_failure_at'],
                'incident_slid_out': verdict['incident_slid_out'],
                'release_at': verdict['release_at'],
                'post_release_failure': verdict['post_release_failure'],
            }
            sync = sync_index.get((kind, subject))
            if sync:
                entry['sync'] = sync
            controls.append(entry)
    return controls
