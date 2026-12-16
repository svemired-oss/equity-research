import os, sys, yaml
p=sys.argv[1]+'/decisions.yaml'; d=yaml.safe_load(open(p))
for k,v in d['params'].items():
    if 'reason' in v and 'draft default' in str(v['reason']):
        v['reason']=f"{v['base'][0]:.1%}: test call"
    if 'bull' in v:
        v['reason']+=' spread test'
st=d['set']
st['cost_of_equity.sp500'].update(horizon='5y',growth_basis='lteg',growth_quote='LTEG 12.0%',growth_asof='2026-12-01')
st['cost_of_equity.forward_beta'].update(horizon='5y')
st['cost_of_equity.lead_reason']='test'
st['cost_of_equity.erp_today']={'value':0.0462,'asof':sys.argv[2] if len(sys.argv)>2 else '2026-12-01','source':'S13'}
st['cost_of_equity.analyst_range']={'estimates':[{'who':'alphaspread','value':0.071,'kind':'ke','asof':'2026-12-01','source':'S13'},{'who':'valueinvesting.io','value':0.083,'kind':'ke','asof':'2026-12-01','source':'S13'}]}
st['dcf.terminal_growth_reason']='2.5%: test'
r=st['dcf.terminal_return_on_equity']
if r.get('value') is None:      # v1.22: Caterpillar's draft has no anchor; a stand-in so the pack builds end to end in tests
    r['value']=0.25; r['source']=r.get('source') or st['cost_of_equity.erp_today']['source']
r['reason']=f"{r['value']:.1%}: test"; r['default_value']=0.99
st['revenue.driver_reason']='test: no volume disclosed'
yaml.safe_dump(d,open(p,'w'),sort_keys=False,width=140)
# v1.16 slots
d=yaml.safe_load(open(p)); st=d['set']
st['cost_of_equity.erp_today']['quote']='Implied ERP on December 1, 2026 = 4.62 % (Trailing 12 month, with adjusted payout); 3.97% (Trailing 12 month cash yield)'
for v in (st.get('company.guidance') or {}).values(): v['found']=False
for x in st.get('dcf.non_operating_assets') or []:
    x.update(include=False, earnings_in_forecast=True, reason='test: equity income is a forecast line')
st['income_statement.year1_net_income_reason']='test: about flat on last year'
yaml.safe_dump(d,open(p,'w'),sort_keys=False,width=140)
# v2.5.1: a payer's Cover dividend is the newest declaration, cited to a primary source (a test stand-in: the draft's
# own SEC source, declared 30 days before the valuation date, a quarter of the last dividend per share)
import datetime as _dt
dr=yaml.safe_load(open(sys.argv[1]+'/model.draft.yaml'))
dps=(dr.get('equity') or {}).get('last_dividend_per_share')
if dps:
    sec=next((x['id'] for x in dr.get('sources') or [] if 'sec.gov' in str(x.get('url',''))), 'S1')
    vd=str(dr['company'].get('valuation_date','today'))
    try: v0=_dt.date.fromisoformat(vd[:10])
    except ValueError: v0=_dt.date.today()
    d=yaml.safe_load(open(p))
    # v2.5.3: never below what the latest 10-Q quarter declared (the checker compares the two)
    _here = os.path.dirname(os.path.abspath(__file__))
    for _c in (os.environ.get('SKILL_SCRIPTS', ''), os.path.join(_here, '..', 'equity-research', 'scripts'),
               os.path.join(_here, '..', 'plugin', 'skills', 'equity-research', 'scripts')):
        if _c and os.path.exists(os.path.join(_c, 'verify_model.py')):
            sys.path.insert(0, _c)
            break
    try:
        import verify_model as _V
        fq, _ = _V.filing_dividend(dr, 4)
    except Exception:
        fq = None
    per = round(max(dps / 4, fq or 0), 4)
    d['set']['cover.dividend_declaration']={'per_payment':per,'payments_per_year':4,
        'declared':(v0-_dt.timedelta(days=30)).isoformat(),'source':sec}
    yaml.safe_dump(d,open(p,'w'),sort_keys=False,width=140)
