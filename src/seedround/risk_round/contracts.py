"""M8 出苗失败回执风控裁决。

把 loan_manifest 收回的出苗失败回执按种源（key）与科属（group）聚合，
依据样本量、连续失败与窗口滑出三个轴裁决，再复用 M2–M5/M7 的现有配包
产出当天主篮与探索位。
"""

from dataclasses import asdict, dataclass
from typing import Mapping

from ..model import guarantee, identifier, integer, mapping, number, text


@dataclass(frozen=True)
class RiskPolicy:
    """裁决阈值。所有时间均为同一时钟的整数秒，窗口为左闭右开。"""

    window_seconds: int = 86400
    min_samples: int = 3
    streak_limit: int = 2
    failure_rate: float = 0.6
    min_failures: int = 2
    exploration_slots: int = 2

    @classmethod
    def parse(cls, raw, base=None):
        settings = mapping(raw or {}, 'risk policy')
        merged = dict(base or {})
        if not isinstance(base, Mapping):
            merged = {}
        merged.update(settings)
        return cls(
            window_seconds=integer(merged.get('window_seconds', 86400), 'risk.window_seconds', 60, 604800),
            min_samples=integer(merged.get('min_samples', 3), 'risk.min_samples', 1, 100),
            streak_limit=integer(merged.get('streak_limit', 2), 'risk.streak_limit', 1, 20),
            failure_rate=number(merged.get('failure_rate', 0.6), 'risk.failure_rate', 0.01, 1.0),
            min_failures=integer(merged.get('min_failures', 2), 'risk.min_failures', 1, 100),
            exploration_slots=integer(merged.get('exploration_slots', 2),
                                      'risk.exploration_slots', 1, 10),
        )

    def as_dict(self):
        return asdict(self)


REQUEST_FIELDS = frozenset({
    'query', 'at', 'region', 'actor', 'roles', 'facets',
    'follow_up', 'limit', 'request_id', 'cursor',
})


@dataclass(frozen=True)
class DailyPacket:
    """当天班次包：裁决截止时钟 + 现有配包请求 + 风控阈值。

    既支持嵌套 ``{"at":..,"request":{...},"risk":{...}}``，也支持把请求
    字段平铺在顶层；``anchor``/``events``/``release`` 等重放辅助字段会被
    忽略，由 ``risk_round.scenario`` 使用。
    """

    at: int
    request_body: Mapping
    risk: Mapping
    exploration: Mapping

    @classmethod
    def parse(cls, body):
        data = mapping(body, 'daily shift')
        at = integer(data.get('at'), 'at')
        request_body = data.get('request')
        if request_body is None:
            request_body = {key: value for key, value in data.items() if key in REQUEST_FIELDS}
        mapping(request_body, 'daily.request')
        guarantee(bool(request_body), 'request', 'REQUEST_REQUIRED')
        risk = data.get('risk') or {}
        mapping(risk, 'risk')
        exploration = data.get('exploration') or {}
        mapping(exploration, 'exploration')
        return cls(at, request_body, risk, exploration)


@dataclass(frozen=True)
class ReleasePacket:
    """人工解除风控的操作单。"""

    at: int
    kind: str
    subject: str
    operator: str
    reason: str
    revision: int | None
    expected_epoch: int | None

    @classmethod
    def parse(cls, body):
        data = mapping(body, 'risk release')
        at = integer(data.get('at'), 'at')
        kind = data.get('kind', 'source')
        guarantee(kind in ('source', 'taxon'), 'kind', 'RISK_SUBJECT_KIND')
        subject = data.get('subject')
        if subject is None:
            subject = data.get('key')
        subject = identifier(subject, 'subject')
        operator = identifier(data.get('operator', 'desk'), 'operator')
        reason = text(data.get('reason', ''), 'reason', 160, blank=True) or 'operator release'
        revision = data.get('revision')
        if revision is not None:
            revision = integer(revision, 'revision', 1)
        expected_epoch = data.get('expected_epoch')
        if expected_epoch is not None:
            expected_epoch = integer(expected_epoch, 'expected_epoch')
        return cls(at, kind, subject, operator, reason, revision, expected_epoch)


@dataclass(frozen=True)
class ReleaseMarker:
    """台账中当前生效的解除覆盖。"""

    release_at: int
    kind: str
    subject: str
    operator: str
    reason: str
    revision: int


@dataclass(frozen=True)
class BoardPacket:
    """只裁决、不配包的看板请求。"""

    at: int
    risk: Mapping

    @classmethod
    def parse(cls, body):
        data = mapping(body, 'risk board')
        at = integer(data.get('at'), 'at')
        risk = data.get('risk') or {}
        mapping(risk, 'risk')
        return cls(at, risk)


def window_bounds(at, policy):
    start = max(0, at - policy.window_seconds)
    return {'start': start, 'end': at, 'window_seconds': policy.window_seconds}
