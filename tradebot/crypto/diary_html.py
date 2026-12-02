"""Дневник трейдера веб-страницей по образцу TradersDiaries (просьба Станислава и Сергея 02.12.2026).

TradersDiaries (CScalp) берёт сделки только с биржи по ключу «только чтение» и не принимает файлы, а наша крипта
бумажная — на бирже её нет. Поэтому сервер сам собирает такую же страницу и шлёт её файлом в Telegram:
кривая прибыли закрытых сделок за период, доля плюсовых, лонг/шорт, оборот, комиссии; открытые позиции;
сделки по неделям и дням; у каждой сделки график свечей с точками входа и выхода, список исполнений
и комментарий: обоснование бота, решение мозга, причина выхода, урок разбора.

Страница — один HTML-файл без внешних библиотек и без ключей: открывается в браузере телефона и без сети,
посмотреть можно, изменить ничего нельзя. Данные — база закрытых сделок tradedb (index.csv построчно + JSON сделки).
"""
from __future__ import annotations

import csv
import html
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

NAMES = {"grid": "Сетка", "trend": "Тренд", "breakout": "Пробой", "ladder": "Лесенка"}


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _ts(s: str) -> int:
    try:
        t = datetime.fromisoformat((s or "").replace("Z", "+00:00"))
    except ValueError:
        return 0
    return int((t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp())


def trades(state_dir: Path, days: int, now: float) -> list[dict]:
    """Закрытые сделки основного счёта за период из tradedb: компактно, свечи только вокруг сделки."""
    from .tradedb import folder, path_for
    since = now - days * 86400
    out = []
    try:
        fh = (folder(state_dir) / "index.csv").open(newline="", errors="replace")
    except OSError:
        return out
    with fh:
        for r in csv.DictReader(fh):
            t = _ts(r.get("close_utc", ""))
            if not t or t < since:
                continue
            try:
                rec = json.loads(path_for(state_dir, r["id"], t).read_text())
            except (OSError, ValueError, KeyError):
                rec = {}
            t0 = _ts(rec.get("open_utc") or "") or t - int(_f(r.get("hold_h")) * 3600)
            bars = (rec.get("bars_1h") or {})
            allb = [b for b in (bars.get("before") or []) + (bars.get("after") or []) if isinstance(b, list) and len(b) >= 5]
            win = [b for b in allb if t0 - 24 * 3600 <= b[0] <= t + 6 * 3600][-80:]
            les = rec.get("lesson") or {}
            rv = rec.get("brain_review") or {}
            out.append({
                "id": r.get("id"), "bot": NAMES.get(r.get("bot"), r.get("bot")), "botid": r.get("bot"),
                "coin": r.get("coin"), "side": r.get("side"), "open": t0, "close": t,
                "hold_h": _f(r.get("hold_h")), "pnl": _f(r.get("pnl")), "pnl_pct": _f(r.get("pnl_pct")),
                "fee": _f(r.get("fees")), "usd": _f(r.get("usd_max")),
                "turn": sum(_f(x.get("usd")) for x in rec.get("fills") or []) or 2 * _f(r.get("usd_max")),
                "reason_in": rec.get("reason_in") or r.get("reason_in", ""), "brain_in": rec.get("brain_in") or r.get("brain_in", ""),
                "reason_out": rec.get("reason_out") or r.get("reason_out", ""),
                "lesson": les.get("lesson", ""), "apply": les.get("apply", ""),
                "review": rv.get("verdict", ""), "review_main": rv.get("main", ""),
                "fills": [{"t": _ts(x.get("time_utc", "")), "action": x.get("action", ""), "side": x.get("side", ""),
                           "price": _f(x.get("price")), "usd": _f(x.get("usd")), "fee": _f(x.get("fee")),
                           "result": _f(x.get("result_usd"))} for x in rec.get("fills") or []],
                "bars": win,
                "regime": {1: "рост", -1: "падение", 0: "боковик"}.get((rec.get("context") or {}).get("regime"), "н/д"),
                "decision": rec.get("decision_id", ""),
                "tags": [t for t in (les.get("tags") or []) if isinstance(t, str)],
            })
    out.sort(key=lambda x: x["close"])
    return out


def open_positions(eng) -> list[dict]:
    """Открытые позиции основного счёта с нереализованным итогом и обоснованием входа."""
    out = []
    try:
        with eng.lock:
            for b, s in eng.account.sleeves.items():
                for c, pos in s.positions.items():
                    if pos.qty and c in eng.prices:
                        px = eng.prices[c]
                        out.append({"bot": NAMES.get(b, b), "botid": b, "coin": c, "side": "лонг" if pos.qty > 0 else "шорт",
                                    "usd": abs(pos.qty) * px, "avg": pos.avg, "price": px,
                                    "upnl": pos.qty * (px - pos.avg), "upnl_pct": (px / pos.avg - 1) * (1 if pos.qty > 0 else -1)
                                    if pos.avg else 0.0, "why": ""})
    except Exception:  # noqa: BLE001 — страница не должна мешать торговле
        return out
    want = {(p["botid"], p["coin"]) for p in out}
    why = {}
    try:
        with (Path(eng.cfg.state_dir) / "trades.csv").open(newline="", errors="replace") as fh:
            for r in csv.DictReader(fh):
                k = (r.get("bot"), r.get("coin"))
                if k in want and r.get("action") == "открыта":
                    why[k] = r.get("reason", "")
    except OSError:
        pass
    for p in out:
        p["why"] = why.get((p["botid"], p["coin"]), "")
    return out


def render(state_dir: Path, positions: list[dict], equity: float | None = None, capital: float = 10000.0,
           days: int = 30, now: float | None = None) -> str:
    now = now or datetime.now(timezone.utc).timestamp()
    data = {"trades": trades(Path(state_dir), days, now), "positions": positions, "equity": equity,
            "capital": capital, "days": days, "made": now}
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    made = datetime.fromtimestamp(now, timezone.utc) + timedelta(hours=3)
    return PAGE.replace("__DATA__", blob).replace("__MADE__", html.escape(f"{made:%d.%m.%Y %H:%M} по Минску"))


PAGE = r"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Дневник трейдера Mercury</title>
<style>
:root{color-scheme:dark;--bg:#131722;--panel:#1e222d;--line:#2a2e39;--fg:#d1d4dc;--mute:#787b86;--up:#26a69a;--down:#ef5350;--acc:#2962ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 -apple-system,Segoe UI,Roboto,sans-serif}
header{display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:10px max(16px,env(safe-area-inset-right,0px)) 10px max(16px,env(safe-area-inset-left,0px));border-bottom:1px solid var(--line)}
header b{font-size:16px}header .mute{margin-left:auto}
.mute{color:var(--mute);font-size:12px}.up{color:var(--up)}.down{color:var(--down)}
.tabs button{background:var(--panel);color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:4px 10px;margin-right:4px;cursor:pointer}
.tabs button.on{background:var(--acc);border-color:var(--acc)}
.filters{display:flex;flex-wrap:wrap;gap:8px;padding:10px 16px 0}.filters label{font-size:12px;color:var(--mute);display:flex;gap:4px;align-items:center}
.filters select{background:var(--panel);color:var(--fg);border:1px solid var(--line);border-radius:6px;padding:3px 6px}
.top{display:grid;grid-template-columns:200px 1fr;gap:12px;padding:12px 16px}
@media(max-width:700px){.top{grid-template-columns:1fr}}
.card{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:12px}
.big{font-size:26px;font-weight:700}.badge{display:inline-block;border-radius:4px;padding:1px 8px;font-weight:600;color:#fff}
.kv{display:flex;justify-content:space-between;font-size:12px;margin-top:6px}
svg{display:block;width:100%}
section{padding:0 16px 12px}h3{font-size:13px;color:var(--mute);font-weight:600;margin:12px 0 6px;text-transform:uppercase;letter-spacing:.04em}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}
th{color:var(--mute);font-weight:500;font-size:12px}td.wrap{white-space:normal;min-width:220px}
.scroll{overflow-x:auto}
tr.grp td{background:#181c27;font-weight:600;cursor:pointer}tr.day td{background:#1a1e29;cursor:pointer}
tr.trade{cursor:pointer}tr.trade:hover td{background:#22273a}
.detail td{background:#161a25;white-space:normal}
.det{display:grid;grid-template-columns:3fr 2fr;gap:12px}@media(max-width:800px){.det{grid-template-columns:1fr}}
.note{font-size:13px;margin:4px 0}details summary{cursor:pointer}.note b{color:var(--mute);font-weight:500}
</style></head><body>
<header><b>📔 Дневник трейдера Mercury</b><span class="mute">основной крипто-счёт · бумага · только просмотр</span>
<span class="tabs" id="tabs"></span><span class="mute">обновлено __MADE__</span></header>
<div class="filters" id="filters"></div>
<div class="top"><div class="card" id="stats"></div><div class="card"><svg id="curve" viewBox="0 0 800 260" preserveAspectRatio="none" style="height:260px"></svg></div></div>
<section><h3>Открытые позиции</h3><div class="card scroll" id="pos"></div></section>
<section><h3>Сделки</h3><div class="card scroll"><table id="tbl"></table></div></section>
<section class="mute">Время — по Минску (UTC+3). Сделка = позиция от первого входа до полного закрытия, с доборами. Итог — после комиссий.
Нажми на неделю или день, чтобы свернуть, на сделку — чтобы открыть график, исполнения и обоснование.</section>
<script>
const D=__DATA__;const TZ=3*3600;
const $=s=>document.querySelector(s);const fmt=(x,d=2)=>(x>=0?'+':'−')+'$'+Math.abs(x).toFixed(d);
const pct=x=>(x>=0?'+':'−')+Math.abs(x*100).toFixed(2)+'%';const cls=x=>x>=0?'up':'down';
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const dt=t=>{const d=new Date((t+TZ)*1000).toISOString();return d.slice(8,10)+'.'+d.slice(5,7)+' '+d.slice(11,16)};
const day=t=>new Date((t+TZ)*1000).toISOString().slice(0,10);
const ddmm=s=>s.slice(8,10)+'.'+s.slice(5,7);
const wk=t=>{const d=new Date((t+TZ)*1000);const w=(d.getUTCDay()+6)%7;const m=new Date(d-w*864e5);return m.toISOString().slice(0,10)};
const hold=h=>h<1?Math.round(h*60)+' мин':h<48?h.toFixed(1)+' ч':(h/24).toFixed(1)+' дн';
let period=7;
function tabs(){$('#tabs').innerHTML=[1,7,30].filter(p=>p<=D.days).map(p=>`<button class="${p==period?'on':''}" onclick="period=${p};draw()">${p==1?'сутки':p+' дн.'}</button>`).join('')}
const F={bot:'',coin:'',side:'',regime:'',tag:''};
const FL={bot:'Бот',coin:'Монета',side:'Сторона',regime:'Режим рынка',tag:'Метка разбора'};
function filters(){const v=k=>[...new Set(D.trades.flatMap(t=>k=='tag'?t.tags:[t[k]]))].filter(Boolean).sort();
 $('#filters').innerHTML=Object.keys(FL).map(k=>`<label for="f_${k}">${FL[k]}<select id="f_${k}" onchange="F.${k}=this.value;draw()"><option value="">все</option>${v(k).map(x=>`<option${F[k]==x?' selected':''}>${esc(x)}</option>`).join('')}</select></label>`).join('')}
function sel(){const s=D.made-period*86400;return D.trades.filter(t=>t.close>=s&&(!F.bot||t.bot==F.bot)&&(!F.coin||t.coin==F.coin)&&(!F.side||t.side==F.side)&&(!F.regime||t.regime==F.regime)&&(!F.tag||t.tags.includes(F.tag)))}
function stats(T){const n=T.length,w=T.filter(t=>t.pnl>0).length,L=T.filter(t=>t.side=='лонг').length;
 const pnl=T.reduce((a,t)=>a+t.pnl,0),fee=T.reduce((a,t)=>a+t.fee,0),turn=T.reduce((a,t)=>a+t.turn,0);
 const from=new Date((D.made-period*86400+TZ)*1000).toISOString().slice(0,10),to=day(D.made);
 $('#stats').innerHTML=`<span class="badge" style="background:var(--acc)">${ddmm(from)} – ${ddmm(to)}</span>
 <div class="big ${cls(pnl)}">${fmt(pnl)}</div><span class="badge" style="background:${pnl>=0?'var(--up)':'var(--down)'}">${pct(pnl/D.capital)} счёта</span>
 <div class="kv"><span>Доля плюсовых ${n?Math.round(w/n*100):0}%</span><span>${w}/${n}</span></div>
 <div class="kv"><span>Лонг/шорт</span><span>${L}/${n-L}</span></div>
 <div class="kv"><span>Оборот</span><span>$${turn.toFixed(0)}</span></div>
 <div class="kv"><span>Комиссии ${turn?(fee/turn*100).toFixed(3):0}%</span><span>$${fee.toFixed(2)}</span></div>
 ${D.equity?`<div class="kv"><span>Счёт сейчас</span><span>$${D.equity.toFixed(2)}</span></div>`:''}`}
function curve(T){const W=800,H=260,P=30;let acc=0;const pts=[[D.made-period*86400,0]].concat(T.map(t=>[t.close,acc+=t.pnl]));pts.push([D.made,acc]);
 const x0=pts[0][0],x1=D.made,ys=pts.map(p=>p[1]),lo=Math.min(0,...ys),hi=Math.max(0,...ys),sp=(hi-lo)||1;
 const X=t=>P+(t-x0)/(x1-x0||1)*(W-2*P),Y=v=>H-P-(v-lo)/sp*(H-2*P);
 let d='';pts.forEach((p,i)=>{d+=(i?'H'+X(p[0]).toFixed(1)+'V':'M'+X(p[0]).toFixed(1)+','+(i?'':'') )+Y(p[1]).toFixed(1)});
 const c=acc>=0?'var(--up)':'var(--down)';
 let g='';for(let i=0;i<=4;i++){const v=lo+sp*i/4;g+=`<line x1="${P}" x2="${W-P}" y1="${Y(v)}" y2="${Y(v)}" stroke="#2a2e39"/><text x="${W-P+4}" y="${Y(v)+4}" fill="#787b86" font-size="10">${v.toFixed(0)}</text>`}
 $('#curve').innerHTML=g+`<line x1="${P}" x2="${W-P}" y1="${Y(0)}" y2="${Y(0)}" stroke="#787b86" stroke-dasharray="4 4"/>
 <path d="${d}V${Y(0)}H${X(x0)}Z" fill="${c}" opacity=".15"/><path d="${d}" fill="none" stroke="${c}" stroke-width="2"/>
 <text x="${P}" y="16" fill="#787b86" font-size="11">кривая прибыли закрытых сделок, $</text>`}
function pos(){const P=D.positions||[];if(!P.length){$('#pos').innerHTML='<div class="mute">Открытых позиций нет.</div>';return}
 $('#pos').innerHTML=`<table><tr><th>Монета</th><th>Бот</th><th>Сторона</th><th>Сумма</th><th>Вход</th><th>Сейчас</th><th>Итог сейчас</th><th>Основание</th></tr>`+
 P.map(p=>`<tr><td>${esc(p.coin)}</td><td>${esc(p.bot)}</td><td>${p.side}</td><td>$${p.usd.toFixed(0)}</td><td>${+p.avg.toPrecision(6)}</td><td>${+p.price.toPrecision(6)}</td>
 <td class="${cls(p.upnl)}">${fmt(p.upnl)} (${pct(p.upnl_pct)})</td><td class="wrap">${esc(p.why)}</td></tr>`).join('')+'</table>'}
const open={};
function table(T){const by={};T.slice().reverse().forEach(t=>{const w=wk(t.close),d=day(t.close);((by[w]=by[w]||{})[d]=by[w][d]||[]).push(t)});
 const sum=a=>{const p=a.reduce((s,t)=>s+t.pnl,0),f=a.reduce((s,t)=>s+t.fee,0),w=a.filter(t=>t.pnl>0).length,L=a.filter(t=>t.side=='лонг').length;
  return `<td class="${cls(p)}">${fmt(p)}</td><td></td><td>$${f.toFixed(2)}</td><td>${w}/${a.length-w}</td><td>${a.length?Math.round(w/a.length*100):0}%</td><td>$${a.reduce((s,t)=>s+t.turn,0).toFixed(0)}</td><td>${L}/${a.length-L}</td>`};
 let h=`<tr><th>Время</th><th>Монета</th><th>Бот</th><th>Длит.</th><th>Итог $</th><th>Итог %</th><th>Ком. $</th><th>Плюс/минус</th><th>Доля плюс.</th><th>Оборот</th><th>Лонг/шорт</th><th>Основание</th></tr>`;
 for(const w of Object.keys(by).sort().reverse()){const all=Object.values(by[w]).flat();const e=new Date(Date.parse(w)+6*864e5).toISOString().slice(0,10);
  h+=`<tr class="grp" onclick="tog('${w}')"><td colspan="4">${open[w]===false?'▸':'▾'} ${ddmm(w)} – ${ddmm(e)}</td>${sum(all)}<td></td></tr>`;if(open[w]===false)continue;
  for(const d of Object.keys(by[w]).sort().reverse()){const a=by[w][d];
   h+=`<tr class="day" onclick="tog('${d}')"><td colspan="4">&nbsp;&nbsp;${open[d]===false?'▸':'▾'} ${ddmm(d)}</td>${sum(a)}<td></td></tr>`;if(open[d]===false)continue;
   for(const t of a){h+=`<tr class="trade" onclick="tog('t${t.id}')"><td>&nbsp;&nbsp;&nbsp;&nbsp;${dt(t.close).slice(11)} №${esc(t.id)}</td><td>${esc(t.coin)}</td><td>${esc(t.bot)}</td><td>${hold(t.hold_h)}</td>
    <td class="${cls(t.pnl)}">${fmt(t.pnl)}</td><td class="${cls(t.pnl)}">${pct(t.pnl_pct)}</td><td>$${t.fee.toFixed(2)}</td><td></td><td></td><td>$${t.turn.toFixed(0)}</td><td>${t.side}</td>
    <td class="wrap mute">${esc((t.reason_in||'').slice(0,90))}</td></tr>`;
    if(open['t'+t.id])h+=`<tr class="detail"><td colspan="12">${detail(t)}</td></tr>`}}}
 $('#tbl').innerHTML=h}
function tog(k){if(k[0]=='t')open[k]=!open[k];else open[k]=open[k]===false;table(sel())}
function candles(t){const B=t.bars;if(!B.length)return '<div class="mute">Свечей по этой сделке в базе нет.</div>';
 const W=640,H=260,P=34,lo=Math.min(...B.map(b=>b[3]),...t.fills.map(f=>f.price)),hi=Math.max(...B.map(b=>b[2]),...t.fills.map(f=>f.price)),sp=(hi-lo)||1;
 const x0=B[0][0],x1=B[B.length-1][0]+3600,X=s=>P+(s-x0)/(x1-x0)*(W-2*P),Y=v=>H-20-(v-lo)/sp*(H-40),bw=Math.max(1,(W-2*P)/B.length*.6);
 let s=`<rect x="${X(t.open)}" width="${Math.max(2,X(t.close)-X(t.open))}" y="0" height="${H}" fill="#2962ff" opacity=".08"/>`;
 B.forEach(b=>{const c=b[4]>=b[1]?'#26a69a':'#ef5350',x=X(b[0]+1800);s+=`<line x1="${x}" x2="${x}" y1="${Y(b[2])}" y2="${Y(b[3])}" stroke="${c}"/><rect x="${x-bw/2}" width="${bw}" y="${Y(Math.max(b[1],b[4]))}" height="${Math.max(1,Math.abs(Y(b[1])-Y(b[4])))}" fill="${c}"/>`});
 t.fills.forEach(f=>{const buy=(f.side=='лонг')==(f.action=='открыта'||f.action=='добор'),x=X(f.t),y=Y(f.price);
  s+=buy?`<path d="M${x},${y+2}l-6,10h12z" fill="#2962ff"/>`:`<path d="M${x},${y-2}l-6,-10h12z" fill="#ffffff"/>`});
 for(let i=0;i<=3;i++){const v=lo+sp*i/3;s+=`<text x="${W-P+2}" y="${Y(v)+4}" fill="#787b86" font-size="10">${+v.toPrecision(5)}</text>`}
 s+=`<text x="${P}" y="12" fill="#787b86" font-size="10">${esc(t.coin)} · часовые свечи · ▲ покупка ▼ продажа · синяя зона — сделка</text>`;
 return `<svg viewBox="0 0 ${W} ${H}" style="height:${H}px;background:#131722;border-radius:6px">${s}</svg>`}
function detail(t){const F=t.fills.map(f=>{const buy=(f.side=='лонг')==(f.action=='открыта'||f.action=='добор');
  return `<tr><td>${dt(f.t)}</td><td class="${buy?'up':'down'}">${buy?'Покупка':'Продажа'}</td><td>${esc(f.action)}</td><td>${+f.price.toPrecision(6)}</td><td>$${f.usd.toFixed(2)}</td><td>$${f.fee.toFixed(3)}</td><td class="${f.result?cls(f.result):''}">${f.result?fmt(f.result):''}</td></tr>`}).join('');
 const n=(k,v)=>v?`<div class="note"><b>${k}:</b> ${esc(v)}</div>`:'';
 return `<div class="det"><div>${candles(t)}</div><div>
  <div class="note"><b>${esc(t.coin)} ${t.side} · ${esc(t.bot)} · №${esc(t.id)}</b> <span class="${cls(t.pnl)}">${fmt(t.pnl)}</span> · ${hold(t.hold_h)} · вход ${dt(t.open)} · выход ${dt(t.close)}</div>
  <div class="scroll"><table><tr><th>Время</th><th></th><th>Действие</th><th>Цена</th><th>Сумма</th><th>Ком.</th><th>Итог</th></tr>${F}</table></div>
  ${n('Метки',[t.bot,t.side,'режим: '+t.regime,t.decision,...t.tags].filter(Boolean).join(' · '))}${n('Почему вошли',t.reason_in)}${t.brain_in?`<details class="note"><summary><b>Мозг на входе:</b> ${esc(t.brain_in.slice(0,160))}…</summary>${esc(t.brain_in)}</details>`:''}${n('Почему вышли',t.reason_out)}${n('Урок',t.lesson)}${n('Что меняем',t.apply)}${n('Оценка мозга',[t.review,t.review_main].filter(Boolean).join(' — '))}
 </div></div>`}
function draw(){tabs();const T=sel();stats(T);curve(T);table(T)}
filters();pos();draw();
</script></body></html>"""
