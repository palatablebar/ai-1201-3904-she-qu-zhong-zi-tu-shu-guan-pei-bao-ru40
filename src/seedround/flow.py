from dataclasses import asdict, dataclass, replace
from pathlib import Path

from .model import Candidate, Conflict, Missing, Request, identifier, integer
from .seed_editions.service import Catalog
from .garden_facets.service import compile_index, inspect_query
from .sowing_proximity.service import distribution, epoch_horizon, validate as validate_signal
from .kit_check.service import available, validate as validate_gate
from .variety_basket.service import choose_with_metrics, validate as validate_display
from .loan_manifest.contracts import RunKey, rolling_funnel
from .loan_manifest.service import Receipts
from .growing_calendar.service import assess, validate as validate_field
from .risk_round.ledger import RiskLedger
from .risk_round.service import daily_round, release_control, risk_board_round


@dataclass
class Inquiry:
    request: Request
    release: object
    receipt: RunKey

    def ingest(self, journal):
        window = epoch_horizon(self.release,self.request.at)
        return journal.observations(self.receipt.epoch,window['first_observation'],window['before'])

    def decide(self, stats, *, deny_keys=(), deny_reasons=None, allow_keys=None):
        permitted, filtered = available(self.release,self.request)
        if allow_keys is not None:
            allowed = set(allow_keys)
            for key in list(permitted):
                if key not in allowed:
                    filtered['RISK_OUTSIDE_EXPLORATION_SLOT'] = filtered.get(
                        'RISK_OUTSIDE_EXPLORATION_SLOT', 0) + 1
                    permitted.pop(key)
        reasons = deny_reasons or {}
        for key in deny_keys:
            if key in permitted:
                code = reasons.get(key, 'RISK_CONTROLLED_SOURCE')
                filtered[code] = filtered.get(code, 0) + 1
                del permitted[key]
        local = replace(self.release,rows=permitted)
        candidates, receipt = inspect_query(local,self.request)
        route, evidence, weights = distribution(local,self.request,candidates,stats)
        checked, field = assess(local,self.request,evidence,route)
        for code in field:
            filtered[code] = field[code]+filtered.get(code,0)
        screen = choose_with_metrics(local,self.request,route,checked)
        certificate = dict(digest=self.release.digest,at=self.request.at,search=receipt,recalled=len(candidates),
                           route=route.lane,experiment=route.experiment,bucket=route.bucket,route_reason=route.reason)
        return dict(screen,**certificate,filtered=filtered,signals=asdict(weights),observation_window=epoch_horizon(local,self.request.at))


class Desk:
    def __init__(self, root):
        directory = Path(root)
        self.catalog = Catalog(directory/'field.db',self.compile)
        self.receipts = Receipts(directory/'service.db')
        self.risk = RiskLedger(directory/'risk.db')

    def daily(self, patch):
        """当天班次：失败回执裁决 + 现有配包 → 主篮与探索位。"""
        return daily_round(self, patch)

    # 入口别名，方便运营脚本按业务语汇调用。
    daily_basket = daily
    triage = daily
    daily_shift = daily

    def risk_board(self, patch):
        """只裁决不选篮的风控看板。"""
        return risk_board_round(self, patch)

    risk_status = risk_board
    adjudicate = risk_board
    risk_triage = risk_board
    evaluate_risk = risk_board

    def risk_release(self, patch):
        """人工解除种源/科属风控；解除后再失败由 daily 裁决同步回控。"""
        return release_control(self, patch)

    release_risk = risk_release
    lift_risk_control = risk_release

    @staticmethod
    def compile(items, settings, previous, pending):
        for component in [validate_signal,validate_gate,validate_display,validate_field]:
            component(settings)
        return compile_index(items,settings,previous,pending)

    def find(self, body):
        request = Request.parse(body)
        retries = 3
        while retries:
            release = self.catalog.read()
            key = RunKey.build(request,release)
            query = Inquiry(request,release,key)
            outcome = self.receipts.replay(key)
            if outcome is None:
                finding = query.decide(query.ingest(self.receipts))
                outcome = self.receipts.save(query.receipt,finding['route'],finding)
            if self.catalog.read().epoch != key.epoch:
                retries -= 1
                continue
            return outcome
        raise Conflict('CATALOG_MOVED_DURING_REQUEST')

    def status(self):
        opened = self.catalog.read()
        return {'status':'ok',**{name:getattr(opened,name) for name in ('version','epoch','digest')}}

    def activity(self):
        state = self.status()
        return {'head':state,'history':self.catalog.history(),'generation':self.catalog.release_info(state['version']),
                'observations':self.receipts.summary(state['epoch']),'recent':self.receipts.timeline(state['epoch'],0,20)}

    def funnel(self, request):
        latest = self.catalog.read()
        timestamp = integer(request.get('at'),'report cutoff')
        active = integer(request.get('epoch',latest.epoch),'activation')
        return {'epoch':active,'at':timestamp,'windows':rolling_funnel(self.receipts,active,timestamp)}

    def citation(self, patch):
        request = Request.parse(patch)
        book = self.catalog.read()
        current = integer(patch.get('version'),'release version',1)
        if current != book.version:
            raise Conflict('CITATION_GENERATION_EXPIRED')
        accessible, _ = available(book,request)
        doc = identifier(patch.get('document'),'document')
        expected = integer(patch.get('revision'),'document revision',1)
        found = accessible.get(doc)
        if found is None or expected != found['revision']:
            raise Missing('NO_CURRENT_CITATION')
        result, _ = assess(book,request,[Candidate(doc,found,1)],None)
        if not result:
            raise Missing('NO_CURRENT_CITATION')
        span = found['body']
        start = integer(patch.get('start'),'excerpt starts',0,len(span))
        end = integer(patch.get('end'),'excerpt ends',start+1,len(span))
        if self.catalog.read().epoch != book.epoch:
            raise Conflict('CATALOG_MOVED_DURING_REQUEST')
        return {'document':doc,'version':current,'revision':expected,'quote':span[start:end]}
