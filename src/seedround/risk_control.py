"""风控裁决入口（``risk_round`` 的业务语汇别名）。

任务语汇中的"风控裁决"对应本包的 M8 实现；保留这个扁平模块名，方便
运营脚本与外部校验按 ``seedround.risk_control`` 导入核心对象。
"""

from .risk_round.adjudicate import (
    adjudicate,
    control_view,
    exploration_keys,
    main_denials,
)
from .risk_round.contracts import DailyPacket, ReleasePacket, RiskPolicy
from .risk_round.ledger import RiskLedger
from .risk_round.scenario import load_risk_sample, replay_shift
from .risk_round.service import daily_round, release_control, risk_board_round

# 业务别名：对一张当天班次包做裁决配包。
adjudicate_shift = daily_round
evaluate_board = risk_board_round
lift_control = release_control

__all__ = [
    'RiskPolicy',
    'DailyPacket',
    'ReleasePacket',
    'RiskLedger',
    'adjudicate',
    'control_view',
    'exploration_keys',
    'main_denials',
    'daily_round',
    'risk_board_round',
    'release_control',
    'adjudicate_shift',
    'evaluate_board',
    'lift_control',
    'load_risk_sample',
    'replay_shift',
]
