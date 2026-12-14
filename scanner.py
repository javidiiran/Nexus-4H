#!/usr/bin/env python3
"""Scanner 5: independent Kraken Futures scanner. No orders are ever placed."""
from __future__ import annotations
import argparse, copy, json, logging, math, os, threading, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import requests
BASE="https://futures.kraken.com"; INSTRUMENTS=f"{BASE}/derivatives/api/v3/instruments"; TICKERS=f"{BASE}/derivatives/api/v3/tickers"; CHARTS=f"{BASE}/api/charts/v1"
STATE_PATH=Path(os.getenv("STATE_PATH","state.json")); STATE_KEY="scanner5_v1"; STATE_LOCK_PATH=STATE_PATH.with_suffix(STATE_PATH.suffix+".lock"); REPORT_TZ=ZoneInfo("Asia/Tehran")
INTERVALS={"1m":60000,"5m":300000,"15m":900000,"30m":1800000,"1h":3600000,"4h":14400000,"1d":86400000}; CANDLE_LIMIT=500; IMPULSE_LENGTH=34; IMPULSE_SIGNAL_LENGTH=9; RSI_LENGTH=14
LOG=logging.getLogger("scanner5"); SESSION=requests.Session()
SCAN_DIAGNOSTICS_DIR=Path(__file__).resolve().parent/"reports"/"cycles"
SESSION.headers.update({"User-Agent":"Scanner5-Kraken-Futures/1.0","Accept":"application/json"})
_HTTP_LOCAL = threading.local()

def _active_http_session():
    return getattr(_HTTP_LOCAL, "session", SESSION)
@dataclass(frozen=True)
class Candle:
    time:int; open:float; high:float; low:float; close:float; volume:float=0.0
def api(url,params=None):
    last=None
    for attempt in range(4):
        try:
            r=_active_http_session().get(url,params=params,timeout=25);r.raise_for_status();d=r.json()
            if isinstance(d,dict) and d.get("error"):raise RuntimeError(str(d["error"]))
            return d
        except Exception as e:last=e;time.sleep(.7*(attempt+1))
    raise RuntimeError(f"Kraken request failed: {url}: {last}")
# Crypto bases supported by the Futures scanner. This is deliberately a
# Futures-only allow-list: do not call Kraken Spot endpoints to discover or
# validate contracts. Extend this set only when a new crypto Futures contract
# is listed by Kraken. Non-crypto Futures (FX, tokenized equities, indices,
# equities, and commodities) remain excluded.
FUTURES_CRYPTO_BASES = frozenset("""
1INCH 2Z AAVE ACA ACE ACH ADA AEVO AGLD AIXBT AKT ALCH ALEO ALGO ALICE ALLO ALPHA ALT ANIME ANKR APE API3 APT AR ARB ARC ARKM ASTER ASTR ATH ATOM AUCTION AUDIO AVAX AXS B3 BANANA BAND BAT BCH BB BEAM BEL BERA BICO BIGTIME BIO BLUR BNB BNT BOME BONK BSV BRETT BSU BTC C98 CAKE CAT CATI CELO CELR CETUS CFG CFX CGPT CHILLGUY CHR CHZ CKB COMP COOKIE COTI COW CRO CRV CSPR CTSI CVX CYBER DASH DEEP DEGEN DENT DEXE DOG DOGE DOGS DOT DYDX DYM EGLD EIGEN ENA ENJ ENS EOS ESPORTS ETC ETH ETHFI ETHW FARTCOIN FET FIL FLOKI FLOW FLR FLUX FTM GALA GAS GIGA GMT GMX GOAT GNO GPS GRASS GRIFFAIN GRT GTC HAEDAL HBAR HFT HIGH HMSTR HYPE ICP ICX ID ILV IMX INIT INJ IO IOST IOTA IOTX IP JASMY JTO JUP KAIA KAITO KAS KAT KAVA KDA KNC KOMA KSM LAYER LDO LINK LPT LQTY LRC LSK LTC LUNA2 MANA MASK MELANIA MEME ME MEW MEZO METIS MINA MIRA MKR MNT MOG MON MOODENG MORPHO MOVE MOVR MTL MUBARAK NEAR NEIRO NEO NIGHT NMR NOT OCEAN OGN OMI OMG ONDO ONE ONG ONT OPEN OPN OP ORCA ORDER ORDI OXT PAXG PENDLE PENGU PEPE PEOPLE PERP PIXEL PNUT POL POLYX PONS POPCAT PORTAL POWR PROMPT PUMP PYTH QNT QTUM RARE RARI RAVE RAY RDNT REEF REN RENDER REQ REZ RLC RIVER RNDR RONIN ROSE RSR RUNE RVN S SAGA SAND SEI SHELL SHIB SKL SNX SOL SOLV SONIC SOON SPELL SPK SPX SSV STBL STEEM STG STORJ STRK STX SUI SUN SUPER SUSHI SWARMS SXT SYN SYRUP T TAIKO TAO THETA TIA TLM TNSR TON TRB TREAD TRU TRUMP TRX TURBO UMA UNI UNITAS USDC USDT USUAL VELO VET VINE VIRTUAL W WAVES WAXP WIF WLD WLFI WOO XAUT XBT XCN XLM XMR XPL XRP XTZ XVS YFI YGG ZBT ZEC ZEN ZEREBRO ZETA ZIG ZIL ZK ZRO ZRX 1000BONK 1000FLOKI 1000PEPE
""".split())


def get_instruments():
    rows = api(INSTRUMENTS).get("instruments", [])
    accepted = {
        "futures_inverse", "futures_vanilla", "flexible_futures",
        "perpetual_inverse", "perpetual_vanilla",
    }
    quotes = ("USDT", "USDC", "USD", "EUR", "GBP", "BTC", "ETH")
    quote_suffixes = tuple(sorted(quotes, key=len, reverse=True))

    def crypto_base(value):
        normalized = str(value or "").upper().replace("RR_", "")
        for prefix in ("PF_", "FF_", "PI_", "FI_"):
            if normalized.startswith(prefix):
                normalized = normalized[len(prefix):]
                break
        normalized = normalized.split("_", 1)[0]
        normalized = normalized.replace("/", "").replace("-", "")
        for quote in quote_suffixes:
            if normalized.endswith(quote):
                base = normalized[:-len(quote)]
                return base if base in FUTURES_CRYPTO_BASES else ""
        return ""

    out = []
    rejected = {"type": 0, "tradeable": 0, "suspended": 0, "non_crypto": 0}
    for item in rows:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol", "")).upper()
        if not symbol:
            continue
        if str(item.get("type", "")).lower() not in accepted:
            rejected["type"] += 1
            continue
        if item.get("tradeable") is False:
            rejected["tradeable"] += 1
            continue
        if item.get("suspended") is True:
            rejected["suspended"] += 1
            continue
        base = crypto_base(item.get("underlying")) or crypto_base(symbol)
        if not base:
            rejected["non_crypto"] += 1
            continue
        out.append(symbol)

    result = sorted(set(out))
    if not result:
        sample = [
            {
                "symbol": str(item.get("symbol", "")),
                "type": str(item.get("type", "")),
                "underlying": str(item.get("underlying", "")),
                "tradeable": item.get("tradeable"),
                "suspended": item.get("suspended"),
            }
            for item in rows[:8] if isinstance(item, dict)
        ]
        raise RuntimeError(
            "Kraken returned no tradable crypto Futures instruments "
            f"(instruments={len(rows)}, futures_crypto_bases={len(FUTURES_CRYPTO_BASES)}, "
            f"rejected={rejected}, sample={sample})"
        )
    LOG.info(
        "Kraken Futures-only crypto universe: instruments=%d accepted=%d rejected=%s",
        len(rows), len(result), rejected,
    )
    return result
def get_tickers(symbol=None):
    params={"symbol":str(symbol).upper()} if symbol else None
    return {
        str(x.get("symbol","")).upper():x
        for x in api(TICKERS,params).get("tickers",[])
        if x.get("symbol")
    }
def fetch_candles(symbol,tf):
    interval=INTERVALS[tf];now=int(time.time()*1000);payload=api(f"{CHARTS}/trade/{symbol}/{tf}",{"count":CANDLE_LIMIT});unique={}
    for row in payload.get("candles",[]):
        try:
            stamp=int(float(row["time"]));stamp=stamp*1000 if stamp<10**12 else stamp
            c=Candle(stamp,float(row["open"]),float(row["high"]),float(row["low"]),float(row["close"]),float(row.get("volume",0) or 0))
            if not all(math.isfinite(v) for v in (c.open,c.high,c.low,c.close,c.volume)):continue
            if c.high<max(c.open,c.close,c.low) or c.low>min(c.open,c.close,c.high):continue
            if c.time+interval<=now:unique[c.time]=c
        except (KeyError,TypeError,ValueError,OverflowError):continue
    return [unique[k] for k in sorted(unique)]
def ema(values,period):
    out=[None]*len(values)
    if not values or period<1:return out
    a=2/(period+1);prev=float(values[0]);out[0]=prev
    for i in range(1,len(values)):prev=float(values[i])*a+prev*(1-a);out[i]=prev
    return out
def sma(values,period):
    out=[None]*len(values)
    for i in range(period-1,len(values)):
        w=values[i-period+1:i+1]
        if all(v is not None for v in w):out[i]=sum(float(v) for v in w)/period
    return out
def rsi(closes,length=RSI_LENGTH):
    out=[None]*len(closes)
    if len(closes)<=length:return out
    ch=[closes[i]-closes[i-1] for i in range(1,len(closes))];g=[max(x,0) for x in ch];l=[max(-x,0) for x in ch]
    ag=sum(g[:length])/length;al=sum(l[:length])/length;out[length]=50.0 if ag==0 and al==0 else 100.0 if al==0 else 100-100/(1+ag/al)
    for i in range(length+1,len(closes)):
        ag=(ag*(length-1)+g[i-1])/length;al=(al*(length-1)+l[i-1])/length;out[i]=50.0 if ag==0 and al==0 else 100.0 if al==0 else 100-100/(1+ag/al)
    return out
def smma(values,length):
    out=[None]*len(values)
    if len(values)<length:return out
    prev=sum(values[:length])/length;out[length-1]=prev
    for i in range(length,len(values)):prev=(prev*(length-1)+values[i])/length;out[i]=prev
    return out
def zlema(values,length):
    """Zero-lag EMA: EMA of the source advanced by its half-period lag."""
    if not values or length < 1:
        return [None] * len(values)
    lag = max(0, (length - 1) // 2)
    advanced = [
        float(values[i]) + (float(values[i]) - (float(values[i-lag]) if i >= lag else 0.0))
        for i in range(len(values))
    ]
    return ema(advanced, length)
def impulse(candles):
    if not candles:return [],[]
    src=[(c.high+c.low+c.close)/3 for c in candles];hi=smma([c.high for c in candles],IMPULSE_LENGTH);lo=smma([c.low for c in candles],IMPULSE_LENGTH);mi=zlema(src,IMPULSE_LENGTH);md=[]
    for i,v in enumerate(mi):
        if v is None or hi[i] is None or lo[i] is None:md.append(None)
        elif v>hi[i]:md.append(v-hi[i])
        elif v<lo[i]:md.append(v-lo[i])
        else:md.append(0.0)
    return md,sma(md,IMPULSE_SIGNAL_LENGTH)
def last_closed_cross(candles):
    """Find the newest fully closed crossover of the Impulse MACD line and its own signal."""
    md,sg=impulse(candles)
    for i in range(len(candles)-1,0,-1):
        if None in (md[i],sg[i],md[i-1],sg[i-1]):continue
        previous=float(md[i-1])-float(sg[i-1])
        current=float(md[i])-float(sg[i])
        # A crossover is actionable only when the Impulse MACD line itself
        # is directional; a zero/neutral line must never confirm a signal.
        if float(md[i])>0 and previous<=0<current:
            return {"direction":"BUY","time":candles[i].time,"index":i}
        if float(md[i])<0 and previous>=0>current:
            return {"direction":"SELL","time":candles[i].time,"index":i}
    return None
@contextmanager
def _state_lock():
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(STATE_LOCK_PATH, "a+", encoding="utf-8") as lock_file:
        if fcntl is not None:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _read_state_document_unlocked():
    try:
        data=json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data,dict) else {}
    except Exception:
        return {}


def _write_state_document_unlocked(data):
    tmp=STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    tmp.replace(STATE_PATH)


def read_state_document():
    with _state_lock():
        return _read_state_document_unlocked()


def update_state_document(mutator):
    with _state_lock():
        data=_read_state_document_unlocked()
        state=data.get(STATE_KEY,{})
        if not isinstance(state,dict):
            state={}
        updated=mutator(dict(state))
        if not isinstance(updated,dict):
            raise TypeError("state mutator must return a dictionary")
        data[STATE_KEY]=updated
        _write_state_document_unlocked(data)
        return updated


def load_state():
    data=read_state_document()
    state=data.get(STATE_KEY,{})
    return state if isinstance(state,dict) else {}


def save_state(candidate):
    if not isinstance(candidate,dict):
        raise TypeError("Scanner 5 state must be a dictionary")
    with _state_lock():
        data=_read_state_document_unlocked()
        latest=data.get(STATE_KEY,{})
        if not isinstance(latest,dict):
            latest={}
        merged=dict(candidate)
        # Preserve a newer Telegram-started no-window session if it arrived
        # while this market cycle was already running.
        latest_no_window=latest.get("no_window_scan")
        candidate_no_window=candidate.get("no_window_scan")
        if isinstance(latest_no_window,dict):
            latest_start=int(latest_no_window.get("start_ms",0) or 0)
            candidate_start=int(candidate_no_window.get("start_ms",0) or 0) if isinstance(candidate_no_window,dict) else 0
            if latest_start>candidate_start:
                merged["no_window_scan"]=copy.deepcopy(latest_no_window)

        # A concurrent Telegram removal must survive a scan that started earlier.
        excluded=set(candidate.get("excluded_symbols",[])) | set(latest.get("excluded_symbols",[]))
        merged["excluded_symbols"]=sorted(str(x).upper() for x in excluded)
        exclusion_times=dict(candidate.get("excluded_symbols_at_ms",{}))
        exclusion_times.update(latest.get("excluded_symbols_at_ms",{}))
        merged["excluded_symbols_at_ms"]=exclusion_times

        # Preserve per-basket/per-direction removals across concurrent state saves.
        basket_exclusions={}
        for source in (candidate,latest):
            source_map=source.get("basket_exclusions",{})
            if not isinstance(source_map,dict):
                continue
            for basket_name,directions in source_map.items():
                if not isinstance(directions,dict):
                    continue
                target=basket_exclusions.setdefault(str(basket_name),{})
                for direction,symbols in directions.items():
                    if isinstance(symbols,(list,tuple,set)):
                        target.setdefault(str(direction),set()).update(
                            str(symbol).upper() for symbol in symbols
                        )
        merged["basket_exclusions"]={
            basket_name:{
                direction:sorted(symbols)
                for direction,symbols in directions.items()
            }
            for basket_name,directions in basket_exclusions.items()
        }

        # Signal history is append-only; basket exclusions never delete past signals.
        root_history={}
        for item in list(latest.get("daily_signal_history",[]))+list(candidate.get("daily_signal_history",[])):
            if isinstance(item,dict):
                identity=(item.get("engine_id",1),item.get("signal_time_ms"),item.get("symbol"),item.get("direction"),item.get("signal_price"))
                root_history[identity]=item
        merged["daily_signal_history"]=sorted(root_history.values(),key=lambda item:int(item.get("signal_time_ms",0) or 0))
        pending=merged.get("pending_signal_report",[])
        if isinstance(pending,list):
            merged["pending_signal_report"]=[
                item for item in pending
                if int(item.get("signal_time_ms",0) or 0) <
                   int(exclusion_times.get(str(item.get("symbol","")).upper(),0) or 0)
                or not int(exclusion_times.get(str(item.get("symbol","")).upper(),0) or 0)
            ]

        # A global signal-history clear must win over stale in-flight scan saves.
        signal_history_cleared_at_ms=max(
            int(candidate.get("signal_history_cleared_at_ms",0) or 0),
            int(latest.get("signal_history_cleared_at_ms",0) or 0),
        )
        merged["signal_history_cleared_at_ms"]=signal_history_cleared_at_ms

        # Preserve legacy date-scoped clear markers for backward compatibility.
        clear_map={}
        for source in (candidate,latest):
            source_map=source.get("daily_history_clear_at_ms_by_date",{})
            if isinstance(source_map,dict):
                for day,stamp in source_map.items():
                    try:
                        clear_map[str(day)]=max(clear_map.get(str(day),0),int(stamp))
                    except Exception:
                        continue
            legacy_clear=int(source.get("daily_history_clear_at_ms",0) or 0)
            if legacy_clear:
                legacy_day=datetime.fromtimestamp(
                    legacy_clear/1000,tz=timezone.utc
                ).astimezone(REPORT_TZ).date().isoformat()
                clear_map[legacy_day]=max(clear_map.get(legacy_day,0),legacy_clear)
        merged["daily_history_clear_at_ms_by_date"]=clear_map
        merged["daily_history_clear_at_ms"]=max(
            int(candidate.get("daily_history_clear_at_ms",0) or 0),
            int(latest.get("daily_history_clear_at_ms",0) or 0),
        )

        def before_or_after_day_clear(item):
            try:
                stamp=int(item.get("signal_time_ms",0) or 0)
                day=datetime.fromtimestamp(stamp/1000,tz=timezone.utc).astimezone(REPORT_TZ).date().isoformat()
                clear_at=int(clear_map.get(day,0) or 0)
                return not clear_at or stamp>clear_at
            except Exception:
                return True

        # No date-based or timestamp-based pruning: the signal archive is permanent.
        pending=merged.get("pending_signal_report",[])
        if isinstance(pending,list):
            kept_pending=[
                item for item in pending
                if before_or_after_day_clear(item)
                and int(item.get("signal_time_ms",0) or 0)>signal_history_cleared_at_ms
            ]
            if kept_pending:
                merged["pending_signal_report"]=kept_pending
            else:
                merged.pop("pending_signal_report",None)

        # Merge engine-local state independently. A Telegram clear that races
        # an in-flight scan wins for all signals created before the clear time.
        candidate_engines=candidate.get("engines",{}) if isinstance(candidate.get("engines"),dict) else {}
        latest_engines=latest.get("engines",{}) if isinstance(latest.get("engines"),dict) else {}
        merged_engines={}
        for engine_key in ("1","2"):
            ce=candidate_engines.get(engine_key,{})
            le=latest_engines.get(engine_key,{})
            ce=ce if isinstance(ce,dict) else {}
            le=le if isinstance(le,dict) else {}
            em=dict(le)
            em.update(ce)
            clear_at=signal_history_cleared_at_ms
            histories={}
            for item in list(le.get("daily_signal_history",[]))+list(ce.get("daily_signal_history",[])):
                if not isinstance(item,dict):
                    continue
                try:
                    stamp=int(item.get("signal_time_ms",0) or 0)
                    # Historical signals remain immutable across date and basket changes.
                    identity=(item.get("engine_id",engine_key),stamp,item.get("symbol"),
                              item.get("direction"),item.get("signal_price"))
                    histories[identity]=item
                except Exception:
                    continue
            em["daily_signal_history"]=sorted(
                histories.values(),key=lambda item:int(item.get("signal_time_ms",0) or 0)
            )
            em["signal_history_cleared_at_ms"]=max(
                clear_at,
                int(ce.get("signal_history_cleared_at_ms",0) or 0),
                int(le.get("signal_history_cleared_at_ms",0) or 0),
            )
            # Clearing visible signal records must not erase cross deduplication.
            em["emitted_cross_keys"]=list(dict.fromkeys(
                list(le.get("emitted_cross_keys",[]))+list(ce.get("emitted_cross_keys",[]))
            ))[-5000:]
            pending={}
            for item in list(le.get("pending_signal_report",[]))+list(ce.get("pending_signal_report",[])):
                if isinstance(item,dict):
                    ident=(item.get("signal_time_ms"),item.get("symbol"),item.get("direction"))
                    pending[ident]=item
            em["pending_signal_report"]=[
                item for item in pending.values()
                if before_or_after_day_clear(item)
                and int(item.get("signal_time_ms",0) or 0)>clear_at
            ]
            if not em["pending_signal_report"]:
                em.pop("pending_signal_report",None)
            em["engine_id"]=int(engine_key)
            merged_engines[engine_key]=em
        merged["engines"]=merged_engines

        merged["emitted_cross_keys"]=list(dict.fromkeys(
            list(latest.get("emitted_cross_keys",[]))+list(candidate.get("emitted_cross_keys",[]))
        ))[-5000:]

        entries=merged.get("basket_entries",{})
        if not isinstance(entries,dict):
            entries={}
        for symbol in merged["excluded_symbols"]:
            entries.pop(symbol,None)
        merged["basket_entries"]=entries
        merged["last_basket"]=[
            item for item in merged.get("last_basket",[])
            if str(item.get("symbol","")).upper() not in set(merged["excluded_symbols"])
        ]
        last_baskets=merged.get("last_baskets")
        if isinstance(last_baskets,dict):
            excluded_set=set(merged["excluded_symbols"])
            directions=last_baskets.get("directions")
            if isinstance(directions,dict):
                for direction in ("BUY","SELL"):
                    side=directions.get(direction,{})
                    if not isinstance(side,dict): side={}
                    for basket_name in ("movers","adx_er","daily_movers"):
                        side[basket_name]=[
                            item for item in side.get(basket_name,[])
                            if isinstance(item,dict)
                            and str(item.get("symbol","")).upper() not in excluded_set
                        ]
                    directions[direction]=side
                last_baskets["directions"]=directions
            else:
                for basket_name in ("movers","adx_er","daily_movers"):
                    last_baskets[basket_name]=[
                        item for item in last_baskets.get(basket_name,[])
                        if isinstance(item,dict)
                        and str(item.get("symbol","")).upper() not in excluded_set
                    ]
            merged["last_baskets"]=last_baskets
        data[STATE_KEY]=merged
        _write_state_document_unlocked(data)
        return merged

def build_shared_directional_baskets(engine_module, shared_cache, tickers,
                                       excluded_symbols=None, basket_exclusions=None,
                                       previous_rows=None, allowed_symbols=None):
    """Build both shared directions without waiting for either BTC gate.

    Keep the last published basket during an hourly refresh. On first-ever
    startup only, bootstrap from live 24h ticker direction until a complete
    6h ranking is available.
    """
    excluded = set(excluded_symbols or [])
    exclusions = basket_exclusions if isinstance(basket_exclusions, dict) else {}
    previous = previous_rows if isinstance(previous_rows, dict) else {}
    allowed = {str(x).upper() for x in allowed_symbols} if allowed_symbols is not None else None
    metrics = shared_cache.get("metrics", {}) if isinstance(shared_cache, dict) else {}
    complete = bool(isinstance(shared_cache, dict) and shared_cache.get("complete"))

    def ticker_change_24h(ticker):
        if not isinstance(ticker, dict):
            return None
        for key in ("change24h", "change24hPct", "change24hPercent", "percentChange24h"):
            try:
                value = float(ticker.get(key))
                if math.isfinite(value):
                    return value
            except (TypeError, ValueError, OverflowError):
                continue
        try:
            last = float(ticker.get("last", ticker.get("lastPrice")))
            opened = float(ticker.get("open24h", ticker.get("open24hPrice")))
            if math.isfinite(last) and math.isfinite(opened) and last > 0 and opened > 0:
                return (last / opened - 1.0) * 100.0
        except (TypeError, ValueError, OverflowError):
            pass
        return None

    output = {}
    for direction in ("BUY", "SELL"):
        if complete:
            movers, adx_er = engine_module._select_allowed_baskets(
                direction, metrics, excluded, exclusions,
            )
        else:
            movers, adx_er = [], []

        if not movers and not adx_er:
            old_side = previous.get(direction, {})
            old_movers = old_side.get("movers", []) if isinstance(old_side, dict) else []
            old_adx = old_side.get("adx_er", []) if isinstance(old_side, dict) else []
            mover_excluded = excluded | set(
                exclusions.get("6H_MOVERS", {}).get(direction, [])
                if isinstance(exclusions.get("6H_MOVERS", {}), dict) else []
            )
            adx_excluded = excluded | set(
                exclusions.get("6H_ADX_ER", {}).get(direction, [])
                if isinstance(exclusions.get("6H_ADX_ER", {}), dict) else []
            )
            movers = [
                (row["symbol"], float(row.get("six_hour_change") or 0.0), row)
                for row in old_movers if isinstance(row, dict) and row.get("symbol")
                and row["symbol"] not in mover_excluded
            ]
            adx_er = [
                (row["symbol"], float(row.get("adx_er_score") or 0.0), {
                    **row, "score": row.get("adx_er_score")
                })
                for row in old_adx if isinstance(row, dict) and row.get("symbol")
                and row["symbol"] not in adx_excluded
            ]

        if not movers and not adx_er:
            fallback = []
            for symbol, ticker in (tickers or {}).items():
                symbol = str(symbol).upper()
                if symbol in excluded or not isinstance(ticker, dict):
                    continue
                change = ticker_change_24h(ticker)
                if change is None:
                    continue
                if ((direction == "BUY" and change > 0)
                        or (direction == "SELL" and change < 0)):
                    fallback.append((symbol, change, {
                        "six_hour_change": change, "bootstrap_24h": True,
                    }))
            fallback.sort(key=lambda item: item[1], reverse=(direction == "BUY"))
            movers = fallback[:engine_module.BASKET_SIZE]
        daily_excluded = excluded | set(
            exclusions.get("24H_MOVERS", {}).get(direction, [])
            if isinstance(exclusions.get("24H_MOVERS", {}), dict) else []
        )
        daily_movers = []
        for symbol, ticker in (tickers or {}).items():
            symbol = str(symbol).upper()
            if (symbol in daily_excluded or symbol in ("PF_XBTUSD", "PF_XAUTUSD")
                    or (allowed is not None and symbol not in allowed)
                    or not isinstance(ticker, dict)):
                continue
            change = ticker_change_24h(ticker)
            if change is None:
                continue
            if ((direction == "BUY" and change > 0)
                    or (direction == "SELL" and change < 0)):
                daily_movers.append((symbol, change, {"daily_change": change}))
        daily_movers.sort(key=lambda item: item[1], reverse=(direction == "BUY"))
        output[direction] = {
            "movers": movers, "adx_er": adx_er,
            "daily_movers": daily_movers[:engine_module.BASKET_SIZE],
        }
    return output



def ensure_shared_directional_baskets(engine_module, state, tickers, now_ms=None):
    """Guarantee both shared directional baskets exist before any market scan.

    A first startup or an empty side drains the ranking cache completely before
    returning. At a new UTC hour, the next cache and both directional baskets
    are rebuilt as one atomic pre-scan step. During the hour, a valid snapshot
    is reused unchanged.
    """
    state = state if isinstance(state, dict) else {}
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    hour_bucket = (now_ms // 3_600_000) * 3_600_000
    previous = state.get("directional_baskets", {})
    previous = previous if isinstance(previous, dict) else {}

    basket_size = int(getattr(engine_module, "BASKET_SIZE", 10))
    # The exchange instrument list is the authoritative live universe. Recheck
    # every published member and every required source metric on EVERY cycle.
    active_symbols = {str(symbol).upper() for symbol in engine_module.sc.get_instruments()}

    def finite_value(value):
        try:
            number = float(value)
            return number if math.isfinite(number) else None
        except (TypeError, ValueError, OverflowError):
            return None

    def valid_published_row(row, source_name, direction):
        if not isinstance(row, dict):
            return False
        symbol = str(row.get("symbol", "")).upper()
        if (not symbol or symbol not in active_symbols
                or row.get("direction") != direction):
            return False
        if source_name == "movers":
            change = finite_value(row.get("six_hour_change"))
        elif source_name == "daily_movers":
            change = finite_value(row.get("daily_change"))
        else:
            adx = finite_value(row.get("adx"))
            plus_di = finite_value(row.get("plus_di"))
            minus_di = finite_value(row.get("minus_di"))
            er = finite_value(row.get("er"))
            score = finite_value(row.get("adx_er_score"))
            return (
                None not in (adx, plus_di, minus_di, er, score)
                and adx >= 0 and score >= 0
                and ((direction == "BUY" and er > 0 and plus_di > minus_di)
                     or (direction == "SELL" and er < 0 and minus_di > plus_di))
            )
        return change is not None and (
            (direction == "BUY" and change > 0)
            or (direction == "SELL" and change < 0)
        )

    def side_has_members(side, direction):
        if not isinstance(side, dict):
            return False
        for rows_name in ("movers", "adx_er", "daily_movers"):
            rows = side.get(rows_name)
            if not isinstance(rows, list) or len(rows) != basket_size:
                return False
            symbols = []
            for row in rows:
                if not valid_published_row(row, rows_name, direction):
                    return False
                symbols.append(str(row["symbol"]).upper())
            if len(symbols) != len(set(symbols)):
                return False
        return True

    excluded_global = {str(x).upper() for x in state.get("excluded_symbols", [])}
    scoped = state.get("basket_exclusions", {})
    scoped = scoped if isinstance(scoped, dict) else {}

    def side_is_current(direction):
        side = previous.get(direction, {})
        if not side_has_members(side, direction):
            return False
        for source_name, rows_name in (
            ("6H_MOVERS", "movers"), ("6H_ADX_ER", "adx_er"),
            ("24H_MOVERS", "daily_movers"),
        ):
            source_map = scoped.get(source_name, {})
            source_excluded = {
                str(x).upper() for x in (
                    source_map.get(direction, []) if isinstance(source_map, dict) else []
                )
            }
            blocked = excluded_global | source_excluded
            rows = side.get(rows_name, [])
            if any(
                str(row.get("symbol", "")).upper() in blocked
                for row in rows if isinstance(row, dict)
            ):
                return False
        return True

    both_ready = all(side_is_current(direction) for direction in ("BUY", "SELL"))
    published_hour = int(state.get("directional_baskets_bucket_start_ms", 0) or 0)
    refresh_required = (not both_ready or published_hour != hour_bucket)

    cache = state.get("six_hour_universe_cache")
    cache = cache if isinstance(cache, dict) else None
    cache_hour = int(cache.get("refresh_bucket_start_ms", 0) or 0) if cache else 0

    if refresh_required:
        if cache_hour != hour_bucket:
            cache = None
        elif not both_ready and isinstance(cache, dict):
            # A member became invalid/removed or a list became incomplete since
            # the previous cycle. Reconcile against the live exchange universe
            # now, then keep filling replacements before either engine can scan.
            cache = engine_module._refresh_six_hour_universe(
                {"six_hour_universe_cache": cache},
                set(state.get("excluded_symbols", [])),
            )
        # Do not start scanning on a partial first-startup/hourly cache.
        # Keep collecting/retrying until every one of the four lists is complete.
        while not isinstance(cache, dict) or not cache.get("complete"):
            builder_state = {"six_hour_universe_cache": cache}
            cache = engine_module._refresh_six_hour_universe(
                builder_state, set(state.get("excluded_symbols", []))
            )
            if not isinstance(cache, dict):
                raise RuntimeError("Shared basket cache refresh returned invalid state")
            state["six_hour_universe_cache"] = cache
            LOG.info(
                "Scanner 5 basket collection progress: complete=%s metrics=%d pending=%d failed=%d batch_errors=%d",
                bool(cache.get("complete")), len(cache.get("metrics", {}) or {}),
                len(cache.get("pending", []) or []), len(cache.get("failed", []) or []),
                int(cache.get("last_batch_errors", 0) or 0),
            )
            # A UTC-hour boundary crossed during a long initial build invalidates
            # the partial cache; restart collection for the newly active hour.
            latest_now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
            latest_hour = (latest_now_ms // 3_600_000) * 3_600_000
            if latest_hour != hour_bucket:
                hour_bucket = latest_hour
                cache = None

        ranked = build_shared_directional_baskets(
            engine_module, cache, tickers,
            state.get("excluded_symbols", []),
            state.get("basket_exclusions", {}),
            previous,
            active_symbols,
        )
        # The six-hour cache can take many batches to complete. The ticker
        # snapshot captured at cycle start may therefore be stale or may have
        # failed transiently. Refresh it when either 24h source is short, then
        # rebuild only the daily lists from the fresh exchange snapshot.
        daily_short = any(
            len(ranked[direction].get("daily_movers", [])) < basket_size
            for direction in ("BUY", "SELL")
        )
        if daily_short:
            try:
                fresh_tickers = engine_module.sc.get_tickers()
                if isinstance(fresh_tickers, dict) and fresh_tickers:
                    tickers = fresh_tickers
                    ranked = build_shared_directional_baskets(
                        engine_module, cache, tickers,
                        state.get("excluded_symbols", []),
                        state.get("basket_exclusions", {}),
                        previous,
                        active_symbols,
                    )
                    LOG.info(
                        "Scanner 5 refreshed 24h ticker snapshot: BUY=%d/%d SELL=%d/%d",
                        len(ranked["BUY"].get("daily_movers", [])), basket_size,
                        len(ranked["SELL"].get("daily_movers", [])), basket_size,
                    )
            except Exception as exc:
                LOG.warning("Scanner 5 24h ticker refresh failed; retaining valid basket members: %s", exc)
        rows = {
            direction: {
                "movers": engine_module._basket_rows(
                    ranked[direction]["movers"], "6H_MOVERS", direction
                ),
                "adx_er": engine_module._basket_rows(
                    ranked[direction]["adx_er"], "6H_ADX_ER", direction
                ),
                "daily_movers": engine_module._basket_rows(
                    ranked[direction]["daily_movers"], "24H_MOVERS", direction
                ),
            }
            for direction in ("BUY", "SELL")
        }
        # All three sources in both directions must be complete before either
        # BTC window is evaluated and either engine starts scanning.
        incomplete = []
        for direction in ("BUY", "SELL"):
            for source in ("movers", "adx_er", "daily_movers"):
                if len(rows[direction][source]) < basket_size:
                    incomplete.append(
                        f"{direction}:{source}={len(rows[direction][source])}/{basket_size}"
                    )
        if incomplete:
            # Retry failed candidates on the next 15-second scan cycle, but do
            # not withhold the valid members or stop either market engine.
            failed = list(cache.get("failed", []))
            pending = list(cache.get("pending", []))
            cache["pending"] = list(dict.fromkeys(pending + failed))
            cache["failed"] = []
            cache["complete"] = False
        state["directional_baskets"] = rows
        state["directional_baskets_bucket_start_ms"] = hour_bucket
        state["directional_baskets_snapshot_at_ms"] = int(time.time() * 1000)
        state["six_hour_universe_cache"] = cache
    else:
        ranked = {}
        for direction in ("BUY", "SELL"):
            side = previous[direction]
            ranked[direction] = {
                "movers": [
                    (row["symbol"], float(row.get("six_hour_change") or 0.0), row)
                    for row in side.get("movers", [])
                    if isinstance(row, dict) and row.get("symbol")
                ],
                "adx_er": [
                    (row["symbol"], float(row.get("adx_er_score") or 0.0),
                     {**row, "score": row.get("adx_er_score")})
                    for row in side.get("adx_er", [])
                    if isinstance(row, dict) and row.get("symbol")
                ],
                "daily_movers": [
                    (row["symbol"], float(row.get("daily_change") or 0.0), row)
                    for row in side.get("daily_movers", [])
                    if isinstance(row, dict) and row.get("symbol")
                ],
            }

    # Drop malformed members individually and preserve the valid union for
    # both engines. A short source list is reported and retried next cycle; it
    # must never prevent the other baskets or the active BTC windows from scanning.
    source_labels = {
        "movers": "6H_MOVERS",
        "adx_er": "6H_ADX_ER",
        "daily_movers": "24H_MOVERS",
    }
    incomplete_final = []
    for direction in ("BUY", "SELL"):
        side = ranked.get(direction, {})
        for source_name in ("movers", "adx_er", "daily_movers"):
            valid_members = []
            seen = set()
            for item in side.get(source_name, []):
                if not isinstance(item, (tuple, list)) or len(item) < 3:
                    continue
                symbol, metric, values = item[0], item[1], item[2]
                symbol = str(symbol).upper()
                if symbol in seen or not isinstance(values, dict):
                    continue
                candidate = engine_module._basket_rows(
                    [(symbol, metric, values)], source_labels[source_name], direction
                )
                if candidate and valid_published_row(candidate[0], source_name, direction):
                    valid_members.append((symbol, metric, values))
                    seen.add(symbol)
                if len(valid_members) == basket_size:
                    break
            side[source_name] = valid_members
            if len(valid_members) < basket_size:
                incomplete_final.append(
                    f"{direction}:{source_name}={len(valid_members)}/{basket_size}"
                )
        ranked[direction] = side

    rows = {
        direction: {
            source_name: engine_module._basket_rows(
                ranked[direction][source_name], source_labels[source_name], direction
            )
            for source_name in source_labels
        }
        for direction in ("BUY", "SELL")
    }
    state["directional_baskets"] = rows
    state["directional_baskets_bucket_start_ms"] = hour_bucket
    # Keep the original snapshot/entry clock stable during the UTC hour.
    # It is reset only in the refresh branch above when a new basket is published.
    state["directional_baskets_incomplete"] = incomplete_final
    if incomplete_final:
        cache["complete"] = False
        state["six_hour_universe_cache"] = cache

    # Publish the same shared snapshot that both motors will receive.
    state["last_baskets"] = {
        "direction": "BOTH",
        "snapshot_at_ms": int(time.time() * 1000),
        "refresh_bucket_start_ms": hour_bucket,
        "directions": {
            direction: {
                source_name: copy.deepcopy(rows[direction][source_name])
                for source_name in source_labels
            }
            for direction in ("BUY", "SELL")
        },
    }

    return cache, ranked

def run_engine_cycles_concurrently(engine_runners, engine_states, tickers, shared_basket):
    """Run both standalone engines simultaneously with isolated state and HTTP sessions."""
    results = {}

    def invoke(engine_id):
        runner = engine_runners[engine_id]
        session = requests.Session()
        session.headers.update(SESSION.headers)
        _HTTP_LOCAL.session = session
        try:
            return runner(
                engine_states[str(engine_id)], tickers,
                shared_basket=shared_basket,
            )
        finally:
            session.close()
            try:
                del _HTTP_LOCAL.session
            except AttributeError:
                pass

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="scanner5-engine") as pool:
        futures = {
            pool.submit(invoke, engine_id): str(engine_id)
            for engine_id in (1, 2)
        }
        for future in as_completed(futures):
            key = futures[future]
            try:
                results[key] = {"result": future.result()}
            except Exception as exc:
                LOG.exception("Scanner 5 engine %s cycle failed independently", key)
                results[key] = {"error": exc}
    return results


def report_control_keyboard():
    """Attach the persistent Scanner 5 control actions to every report message."""
    return {"inline_keyboard": [
        [{"text": "▶ START BOTH MOTORS", "callback_data": "s5_start"},
         {"text": "■ STOP BOTH MOTORS", "callback_data": "s5_stop"}],
        [{"text": "📋 MANUAL REPORT — MOTOR 1", "callback_data": "s5_manual:1"},
         {"text": "📋 MANUAL REPORT — MOTOR 2", "callback_data": "s5_manual:2"}],
        [{"text": "📚 SHOW BOTH DIRECTIONAL BASKETS", "callback_data": "s5_baskets"}],
        [{"text": "🔎 اسکن بی‌پنجره — ۶۰ دقیقه (فقط با بسته بودن پنجره‌ها)", "callback_data": "s5_no_window"}],
        [{"text": "🪟 گزارش پنجره‌ها + نمودار BTC و آخرین باکس SMC", "callback_data": "s5_windows"}],
        [{"text": "📈 SHOW 6H MOVERS — BUY + SELL", "callback_data": "s5_movers"}],
        [{"text": "📅 SHOW 24H MOVERS — BUY + SELL", "callback_data": "s5_daily_movers"}],
        [{"text": "📊 SHOW 6H ADX+ER — BUY + SELL", "callback_data": "s5_adxer"}],
        [{"text": "📚 گزارش دستی همه ارزهای پیشنهادی گذشته", "callback_data": "s5_recs"}],
        [{"text": "📊 گزارش لحظه‌ای دو موتور", "callback_data": "s5_live_status"}],
    ]}


def send_text(message, reply_markup=None):
    # Reports and scanner notifications keep the same inline controls as the
    # dedicated control panel; callers may still pass an explicit markup.
    if reply_markup is None:
        reply_markup = report_control_keyboard()
    token=os.getenv("TELEGRAM_BOT_TOKEN","").strip();chat=os.getenv("TELEGRAM_CHAT_ID","").strip()
    if not token or not chat:
        LOG.warning("Telegram credentials are missing");return False
    # Telegram text messages are limited to 4096 characters. Split at line
    # boundaries so a broad Futures scan cannot lose its report to one 400.
    chunks=[];current=""
    for line in str(message).splitlines() or [""]:
        pieces=[line[i:i+3500] for i in range(0,len(line),3500)] or [""]
        for piece in pieces:
            candidate=piece if not current else current+"\n"+piece
            if len(candidate)>3800 and current:
                chunks.append(current);current=piece
            else:current=candidate
    if current:chunks.append(current)
    for index,chunk in enumerate(chunks,1):
        try:
            payload={"chat_id":chat,"text":chunk,"disable_web_page_preview":True}
            if reply_markup and index==len(chunks):
                payload["reply_markup"]=json.dumps(reply_markup,ensure_ascii=False)
            response=_active_http_session().post(f"https://api.telegram.org/bot{token}/sendMessage",
                data=payload,timeout=60)
            response.raise_for_status()
            if not response.json().get("ok"):raise RuntimeError("Telegram sendMessage returned ok=false")
        except Exception as exc:
            LOG.warning("Telegram report chunk %d/%d failed: %s",index,len(chunks),exc)
            return False
    return True

def fmt_price(v):
    try:
        value=float(v)
        return f"{value:.10g}" if math.isfinite(value) and value>0 else "N/A"
    except Exception:return "N/A"

def last_trade_price(ticker):
    """Return only the latest traded price; never substitute mark/index price."""
    for key in ("last","lastPrice"):
        try:
            value=float(ticker.get(key))
            if math.isfinite(value) and value>0:
                return value
        except (TypeError,ValueError):
            continue
    return None


def ticker_price(ticker):
    value=last_trade_price(ticker)
    if value is not None:
        return value
    try:
        value=float(ticker.get("markPrice"))
        return value if math.isfinite(value) and value>0 else None
    except (TypeError,ValueError):
        return None
def latest_confirmed_smc_box(candles_15m):
    """Return the newest closed/confirmed 15m SMC order block (internal or swing)."""
    if len(candles_15m)<202:
        return None
    from scanner5_display import (
        _smc_build_order_blocks, SMC_INTERNAL_LENGTH, SMC_SWING_LENGTH
    )
    boxes=[]
    boxes.extend(_smc_build_order_blocks(
        candles_15m, SMC_INTERNAL_LENGTH, "internal", return_latest=True))
    boxes.extend(_smc_build_order_blocks(
        candles_15m, SMC_SWING_LENGTH, "swing", return_latest=True))
    confirmed=[(kind,ob) for kind,ob in boxes
               if 0<=ob.created_index<len(candles_15m)]
    if not confirmed:
        return None
    kind,ob=max(confirmed,key=lambda pair:pair[1].created_index)
    return {"bias":int(ob.bias),"kind":kind,
            "created_time":int(candles_15m[ob.created_index].time)}

def market_metrics(symbol,ticker):
    """Closed-candle 1h metrics: rolling 24h change, last completed hour, and RSI(14)."""
    try:
        candles=fetch_candles(symbol,"1h")
        closes=[c.close for c in candles]
        rsi_values_now=rsi(closes)
        current=ticker_price(ticker) or (closes[-1] if closes else None)
        daily=((closes[-1]/closes[-25])-1.0)*100.0 if len(closes)>=25 and closes[-25] else None
        hourly=((closes[-1]/closes[-2])-1.0)*100.0 if len(closes)>=2 and closes[-2] else None
        rsi_now=float(rsi_values_now[-1]) if rsi_values_now and rsi_values_now[-1] is not None else None
        return {"candles":candles,"daily_change":daily,"hourly_change":hourly,
                "rsi_1h":rsi_now,"price":current}
    except Exception as exc:
        LOG.warning("Market metrics unavailable for %s: %s",symbol,exc)
        return {"candles":[],"daily_change":None,"hourly_change":None,"rsi_1h":None,"price":ticker_price(ticker)}

def fmt_change(value):
    return f"{float(value):+.2f}%" if value is not None and math.isfinite(float(value)) else "N/A"

def signal_report_line(item,ticker):
    """Return only signal direction, daily/hourly changes and directional price performance."""
    symbol=item.get("symbol","N/A")
    direction=str(item.get("direction","")).upper()
    metrics=market_metrics(symbol,ticker)
    try:
        entry=float(item.get("signal_price"))
        current=ticker_price(ticker)
        movement=((float(current)-entry)/entry*100*(1 if direction=="BUY" else -1)
                  if current is not None and entry>0 else None)
    except (TypeError,ValueError,OverflowError):
        movement=None
    performance=fmt_change(movement) if movement is not None else "N/A"
    marker="🟩" if movement is not None and movement>0 else "🟥" if movement is not None and movement<0 else "⬜"
    return (f"{symbol} {direction} | روزانه {fmt_change(metrics.get('daily_change'))} | "
            f"ساعتی {fmt_change(metrics.get('hourly_change'))} | {marker}{performance}")


def context_text(symbol,ticker):
    metrics=market_metrics(symbol,ticker)
    cs=metrics["candles"]
    phase=analyze_hourly_market_phase(cs)
    cross_status=""
    if symbol=="PF_XBTUSD":
        cross=last_closed_cross(cs)
        if cross:
            age=max(0,(len(cs)-1)-cross["index"])
            elapsed=max(0,int(time.time()*1000)-(int(cross["time"])+INTERVALS["1h"]))
            validity="در پنجره پنج‌ساعته" if elapsed<5*60*60*1000 else "خارج از پنجره"
            cross_status=(f" | تقاطع آخر Impulse MACD 1H: جهت {cross['direction']} | "
                          f"کندل‌های عبوری از تقاطع: {age} ({validity})")
        else:
            cross_status=" | تقاطع آخر Impulse MACD 1H: یافت نشد"
    return f"{symbol}: {compact_hourly_market_label(phase)} | {market_metrics_text(symbol,ticker)}{cross_status}"
ADX_LENGTH=14
rsi_values = rsi

def rolling_extreme(values: list[float], length: int, highest: bool) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    fn = max if highest else min
    for i in range(length - 1, len(values)):
        out[i] = fn(values[i - length + 1:i + 1])
    return out

def adx_values(candles: list[Candle], length: int = ADX_LENGTH) -> list[float | None]:
    """Calculate standard Wilder ADX from the supplied candle timeframe."""
    n = len(candles)
    result: list[float | None] = [None] * n
    if n < (2 * length):
        return result

    plus_dm: list[float] = [0.0] * n
    minus_dm: list[float] = [0.0] * n
    true_range: list[float] = [0.0] * n
    for i in range(1, n):
        up_move = candles[i].high - candles[i - 1].high
        down_move = candles[i - 1].low - candles[i].low
        plus_dm[i] = up_move if up_move > down_move and up_move > 0 else 0.0
        minus_dm[i] = down_move if down_move > up_move and down_move > 0 else 0.0
        true_range[i] = max(
            candles[i].high - candles[i].low,
            abs(candles[i].high - candles[i - 1].close),
            abs(candles[i].low - candles[i - 1].close),
        )

    smoothed_tr: list[float | None] = [None] * n
    smoothed_plus: list[float | None] = [None] * n
    smoothed_minus: list[float | None] = [None] * n
    first = length
    smoothed_tr[first] = sum(true_range[1:first + 1])
    smoothed_plus[first] = sum(plus_dm[1:first + 1])
    smoothed_minus[first] = sum(minus_dm[1:first + 1])
    for i in range(first + 1, n):
        smoothed_tr[i] = float(smoothed_tr[i - 1]) - float(smoothed_tr[i - 1]) / length + true_range[i]
        smoothed_plus[i] = float(smoothed_plus[i - 1]) - float(smoothed_plus[i - 1]) / length + plus_dm[i]
        smoothed_minus[i] = float(smoothed_minus[i - 1]) - float(smoothed_minus[i - 1]) / length + minus_dm[i]

    dx: list[float | None] = [None] * n
    for i in range(first, n):
        tr = smoothed_tr[i]
        if tr is None:
            continue
        if tr == 0:
            dx[i] = 0.0
            continue
        pdi = 100.0 * float(smoothed_plus[i]) / tr
        mdi = 100.0 * float(smoothed_minus[i]) / tr
        denominator = pdi + mdi
        dx[i] = 100.0 * abs(pdi - mdi) / denominator if denominator else 0.0

    seed_index = 2 * length - 1
    if seed_index >= n or any(v is None for v in dx[first:seed_index + 1]):
        return result
    result[seed_index] = sum(float(v) for v in dx[first:seed_index + 1]) / length
    for i in range(seed_index + 1, n):
        if dx[i] is not None and result[i - 1] is not None:
            result[i] = ((float(result[i - 1]) * (length - 1)) + float(dx[i])) / length
    return result

def _wma(values: list[float], length: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    denom = length * (length + 1) / 2
    for i in range(length - 1, len(values)):
        window = values[i-length+1:i+1]
        out[i] = sum(v * (j + 1) for j, v in enumerate(window)) / denom
    return out

def _rolling_mean_deviation(values: list[float], length: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    for i in range(length - 1, len(values)):
        window = values[i-length+1:i+1]
        mean = sum(window) / length
        out[i] = sum(abs(v - mean) for v in window) / length
    return out

def _rolling_midpoint(candles: list[Candle], length: int) -> list[float | None]:
    highs = rolling_extreme([c.high for c in candles], length, True)
    lows = rolling_extreme([c.low for c in candles], length, False)
    return [((float(h) + float(l)) / 2.0) if h is not None and l is not None else None
            for h, l in zip(highs, lows)]

def _stoch_series(candles: list[Candle], length: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(candles)
    for i in range(length - 1, len(candles)):
        highest = max(c.high for c in candles[i-length+1:i+1])
        lowest = min(c.low for c in candles[i-length+1:i+1])
        span = highest - lowest
        out[i] = None if span == 0 else 100.0 * (candles[i].close - lowest) / span
    return out

def _stoch_rsi_series(closes: list[float], rsi_length: int = 14,
                      stoch_length: int = 14) -> list[float | None]:
    rsis = rsi(closes, rsi_length)
    out: list[float | None] = [None] * len(closes)
    for i in range(len(closes)):
        if i < stoch_length - 1:
            continue
        window = rsis[i-stoch_length+1:i+1]
        if any(v is None for v in window):
            continue
        low, high = min(float(v) for v in window), max(float(v) for v in window)
        out[i] = None if high == low else 100.0 * (float(rsis[i]) - low) / (high - low)
    return out

def _dmi_series(candles: list[Candle], length: int = 14) -> tuple[list[float | None], list[float | None]]:
    n = len(candles)
    plus = [0.0] * n
    minus = [0.0] * n
    tr = [0.0] * n
    for i in range(1, n):
        up = candles[i].high - candles[i-1].high
        down = candles[i-1].low - candles[i].low
        plus[i] = up if up > down and up > 0 else 0.0
        minus[i] = down if down > up and down > 0 else 0.0
        tr[i] = max(candles[i].high-candles[i].low,
                    abs(candles[i].high-candles[i-1].close),
                    abs(candles[i].low-candles[i-1].close))
    psm: list[float | None] = [None] * n
    msm: list[float | None] = [None] * n
    tsm: list[float | None] = [None] * n
    if n > length:
        psm[length] = sum(plus[1:length+1])
        msm[length] = sum(minus[1:length+1])
        tsm[length] = sum(tr[1:length+1])
        for i in range(length+1, n):
            psm[i] = float(psm[i-1]) - float(psm[i-1])/length + plus[i]
            msm[i] = float(msm[i-1]) - float(msm[i-1])/length + minus[i]
            tsm[i] = float(tsm[i-1]) - float(tsm[i-1])/length + tr[i]
    pdi: list[float | None] = [None] * n
    mdi: list[float | None] = [None] * n
    for i in range(n):
        if tsm[i] is not None and float(tsm[i]) > 0:
            pdi[i] = 100.0 * float(psm[i]) / float(tsm[i])
            mdi[i] = 100.0 * float(msm[i]) / float(tsm[i])
    return pdi, mdi

def _rating_status(score: float | None) -> str:
    if score is None or not math.isfinite(score):
        return "N/A"
    return "BUY" if score > 0.1 else "SELL" if score < -0.1 else "NEUTRAL"

def _technical_rating_adx_value(adx_now: float, adx_previous: float,
                                 plus_di: float, minus_di: float) -> float:
    """TradingView Technical Ratings ADX(14,14): buy on rising ADX, sell on falling ADX."""
    if adx_now > 20.0 and adx_now > adx_previous and plus_di > minus_di:
        return 1.0
    if adx_now > 20.0 and adx_now < adx_previous and plus_di < minus_di:
        return -1.0
    return 0.0

def calculate_technical_rating(candles: list[Candle]) -> str:
    """Return TradingView-style Overall Technical Rating from closed OHLCV bars."""
    if len(candles) < 260:
        return "N/A"
    close = [c.close for c in candles]
    high = [c.high for c in candles]
    low = [c.low for c in candles]
    volume = [max(0.0, c.volume) for c in candles]
    price = close[-1]
    ma_ratings: list[float] = []
    other_ratings: list[float] = []

    def add_rating(target: list[float], value: float | None) -> None:
        if value is not None and math.isfinite(float(value)):
            target.append(float(value))

    # 15 Moving Average ratings: SMA/EMA 10,20,30,50,100,200 + HMA9 + VWMA20 + Ichimoku.
    for length in (10, 20, 30, 50, 100, 200):
        series = sma(close, length)
        add_rating(ma_ratings, math.copysign(1.0, price-float(series[-1])) if series[-1] is not None and price != float(series[-1]) else 0.0 if series[-1] is not None else None)
    for length in (10, 20, 30, 50, 100, 200):
        series = ema(close, length)
        add_rating(ma_ratings, math.copysign(1.0, price-float(series[-1])) if series[-1] is not None and price != float(series[-1]) else 0.0 if series[-1] is not None else None)
    wma_half = _wma(close, 4)
    wma_full = _wma(close, 9)
    hma_source = [2.0*float(a)-float(b) if a is not None and b is not None else 0.0
                  for a,b in zip(wma_half,wma_full)]
    hma = _wma(hma_source, 3)
    add_rating(ma_ratings, math.copysign(1.0, price-float(hma[-1])) if hma[-1] is not None and price != float(hma[-1]) else 0.0 if hma[-1] is not None else None)
    vwma: list[float | None] = [None] * len(close)
    for i in range(19, len(close)):
        vol_sum = sum(volume[i-19:i+1])
        if vol_sum > 0:
            vwma[i] = sum(close[j]*volume[j] for j in range(i-19,i+1))/vol_sum
    add_rating(ma_ratings, math.copysign(1.0, price-float(vwma[-1])) if vwma[-1] is not None and price != float(vwma[-1]) else 0.0 if vwma[-1] is not None else None)

    conversion = _rolling_midpoint(candles, 9)
    base = _rolling_midpoint(candles, 26)
    span_b = _rolling_midpoint(candles, 52)
    span_a: list[float | None] = [None] * len(close)
    for i in range(len(close)):
        if conversion[i] is not None and base[i] is not None:
            span_a[i] = (float(conversion[i])+float(base[i]))/2.0
    cloud_index = len(close)-1-26
    if cloud_index >= 0 and all(x[cloud_index] is not None for x in (span_a,span_b)) and all(x[-1] is not None for x in (conversion,base)):
        lead1, lead2 = float(span_a[cloud_index]), float(span_b[cloud_index])
        con, bas = float(conversion[-1]), float(base[-1])
        bull = lead1 > lead2 and bas > lead1 and con > bas and price > con
        bear = lead1 < lead2 and bas < lead1 and con < bas and price < con
        add_rating(ma_ratings, 1.0 if bull else -1.0 if bear else 0.0)

    # 11 oscillator ratings, using TradingView TechnicalRating v3 conditions.
    rsi = rsi_values(close, 14)
    if len(rsi) > 1 and rsi[-1] is not None and rsi[-2] is not None:
        add_rating(other_ratings, 1.0 if rsi[-1] < 30 and rsi[-2] < rsi[-1] else -1.0 if rsi[-1] > 70 and rsi[-2] > rsi[-1] else 0.0)

    raw_stoch = _stoch_series(candles,14)
    k_stoch = sma(raw_stoch,3)
    d_stoch = sma([float(v) if v is not None else None for v in k_stoch],3)
    if k_stoch[-1] is not None and d_stoch[-1] is not None:
        add_rating(other_ratings, 1.0 if k_stoch[-1] < 20 and d_stoch[-1] < 20 and k_stoch[-1] > d_stoch[-1] else -1.0 if k_stoch[-1] > 80 and d_stoch[-1] > 80 and k_stoch[-1] < d_stoch[-1] else 0.0)

    typical = [(h+l+c)/3.0 for h,l,c in zip(high,low,close)]
    cci_sma = sma(typical,20)
    cci_dev = _rolling_mean_deviation(typical,20)
    cci = [((typical[i]-float(cci_sma[i]))/(0.015*float(cci_dev[i])))
           if cci_sma[i] is not None and cci_dev[i] is not None and cci_dev[i] > 0 else None
           for i in range(len(close))]
    if cci[-1] is not None and cci[-2] is not None:
        add_rating(other_ratings, 1.0 if cci[-1] < -100 and cci[-1] > cci[-2] else -1.0 if cci[-1] > 100 and cci[-1] < cci[-2] else 0.0)

    adx = adx_values(candles,14)
    pdi, mdi = _dmi_series(candles,14)
    if adx[-1] is not None and adx[-2] is not None and pdi[-1] is not None and mdi[-1] is not None:
        add_rating(other_ratings, _technical_rating_adx_value(
            float(adx[-1]), float(adx[-2]), float(pdi[-1]), float(mdi[-1])
        ))

    hl2 = [(h+l)/2.0 for h,l in zip(high,low)]
    ao_fast, ao_slow = sma(hl2,5), sma(hl2,34)
    ao = [float(a)-float(b) if a is not None and b is not None else None for a,b in zip(ao_fast,ao_slow)]
    if len(ao)>=3 and all(v is not None for v in ao[-3:]):
        a0,a1,a2 = float(ao[-1]),float(ao[-2]),float(ao[-3])
        bull = (a1 <= 0 < a0) or (a0 > 0 and a1 > 0 and a0 > a1 and a2 > a1)
        bear = (a1 >= 0 > a0) or (a0 < 0 and a1 < 0 and a0 < a1 and a2 < a1)
        add_rating(other_ratings, 1.0 if bull else -1.0 if bear else 0.0)

    if len(close)>10:
        momentum_now, momentum_prev = close[-1]-close[-11], close[-2]-close[-12]
        add_rating(other_ratings, 1.0 if momentum_now > momentum_prev else -1.0 if momentum_now < momentum_prev else 0.0)

    macd_line = [float(a)-float(b) for a,b in zip(ema(close,12),ema(close,26))]
    macd_signal = ema(macd_line,9)
    if macd_signal[-1] is not None:
        add_rating(other_ratings, 1.0 if macd_line[-1] > macd_signal[-1] else -1.0 if macd_line[-1] < macd_signal[-1] else 0.0)

    stoch_rsi_raw = _stoch_rsi_series(close,14,14)
    k_srsi = sma(stoch_rsi_raw,3)
    d_srsi = sma([float(v) if v is not None else None for v in k_srsi],3)
    ema50 = ema(close,50)
    if k_srsi[-1] is not None and d_srsi[-1] is not None and ema50[-1] is not None:
        down_trend, up_trend = price < float(ema50[-1]), price > float(ema50[-1])
        add_rating(other_ratings, 1.0 if down_trend and k_srsi[-1] < 20 and d_srsi[-1] < 20 and k_srsi[-1] > d_srsi[-1] else -1.0 if up_trend and k_srsi[-1] > 80 and d_srsi[-1] > 80 and k_srsi[-1] < d_srsi[-1] else 0.0)

    wr: list[float | None] = [None] * len(close)
    for i in range(13,len(close)):
        hh=max(high[i-13:i+1]); ll=min(low[i-13:i+1])
        wr[i] = None if hh == ll else -100.0*(hh-close[i])/(hh-ll)
    if wr[-1] is not None and wr[-2] is not None:
        add_rating(other_ratings, 1.0 if wr[-1] < -80 and wr[-1] > wr[-2] else -1.0 if wr[-1] > -20 and wr[-1] < wr[-2] else 0.0)

    ema13 = ema(close,13)
    if ema13[-1] is not None and ema13[-2] is not None and ema50[-1] is not None:
        bull_power, bear_power = high[-1]-float(ema13[-1]), low[-1]-float(ema13[-1])
        bull_prev, bear_prev = high[-2]-float(ema13[-2]), low[-2]-float(ema13[-2])
        up_trend, down_trend = price > float(ema50[-1]), price < float(ema50[-1])
        add_rating(other_ratings, 1.0 if up_trend and bear_power < 0 and bear_power > bear_prev else -1.0 if down_trend and bull_power > 0 and bull_power < bull_prev else 0.0)

    bp: list[float] = []
    tr: list[float] = []
    for i,candle in enumerate(candles):
        prev_close = candles[i-1].close if i else candle.close
        bp.append(candle.close-min(candle.low,prev_close))
        tr.append(max(candle.high,candles[i-1].close if i else candle.close)-min(candle.low,candles[i-1].close if i else candle.close))
    uo = None
    if len(close)>=28:
        def ratio(length: int) -> float | None:
            den=sum(tr[-length:])
            return None if den == 0 else sum(bp[-length:])/den
        r7, r14, r28 = ratio(7), ratio(14), ratio(28)
        if r7 is not None and r14 is not None and r28 is not None:
            uo = 100.0*(4.0*r7+2.0*r14+r28)/7.0
    if uo is not None:
        add_rating(other_ratings, 1.0 if uo > 70 else -1.0 if uo < 30 else 0.0)

    ma_score = sum(ma_ratings)/len(ma_ratings) if ma_ratings else None
    other_score = sum(other_ratings)/len(other_ratings) if other_ratings else None
    if ma_score is None and other_score is None:
        return "N/A"
    total_score = ((ma_score or 0.0)+(other_score or 0.0))/2.0 if ma_score is not None and other_score is not None else (ma_score if ma_score is not None else other_score)
    return _rating_status(total_score)

def analyze_hourly_market_phase(candles: list[Candle]) -> dict[str, Any]:
    """Analyze 1H regime/phase and MACD-location for reporting and end-phase gating."""
    unavailable = {
        "regime": "نامشخص", "phase": "نامشخص",
        "trend_score": None, "range_score": None,
        "macd_event": "بدون داده کافی", "detail": "داده کافی نیست",
    }
    # fetch_candles() already removes the still-forming candle.
    if len(candles) < 80:
        return unavailable

    closes = [c.close for c in candles]
    highs = [c.high for c in candles]
    lows = [c.low for c in candles]
    adx = adx_values(candles, 14)
    rsi = rsi_values(closes, 14)
    md, sig = impulse(candles)
    if any(v is None for v in (adx[-1], adx[-4], rsi[-1], md[-1], sig[-1])):
        return unavailable

    lookback = 20
    travel = abs(closes[-1] - closes[-1-lookback])
    path = sum(abs(closes[i] - closes[i-1])
               for i in range(len(closes)-lookback, len(closes)))
    efficiency = travel / path if path > 0 else 0.0

    widths = []
    for end_idx in range(len(closes)-50, len(closes)+1):
        window = closes[end_idx-20:end_idx]
        if len(window) == 20:
            mean = sum(window) / 20.0
            variance = sum((x-mean)**2 for x in window) / 20.0
            widths.append(4.0 * math.sqrt(variance) / mean if mean else 0.0)
    baseline = sorted(widths[:-1])[len(widths[:-1])//2] if len(widths) > 2 else None
    compressed = bool(widths and baseline is not None and widths[-1] <= baseline * 1.10)

    adx_now, adx_prior = float(adx[-1]), float(adx[-4])
    range_score = ((35 if adx_now < 20 else 0)
                   + (35 if efficiency < 0.25 else 0)
                   + (30 if compressed else 0))
    hi, lo = max(highs[-48:]), min(lows[-48:])
    location = (closes[-1]-lo)/(hi-lo) if hi > lo else 0.5
    near_high, near_low = location >= 0.80, location <= 0.20

    histogram = [
        float(a)-float(b) if a is not None and b is not None else None
        for a, b in zip(md, sig)
    ]
    cross_age = None
    cross_direction = None
    for age in range(9):
        idx = len(histogram)-1-age
        if idx <= 0 or histogram[idx] is None or histogram[idx-1] is None:
            continue
        previous, current = float(histogram[idx-1]), float(histogram[idx])
        if previous <= 0 < current:
            cross_age, cross_direction = age, "bullish"
            break
        if previous >= 0 > current:
            cross_age, cross_direction = age, "bearish"
            break

    macd_event = "بدون تقاطع تازه"
    warning = ""
    if cross_age is not None and cross_age <= 3:
        if cross_direction == "bearish" and near_high:
            macd_event = "تقاطع نزولی نزدیک سقف"
            warning = "هشدار برگشت/تضعیف صعود؛ نیازمند تأیید قیمت"
        elif cross_direction == "bullish" and near_low:
            macd_event = "تقاطع صعودی نزدیک کف"
            warning = "هشدار برگشت/تضعیف نزول؛ نیازمند تأیید قیمت"
        elif cross_direction == "bullish" and near_high:
            macd_event = "تقاطع صعودی نزدیک سقف"
            warning = "شتاب صعودی/احتمال شکست؛ نه الزاماً برگشت"
        elif cross_direction == "bearish" and near_low:
            macd_event = "تقاطع نزولی نزدیک کف"
            warning = "شتاب نزولی/احتمال شکست کف؛ نه الزاماً برگشت"

    if range_score >= 65:
        return {
            "regime": "رنج", "phase": "بازار خنثی",
            "trend_score": 100-range_score, "range_score": range_score,
            "macd_event": macd_event,
            "detail": "ADX %.1f | ER %.2f | فشردگی نوسان %s | جایگاه %.0f%%" %
                      (adx_now, efficiency, "بله" if compressed else "خیر", location*100)
                      + ((" | " + warning) if warning else ""),
        }

    e20, e50 = ema(closes, 20), ema(closes, 50)
    bull = (e20[-1] is not None and e50[-1] is not None
            and e20[-1] > e50[-1] and e20[-1] > e20[-4])
    bear = (e20[-1] is not None and e50[-1] is not None
            and e20[-1] < e50[-1] and e20[-1] < e20[-4])
    hist_tail = [float(x) for x in histogram[-4:] if x is not None]
    if len(hist_tail) < 4:
        return unavailable
    hist_rising = hist_tail[-1] > hist_tail[-2] > hist_tail[-3]
    hist_falling = hist_tail[-1] < hist_tail[-2] < hist_tail[-3]
    macd_bull = float(md[-1]) > float(sig[-1])
    macd_bear = float(md[-1]) < float(sig[-1])

    # Early trend recognition: do not wait for EMA20/EMA50 alignment or a
    # high 1h ADX reading. Require price/EMA20 structure, EMA20 slope,
    # aligned Impulse MACD, a strengthening histogram, and minimum ER.
    ema20_rising = float(e20[-1]) > float(e20[-4])
    ema20_falling = float(e20[-1]) < float(e20[-4])
    early_bull = (
        not bull and closes[-1] > float(e20[-1]) and ema20_rising
        and macd_bull and hist_rising and efficiency >= 0.25
    )
    early_bear = (
        not bear and closes[-1] < float(e20[-1]) and ema20_falling
        and macd_bear and hist_falling and efficiency >= 0.25
    )
    early_direction = "صعودی" if early_bull else "نزولی" if early_bear else None
    direction = ("صعودی" if bull and macd_bull else
                 "نزولی" if bear and macd_bear else early_direction)
    weakening = (hist_falling if direction == "صعودی" else
                 hist_rising if direction == "نزولی" else False)
    rsi_now = float(rsi[-1])

    trend_score = min(100, (30 if adx_now >= 25 else 15 if adx_now >= 20 else 0)
                      + (25 if efficiency >= 0.45 else 12 if efficiency >= 0.30 else 0)
                      + (25 if direction else 0)
                      + (20 if ((hist_rising if direction == "صعودی" else hist_falling)
                                and direction) else 0))
    if direction is None:
        phase = "گذار / نامشخص"
    elif early_direction is not None:
        phase = "ابتدای روند"
    elif cross_age is not None and cross_age <= 4 and adx_now < 25:
        phase = "ابتدای روند"
    elif adx_now >= 22 and not weakening and efficiency >= 0.30:
        phase = "میانه روند"
    elif weakening and (adx_now < adx_prior
                        or (direction == "صعودی" and (rsi_now >= 68 or near_high))
                        or (direction == "نزولی" and (rsi_now <= 32 or near_low))):
        phase = "انتهای روند / احتمال فرسودگی"
    else:
        phase = "روند در حال شکل‌گیری"

    return {
        "regime": "روند " + direction if direction else "گذار / بدون جهت معتبر",
        "phase": phase, "trend_score": trend_score, "range_score": range_score,
        "macd_event": macd_event,
        "detail": "ADX %.1f | ER %.2f | RSI %.1f | جایگاه محدوده %.0f%%" %
                  (adx_now, efficiency, rsi_now, location*100)
                  + ((" | " + warning) if warning else ""),
    }

def compact_hourly_market_label(phase: dict[str, Any] | None) -> str:
    """Return concise Persian 1h direction and phase; never expose numeric scores."""
    if not isinstance(phase, dict):
        return "نامشخص - نامشخص"
    regime = str(phase.get("regime", "نامشخص"))
    if regime == "رنج":
        return "رنج -"
    if "صعودی" in regime:
        direction = "صعودی"
    elif "نزولی" in regime:
        direction = "نزولی"
    else:
        direction = "گذار"
    phase_name = str(phase.get("phase", "نامشخص"))
    if "ابتدای روند" in phase_name:
        stage = "ابتدای روند"
    elif "میانه روند" in phase_name:
        stage = "میانه روند"
    elif "انتهای روند" in phase_name:
        stage = "انتهای روند"
    elif "شکل‌گیری" in phase_name:
        stage = "در حال شکل‌گیری"
    elif "خنثی" in phase_name:
        stage = "خنثی"
    else:
        stage = "نامشخص"
    return f"{direction} - {stage}"

def signal_timeframe_rating(symbol, signal_time_ms):
    """Capture the latest closed 4h Technical Rating for the asset and BTC."""
    output={}
    signal_time_ms=int(signal_time_ms or time.time()*1000)
    for label,instrument in (("asset",symbol),("btc","PF_XBTUSD")):
        try:
            candles=fetch_candles(instrument,"4h")
            eligible=[c for c in candles if c.time+INTERVALS["4h"]<=signal_time_ms]
            output[label]=calculate_technical_rating(eligible) if len(eligible)>=260 else "N/A"
        except Exception as exc:
            LOG.warning("Signal-time 4h rating unavailable for %s: %s",instrument,exc)
            output[label]="N/A"
    return output

def motor_initial_macd_direction_line(engine_id):
    """Report the latest closed BTC Impulse MACD direction for this motor initial timeframe."""
    timeframe = "1h" if int(engine_id) == 1 else "30m"
    try:
        candles = fetch_candles("PF_XBTUSD", timeframe)
        macd_line, signal_line = impulse(candles)
        if not macd_line or not signal_line or macd_line[-1] is None or signal_line[-1] is None:
            direction = "نامشخص"
        elif macd_line[-1] > signal_line[-1]:
            direction = "صعودی (BUY)"
        elif macd_line[-1] < signal_line[-1]:
            direction = "نزولی (SELL)"
        else:
            direction = "خنثی"
    except Exception as exc:
        LOG.warning("Motor %s initial BTC Impulse MACD direction unavailable: %s", engine_id, exc)
        direction = "در دسترس نیست"
    return f"جهت آخرین Impulse MACD بیت‌کوین در تایم‌فریم مبنای موتور ({timeframe}): {direction}"


def report_indicator_lines(symbol):
    timeframes=("5m","15m","30m","1h","4h","1d")
    ratings={};macd={}
    for tf in timeframes:
        try:
            cs=fetch_candles(symbol,tf)
            ratings[tf]=calculate_technical_rating(cs) if len(cs)>=260 else "N/A"
            md,sg=impulse(cs)
            macd[tf]="BUY" if md and sg and md[-1] is not None and sg[-1] is not None and md[-1]>sg[-1] else "SELL" if md and sg and md[-1] is not None and sg[-1] is not None and md[-1]<sg[-1] else "N/A"
        except Exception as exc:
            ratings[tf]="N/A";macd[tf]="N/A";LOG.warning("Report indicators unavailable for %s %s: %s",symbol,tf,exc)
    icons={"BUY":"🟢","SELL":"🔴","NEUTRAL":"⚪","N/A":"⚪"}
    return [
        "   Technical Rating: "+" | ".join(f"{tf}: {icons.get(ratings[tf], '⚪')}" for tf in timeframes),
        "   Impulse MACD: "+" | ".join(f"{tf}: {macd[tf]}" for tf in timeframes)
    ]

def report_heading(report_type, engine_id, report_number=None):
    """Make every delivered report identify its type, sequence and owning motor."""
    engine_id = int(engine_id)
    smc_status = "SMC برقرار نیست\n"
    if report_type == "automatic":
        heading = (f"گزارش اتومات شماره {int(report_number)} | موتور {engine_id}"
                   if report_number is not None else f"گزارش اتومات | موتور {engine_id}")
    elif report_type == "manual":
        heading = f"گزارش دستی | موتور {engine_id} | سیگنال‌های روزانه موتور {engine_id}"
    elif report_type == "daily_aggregate":
        number = f" شماره {int(report_number)}" if report_number is not None else ""
        heading = f"گزارش تجمیعی روزانه{number} | موتور {engine_id} | سیگنال‌های روزانه موتور {engine_id}"
    elif report_type == "pending":
        heading = f"گزارش اتومات معوق | موتور {engine_id}"
    else:
        heading = f"گزارش | موتور {engine_id}"
    return smc_status + heading


def shared_basket_counts(state):
    """Count the shared BUY/SELL baskets independently of the BTC scan gate."""
    shared = state.get("shared_directional_baskets")
    if not isinstance(shared, dict) or not shared:
        snapshot = state.get("last_baskets")
        if isinstance(snapshot, dict) and isinstance(snapshot.get("directions"), dict):
            shared = snapshot["directions"]
    if not isinstance(shared, dict):
        return {}
    counts = {}
    for direction in ("BUY", "SELL"):
        side = shared.get(direction, {})
        if not isinstance(side, dict):
            side = {}
        def symbols(rows):
            output = []
            for row in rows if isinstance(rows, (list, tuple)) else []:
                if isinstance(row, dict):
                    symbol = row.get("symbol")
                elif isinstance(row, (list, tuple)) and row:
                    symbol = row[0]
                else:
                    symbol = None
                if symbol:
                    output.append(str(symbol).upper())
            return output
        movers = symbols(side.get("movers", []))
        adx_er = symbols(side.get("adx_er", []))
        daily_movers = symbols(side.get("daily_movers", []))
        counts[direction] = {
            "movers": len(movers),
            "adx_er": len(adx_er),
            "daily_movers": len(daily_movers),
            "union": len(set(movers + adx_er + daily_movers)),
        }
    return counts


def _window_report_lines(state, engine_id, engine_report, now_ms=None):
    """Describe the current motor window/no-window clock at the top of every report."""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    gate = engine_report.get("gate", {}) if isinstance(engine_report, dict) else {}
    gate = gate if isinstance(gate, dict) else {}
    lifecycle_key = "btc_scan_lifecycle" if int(engine_id) == 1 else "btc_scan_lifecycle_30m"
    lifecycle = state.get(lifecycle_key, {}) if isinstance(state, dict) else {}
    lifecycle = lifecycle if isinstance(lifecycle, dict) else {}
    no_window = state.get("no_window_scan", {}) if isinstance(state, dict) else {}
    no_window = no_window if isinstance(no_window, dict) else {}

    def local_time(value):
        try:
            return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc).astimezone(REPORT_TZ).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return "نامشخص"

    def remaining(value):
        try:
            ms = max(0, int(value) - now_ms)
            minutes = ms // 60000
            seconds = (ms % 60000) // 1000
            return f"{minutes // 60} ساعت و {minutes % 60} دقیقه و {seconds} ثانیه"
        except Exception:
            return "نامشخص"

    if no_window.get("status") == "active" and int(no_window.get("end_ms", 0) or 0) > now_ms:
        start_ms = int(no_window.get("start_ms") or 0)
        end_ms = int(no_window.get("end_ms") or 0)
        status = str(no_window.get("status", "نامشخص"))
        active = status == "active" and end_ms > now_ms
        reason = gate.get("reason")
        lines = [
            "",
            "━━ وضعیت پنجره / اسکن بی‌پنجره ━━",
            f"حالت: {'اسکن بی‌پنجره فعال' if active else 'اسکن بی‌پنجره پایان‌یافته/لغوشده'}",
            f"زمان شروع اسکن بی‌پنجره: {local_time(start_ms)} تهران",
            f"زمان پایان برنامه‌ریزی‌شده: {local_time(end_ms)} تهران",
            f"زمان باقی‌مانده: {remaining(end_ms) if active else '۰؛ اسکن بی‌پنجره فعال نیست'}",
        ]
        if gate.get("direction"):
            lines.append(f"جهت اسکن این موتور بر اساس آخرین تقاطع BTC: {gate.get('direction')}")
        if reason and not gate.get("active"):
            lines.append(f"وضعیت چرخه: متوقف موقت — {reason}")
        return lines

    start_ms = int(lifecycle.get("start_ms") or gate.get("scan_started_ms") or 0)
    end_ms = int(lifecycle.get("end_ms") or gate.get("scan_ends_ms") or 0)
    status = str(lifecycle.get("status", ""))
    if start_ms and end_ms:
        active = status == "active" and end_ms > now_ms
        if active and not gate.get("active"):
            display_status = "متوقف موقت؛ پنجره باز است و چرخه تا رفع مانع اجرا نمی‌شود"
        elif active:
            display_status = "باز و در حال اسکن"
        elif status in ("end_pending", "ended") or now_ms >= end_ms:
            display_status = "بسته"
        else:
            display_status = status or "نامشخص"
        return [
            "",
            "━━ وضعیت پنجره BTC ━━",
            f"وضعیت پنجره: {display_status}",
            f"زمان شروع پنجره: {local_time(start_ms)} تهران",
            f"زمان پایان پنجره: {local_time(end_ms)} تهران",
            f"زمان باقی‌مانده پنجره: {remaining(end_ms) if active else '۰؛ پنجره فعال نیست'}",
            *([f"علت توقف چرخه: {gate.get('reason')}"] if active and not gate.get("active") and gate.get("reason") else []),
        ]
    return [
        "",
        "━━ وضعیت پنجره BTC ━━",
        "وضعیت پنجره: بسته / هنوز شروع نشده",
        "زمان شروع پنجره: ثبت نشده",
        "زمان باقی‌مانده پنجره: ۰",
        *([f"علت: {gate.get('reason')}"] if gate.get("reason") else []),
    ]


def basket_sources_text(sources):
    labels = {
        "6H_MOVERS": "۶ساعته MOVERS",
        "6H_ADX_ER": "۶ساعته ADX+ER",
        "24H_MOVERS": "۲۴ساعته MOVERS",
    }
    if not isinstance(sources, (list, tuple, set)):
        sources = []
    names = [labels.get(str(source), str(source)) for source in sources]
    return "، ".join(names) if names else "نامشخص"


def build_message(signals,state,tickers,manual=False,basket=None,engine_id=1):
    # A manual report is built from one engine's isolated state. Prefer that
    # engine's own latest cycle report; only use the legacy shared map when
    # the engine-local report is absent.
    engine_report=state.get("last_filter_report",{})
    if not isinstance(engine_report,dict) or not engine_report:
        reports_by_engine=state.get("last_filter_reports",{})
        engine_report=reports_by_engine.get(str(engine_id),{}) if isinstance(reports_by_engine,dict) else {}
    gate_active=bool(((engine_report or {}).get("gate") or {}).get("active"))
    title_prefix="🟡 دروازه BTC فعال | " if gate_active else ""
    lines=[f"{title_prefix}🔷 Scanner 5 | MOTOR {int(engine_id)} | Kraken Futures | {datetime.now(REPORT_TZ):%Y-%m-%d %H:%M:%S} Tehran"]
    lines.extend(_window_report_lines(state, engine_id, engine_report))
    lines.extend(["","━━ BTC STATUS ━━"])
    lines.append(motor_initial_macd_direction_line(engine_id))
    for sym in ("PF_XBTUSD","PF_XAUTUSD"):
        try:txt=context_text(sym,tickers.get(sym,{}))
        except Exception as exc:txt=f"{sym}: وضعیت بازار در دسترس نیست ({exc})"
        if sym=="PF_XAUTUSD":lines.extend(["","━━ XAUT / GOLD STATUS ━━"])
        lines.append(txt)
        lines.extend(report_indicator_lines(sym))
    # Basket inventory is a shared live input and remains populated even when
    # a motor's BTC gate is inactive; never derive it from the gated scan funnel.
    basket_counts = shared_basket_counts(state)
    if basket_counts:
        lines.extend(["", "━━ SHARED DIRECTIONAL BASKETS ━━"])
        for direction in ("BUY", "SELL"):
            row = basket_counts[direction]
            lines.append(
                f"{direction} | سبد رشد/افت ۶ساعته: {row['movers']} | "
                f"سبد ADX+ER: {row['adx_er']} | سبد تغییر روزانه: {row['daily_movers']} | "
                f"اجتماع بدون تکرار: {row['union']}"
            )
    if manual:
        snapshot = state.get("last_baskets") if isinstance(state.get("last_baskets"), dict) else {}
        lifecycle_key = "btc_scan_lifecycle" if int(engine_id)==1 else "btc_scan_lifecycle_30m"
        lifecycle = state.get(lifecycle_key) if isinstance(state.get(lifecycle_key), dict) else {}
        basket_direction = lifecycle.get("direction") or snapshot.get("direction") or state.get("last_basket_direction")
        snapshot_direction = snapshot.get("direction")
        cross_time_ms = lifecycle.get("cross_time_ms") or snapshot.get("cross_time_ms") or state.get("last_basket_cross_time_ms")
        lines.append("سبدهای مشترک BUY و SELL مستقل از تقاطع BTC آماده‌اند؛ هر موتور هنگام تقاطع، فقط سبد هم‌جهت را مصرف می‌کند.")
        lines.append("جهت آخرین تقاطع بیت‌کوین و مبنای سبدها: " + str(basket_direction or "نامشخص"))
        if snapshot_direction and basket_direction and snapshot_direction != basket_direction:
            lines.append("توجه: فهرست ذخیره‌شده هنوز با جهت تقاطع جدید بازرتبه‌بندی نشده است؛ داده‌های سبد جدید کامل نیست.")
        if cross_time_ms:
            try:
                cross_dt = datetime.fromtimestamp(int(cross_time_ms)/1000, tz=timezone.utc).astimezone(REPORT_TZ)
                lines.append(f"زمان تقاطع مبنا: {cross_dt:%Y-%m-%d %H:%M:%S} تهران")
            except Exception:
                pass
        lines.extend(["",f"━━ آرشیو همه سیگنال‌های موتور {int(engine_id)} ━━"])
        items=[]
        history=state.get("daily_signal_history",[])
        for item in history if isinstance(history,list) else []:
            try:
                if int(item.get("engine_id",1) or 1) != int(engine_id):
                    continue
                dt=datetime.fromtimestamp(int(item["signal_time_ms"])/1000,tz=timezone.utc).astimezone(REPORT_TZ)
                items.append((dt,item))
            except Exception:
                continue
        items.sort(key=lambda pair:pair[0])
        lines.append(f"کل سیگنال‌های ثبت‌شده موتور {engine_id}: {len(items)}")
        if not items:
            lines.append("هنوز سیگنالی برای این موتور ثبت نشده است.")
        for dt,item in items:
            symbol=item.get("symbol","N/A")
            lines.append(signal_report_line(item,tickers.get(symbol,{})))
        # The final section of the manual report is always the last completed
        # scan's sequential filter funnel and per-stage rejections.
        lines.extend(["","━━ LAST CYCLE FILTER RESULTS ━━"])
        fr=engine_report or state.get("last_filter_report")
        if isinstance(fr,dict) and str(fr.get("report_version","")).startswith("scanner5-four-stage-v1"):
            funnel=fr.get("funnel")
            labels=(
                ("macd_signal_slope_15m","شیب خط سیگنال MACD پانزده‌دقیقه‌ای"),
                ("macd_signal_slope_5m","MACD معمولی پنج‌دقیقه‌ای؛ شیب مختلط"),
                ("macd_signal_slope_1m","MACD معمولی یک‌دقیقه‌ای؛ شیب مختلط"),
            )
            if isinstance(funnel,dict):
                for key,label in labels:
                    row=funnel.get(key,{})
                    entered=int(row.get("entered",0) or 0)
                    rejected=int(row.get("rejected",0) or 0)
                    passed=int(row.get("passed",0) or 0)
                    lines.append(
                        f"{label} | ورودی ⚫ {entered} | ردشده 🔴 {rejected} | خروجی 🟢 {passed}"
                    )
            else:
                lines.append("جزئیات زنجیره فیلترها در state این چرخه موجود نیست.")
        else:
            lines.append("گزارش زنجیره‌ای معتبر برای آخرین چرخه موجود نیست.")
    else:
        lines.extend(["","━━ NEW SIGNALS THIS CYCLE ━━"])
        if not signals:
            lines.append("در این چرخه سیگنال تأییدشده‌ای وجود ندارد.")
        for item in signals:
            symbol=item.get("symbol","N/A")
            lines.append(signal_report_line(item,tickers.get(symbol,{})))
        lines.extend(["",f"━━ آرشیو همه سیگنال‌های موتور {int(engine_id)} ━━"])
        history=state.get("daily_signal_history",[])
        items=[]
        for item in history if isinstance(history,list) else []:
            try:
                if int(item.get("engine_id",1) or 1)!=int(engine_id):
                    continue
                dt=datetime.fromtimestamp(int(item["signal_time_ms"])/1000,tz=timezone.utc).astimezone(REPORT_TZ)
                items.append((dt,item))
            except Exception:
                continue
        items.sort(key=lambda pair:pair[0])
        lines.append(f"کل سیگنال‌های ثبت‌شده موتور {engine_id}: {len(items)}")
        if not items:
            lines.append("هنوز سیگنالی برای این موتور ثبت نشده است.")
        for dt,item in items:
            symbol=item.get("symbol","N/A")
            lines.append(signal_report_line(item,tickers.get(symbol,{})))
    return "\n".join(lines)

def next_auto_report_number(now=None):
    """Daily Tehran-local sequence shared by all automatic Scanner 5 reports."""
    now=now or datetime.now(REPORT_TZ)
    day=now.date().isoformat()
    path=Path(__file__).resolve().parent/"daily_report_state.json"
    with _state_lock():
        try:
            data=json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data,dict): data={}
        except Exception:
            data={}
        if data.get("auto_report_sequence_day")!=day:
            data["auto_report_sequence_day"]=day
            data["auto_report_sequence"]=0
        data["auto_report_sequence"]=int(data.get("auto_report_sequence",0) or 0)+1
        tmp=path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        tmp.replace(path)
        return data["auto_report_sequence"]

def update_daily_package(archive_dir,cycle_id,report_type,metadata,state):
    """Atomically merge reports and signals into the date-scoped archive package."""
    day_dir=archive_dir.parent
    package_path=day_dir/"daily-package.json"
    day=day_dir.parent.parent.name+day_dir.parent.name+day_dir.name
    report_name=("manual-report.txt" if report_type=="manual" else
                 "daily-aggregate.txt" if report_type=="daily_aggregate" else
                 "automatic-report.txt")

    # Manual and automatic report subprocesses can finish concurrently. Use the
    # shared state lock and merge existing package content instead of replacing it.
    with _state_lock():
        try:
            package=json.loads(package_path.read_text(encoding="utf-8"))
            if not isinstance(package,dict):
                package={}
        except Exception:
            package={}

        signals_by_key={}
        existing_signals=package.get("signals",[])
        if isinstance(existing_signals,list):
            for item in existing_signals:
                if isinstance(item,dict):
                    key=(item.get("engine_id",1),item.get("signal_time_ms"),item.get("symbol"),item.get("direction"),item.get("signal_price"))
                    signals_by_key[key]=item
        history=state.get("daily_signal_history",[])
        if isinstance(history,list):
            for item in history:
                try:
                    dt=datetime.fromtimestamp(int(item["signal_time_ms"])/1000,tz=timezone.utc).astimezone(REPORT_TZ)
                    if dt.strftime("%Y%m%d")==day:
                        key=(item.get("engine_id",metadata.get("engine_id",1)),item.get("signal_time_ms"),item.get("symbol"),item.get("direction"),item.get("signal_price"))
                        signals_by_key[key]=item
                except Exception:
                    continue
        day_signals=sorted(
            signals_by_key.values(),
            key=lambda item:int(item.get("signal_time_ms",0) or 0)
        )

        reports=package.get("reports",[])
        if not isinstance(reports,list):
            reports=[]
        relative_dir=archive_dir.relative_to(day_dir).as_posix()
        entry={
            "cycle_id":cycle_id,
            "report_type":report_type,
            "created_at_tehran":metadata.get("created_at_tehran"),
            "report_file":relative_dir+"/"+report_name,
            "metadata_file":relative_dir+"/metadata.json",
            "charts":[relative_dir+"/charts/"+p.name for p in sorted((archive_dir/"charts").glob("*.png"))],
        }
        reports_by_id={
            str(item.get("cycle_id")):item
            for item in reports if isinstance(item,dict) and item.get("cycle_id")
        }
        reports_by_id[cycle_id]=entry
        merged_reports=sorted(
            reports_by_id.values(),
            key=lambda item:str(item.get("created_at_tehran",""))
        )
        package={
            "date_tehran":day[:4]+"-"+day[4:6]+"-"+day[6:8],
            "updated_at_tehran":datetime.now(REPORT_TZ).isoformat(),
            "signal_count":len(day_signals),
            "signals":day_signals,
            "reports":merged_reports,
        }
        tmp=package_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(package,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        tmp.replace(package_path)

def _build_scan_diagnostics(state, cache, directional_baskets, per_engine, tickers_available, target_size=10):
    """Build a compact, factual record of basket readiness and both engine scans."""
    state = state if isinstance(state, dict) else {}
    cache = cache if isinstance(cache, dict) else {}
    directional_baskets = directional_baskets if isinstance(directional_baskets, dict) else {}
    per_engine = per_engine if isinstance(per_engine, dict) else {}
    source_names = {
        "movers": "6H_MOVERS",
        "adx_er": "6H_ADX_ER",
        "daily_movers": "24H_MOVERS",
    }
    basket_sides = {}
    for direction in ("BUY", "SELL"):
        side = directional_baskets.get(direction, {})
        side = side if isinstance(side, dict) else {}
        basket_sides[direction] = {}
        for source, label in source_names.items():
            rows = side.get(source, [])
            rows = rows if isinstance(rows, list) else []
            symbols = []
            for row in rows:
                if isinstance(row, dict):
                    symbol = row.get("symbol")
                elif isinstance(row, (tuple, list)) and row:
                    symbol = row[0]
                else:
                    symbol = None
                if symbol:
                    symbols.append(str(symbol).upper())
            basket_sides[direction][source] = {
                "source": label, "count": len(symbols),
                "target": int(target_size), "complete": len(symbols) >= int(target_size),
                "symbols": symbols,
            }

    engines = {}
    for engine_id in ("1", "2"):
        result = per_engine.get(engine_id, {})
        result = result if isinstance(result, dict) else {}
        if "state" not in result:
            engines[engine_id] = {
                "status": "error", "error": str(result.get("error", "engine result unavailable")),
                "gate_active": False, "scanned_count": 0, "scanned_symbols": [],
                "source_scanned_counts": {label: 0 for label in source_names.values()},
                "filters": {}, "data_error_symbols": [], "signals": 0,
            }
            continue
        basket = result.get("basket", [])
        basket = basket if isinstance(basket, list) else []
        filter_report = result.get("filter_report", {})
        filter_report = filter_report if isinstance(filter_report, dict) else {}
        gate_report = result.get("gate_report", {})
        gate_report = gate_report if isinstance(gate_report, dict) else {}
        source_counts = {label: 0 for label in source_names.values()}
        scanned_symbols = []
        for item in basket:
            if not isinstance(item, dict):
                continue
            symbol = item.get("symbol")
            if symbol:
                scanned_symbols.append(str(symbol).upper())
            for label in item.get("basket_sources", []) or []:
                if label in source_counts:
                    source_counts[label] += 1
        funnel = filter_report.get("funnel", {})
        funnel = funnel if isinstance(funnel, dict) else {}
        filters = {}
        for name, counts in funnel.items():
            counts = counts if isinstance(counts, dict) else {}
            filters[name] = {
                "entered": int(counts.get("entered", 0) or 0),
                "passed": int(counts.get("passed", 0) or 0),
                "rejected": int(counts.get("rejected", 0) or 0),
            }
        gate_active = bool(gate_report.get("active"))
        engines[engine_id] = {
            "status": "scanned" if gate_active and basket else
                      "gate_inactive" if not gate_active else "no_eligible_symbols",
            "gate_active": gate_active,
            "gate_direction": gate_report.get("direction"),
            "gate_reason": gate_report.get("reason"),
            "scanned_count": len(scanned_symbols),
            "scanned_symbols": scanned_symbols,
            "source_scanned_counts": source_counts,
            "filter_input_count": int(filter_report.get("eligible_filter_input", 0) or 0),
            "filters": filters,
            "data_errors": int(filter_report.get("data_errors", 0) or 0),
            "data_error_symbols": list(filter_report.get("data_error_symbols", []) or []),
            "signals": len(result.get("signals", []) or []),
            "filter_chain_valid": filter_report.get("chain_valid"),
        }

    all_baskets_complete = all(
        basket_sides[direction][source]["complete"]
        for direction in ("BUY", "SELL") for source in source_names
    )
    engine_statuses = [item.get("status") for item in engines.values()]
    if "error" in engine_statuses:
        scan_execution_status = "engine_error"
    elif engine_statuses == ["scanned", "scanned"]:
        scan_execution_status = "both_engines_scanned"
    elif "scanned" in engine_statuses:
        scan_execution_status = "one_engine_scanned"
    elif "gate_inactive" in engine_statuses:
        scan_execution_status = "no_active_scan_window"
    else:
        scan_execution_status = "no_eligible_symbols"
    return {
        "schema_version": 1,
        "cycle_status": "complete" if all_baskets_complete and bool(cache.get("complete")) and all(
            item.get("status") != "error" for item in engines.values()
        ) else "partial",
        "scan_execution_status": scan_execution_status,
        "tickers_available": bool(tickers_available),
        "basket": {
            "target_per_source_per_direction": int(target_size),
            "cache_complete": bool(cache.get("complete")),
            "cache_metrics_count": len(cache.get("metrics", {}) or {}),
            "pending_count": len(cache.get("pending", []) or []),
            "failed_count": len(cache.get("failed", []) or []),
            "refresh_errors": int(cache.get("last_batch_errors", 0) or 0),
            "incomplete_sources": list(state.get("directional_baskets_incomplete", []) or []),
            "directions": basket_sides,
        },
        "engines": engines,
    }


def _write_scan_diagnostics(payload, now=None):
    """Append one compact JSON record per cycle to a single daily archive."""
    now = now or datetime.now(REPORT_TZ)
    cycle_id = now.strftime("%Y%m%dT%H%M%S_%f") + f"-{os.getpid()}"
    archive_dir = SCAN_DIAGNOSTICS_DIR / now.strftime("%Y/%m/%d")
    archive_dir.mkdir(parents=True, exist_ok=True)
    record = dict(payload)
    record["cycle_id"] = cycle_id
    record["created_at_tehran"] = now.isoformat()
    target = archive_dir / "scan-diagnostics.jsonl"
    with target.open("a", encoding="utf-8") as archive:
        archive.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    LOG.info("Scanner 5 cycle diagnostics archived: %s", target)
    return target


def build_recommendation_history_report(tickers, now=None, archive_root=None, candle_fetch=None, output_root=None):
    """Render every archived recommendation against live, daily and hourly prices."""
    import gzip
    archive_root=Path(archive_root) if archive_root is not None else Path(__file__).resolve().parent/"reports"/"recommended-hourly"
    candle_fetch=candle_fetch or fetch_candles
    records=[]
    if archive_root.exists():
        for path in sorted(archive_root.rglob("*.json.gz")):
            try:
                with gzip.open(path,"rt",encoding="utf-8") as handle:
                    payload=json.load(handle)
                if isinstance(payload,list):
                    records.extend(row for row in payload if isinstance(row,dict))
            except Exception as exc:
                LOG.warning("Recommendation archive unreadable %s: %s",path,exc)
    if not records:
        return "📚 تاریخچه ارزهای پیشنهادی Scanner 5\nهنوز آرشیو معتبر پیشنهادی ثبت نشده است."

    symbols=sorted({str(row.get("symbol","")).upper() for row in records if row.get("symbol")})
    hourly_changes={}
    def hourly_change(symbol):
        try:
            candles=candle_fetch(symbol,"1h")
            if candles and candles[-1].open>0:
                return symbol,float(candles[-1].open)
        except Exception as exc:
            LOG.warning("Hourly recommendation change unavailable for %s: %s",symbol,exc)
        return symbol,None
    with ThreadPoolExecutor(max_workers=10,thread_name_prefix="recommendation-hourly") as pool:
        futures=[pool.submit(hourly_change,symbol) for symbol in symbols]
        for future in as_completed(futures):
            try:
                symbol,value=future.result()
                hourly_changes[symbol]=value
            except Exception:
                continue

    def pct(current,base):
        try:
            current=float(current);base=float(base)
            if math.isfinite(current) and math.isfinite(base) and base>0:
                return (current/base-1.0)*100.0
        except (TypeError,ValueError,OverflowError):
            pass
        return None
    def fmt(value):
        return "N/A" if value is None else f"{value:+.2f}%"
    def alignment_square(value,direction):
        if value is None or value==0 or direction not in ("BUY","SELL"):
            return "⬜"
        return "🟩" if ((direction=="BUY" and value>0) or (direction=="SELL" and value<0)) else "🟥"
    current_rows=[]
    for symbol in symbols:
        ticker=tickers.get(symbol,{}) if isinstance(tickers,dict) else {}
        try:
            current=float(ticker.get("last") or ticker.get("lastPrice"))
            if not math.isfinite(current) or current<=0: current=None
        except (TypeError,ValueError,OverflowError):
            current=None
        try:
            daily_open=float(ticker.get("open24h"))
        except (TypeError,ValueError,OverflowError):
            daily_open=None
        hourly_base=hourly_changes.get(symbol)
        current_rows.append((symbol,current,pct(current,daily_open),pct(current,hourly_base)))
    market={row[0]:row[1:] for row in current_rows}
    records.sort(key=lambda row:str(row.get("timestamp","")),reverse=True)
    lines=[
        "📚 گزارش دستی تاریخچه تمام ارزهای پیشنهادی Scanner 5",
        f"زمان گزارش: {(now or datetime.now(REPORT_TZ)).astimezone(REPORT_TZ):%Y-%m-%d %H:%M:%S} تهران",
        f"تعداد پیشنهادهای ثبت‌شده: {len(records)} | تعداد نمادهای یکتا: {len(symbols)}",
        "🟩 هم‌جهت با سیگنال | 🟥 خلاف جهت سیگنال | ⬜ بدون تغییر/داده",
        "درصدها: از زمان کشف | روزانه ۲۴ساعته | ساعتی",
        ""
    ]
    for row in records:
        symbol=str(row.get("symbol","N/A")).upper()
        direction=str(row.get("entry_setup","")).split("|",1)[0].strip().upper()
        if direction not in ("BUY","SELL"):
            direction="N/A"
        stamp=str(row.get("timestamp","N/A"))
        discovery=row.get("price")
        current,daily,hourly=market.get(symbol,(None,None,None))
        since=pct(current,discovery)
        square=alignment_square(since,direction)
        try: discovery_text=f"{float(discovery):.10g}"
        except (TypeError,ValueError,OverflowError): discovery_text="N/A"
        try: current_text=f"{float(current):.10g}" if current is not None else "N/A"
        except (TypeError,ValueError,OverflowError): current_text="N/A"
        lines.append(
            f"{square} {symbol} | {direction} | کشف {stamp} | قیمت کشف {discovery_text} | "
            f"قیمت فعلی {current_text} | از کشف {alignment_square(since,direction)} {fmt(since)} | "
            f"روزانه {alignment_square(daily,direction)} {fmt(daily)} | "
            f"ساعتی {alignment_square(hourly,direction)} {fmt(hourly)}"
        )
    report="\n".join(lines)
    report_dir=(Path(output_root) if output_root is not None else
                Path(__file__).resolve().parent/"reports"/"recommended-history")/datetime.now(REPORT_TZ).strftime("%Y/%m/%d")
    report_dir.mkdir(parents=True,exist_ok=True)
    report_path=report_dir/(datetime.now(REPORT_TZ).strftime("%Y%m%dT%H%M%S")+".txt")
    report_path.write_text(report+"\n",encoding="utf-8")
    LOG.info("Manual recommendation history report saved: %s (%s rows)",report_path,len(records))
    return report


def run_live_status_report():
    """Send an ungated, read-only live status snapshot for both engines plus BTC/XAUT charts."""
    state=load_state()
    try:
        tickers=get_tickers()
    except Exception as exc:
        LOG.warning("Live status ticker snapshot unavailable: %s",exc)
        tickers={}
    engines=state.get("engines",{}) if isinstance(state,dict) else {}
    if not isinstance(engines,dict):
        engines={}
    try:
        from scanner5_display import send_signal_charts
        send_signal_charts(["PF_XBTUSD","PF_XAUTUSD"],[],archive_dir=None)
    except Exception as exc:
        LOG.warning("Live status charts unavailable: %s",exc)
    delivered=True
    for engine_id in (1,2):
        engine_state=engines.get(str(engine_id),{})
        if not isinstance(engine_state,dict):
            engine_state={}
        report_state=dict(engine_state)
        for shared_key in ("last_baskets","last_basket","last_basket_direction",
                           "last_basket_cross_time_ms","basket_entries","no_window_scan",
                           "directional_baskets","directional_baskets_snapshot_at_ms"):
            if shared_key in state:
                report_state[shared_key]=state[shared_key]
        report=build_message([],report_state,tickers,False,engine_id=engine_id)
        heading=(f"📊 گزارش لحظه‌ای دو موتور | موتور {engine_id}\\n"
                 f"زمان: {datetime.now(REPORT_TZ):%Y-%m-%d %H:%M:%S} تهران\\n"
                 "این گزارش مستقل از شروط صدور سیگنال و بدون تغییر وضعیت موتور است.\\n")
        delivered=send_text(heading+report) and delivered
    return 0 if delivered else 1


def run(manual_report=False,status_report=False,manual_engine=1,daily_report=False,recommended_report=False,live_status_report=False):
    if live_status_report:
        return run_live_status_report()
    state=load_state()
    try:tickers=get_tickers()
    except Exception as exc:
        LOG.warning("Ticker snapshot unavailable; scanning/report continues with N/A live prices: %s",exc)
        tickers={}
    if recommended_report:
        report=build_recommendation_history_report(tickers)
        if not send_text(report):
            LOG.error("Manual recommendation history report delivery failed")
            return -1
        return 0
    # Recommendation archive is written after the shared candidate baskets are ready.
    # Engine runtime state is isolated. Only the six-hour basket snapshot,
    # exclusions and Telegram control state remain shared at the root.
    engines = state.get("engines", {})
    if not isinstance(engines, dict):
        engines = {}
    legacy_history = state.get("daily_signal_history", [])
    for engine_id in (1, 2):
        key = str(engine_id)
        engine_state = engines.get(key, {})
        if not isinstance(engine_state, dict):
            engine_state = {}
        if not engine_state.get("daily_signal_history") and isinstance(legacy_history, list):
            engine_state["daily_signal_history"] = [
                item for item in legacy_history
                if isinstance(item, dict) and int(item.get("engine_id", 1) or 1) == engine_id
            ]
        engine_state.setdefault("daily_signal_history", [])
        legacy_keys = state.get("emitted_cross_keys", [])
        if not engine_state.get("emitted_cross_keys") and isinstance(legacy_keys, list):
            engine_state["emitted_cross_keys"] = [
                item for item in legacy_keys if str(item).startswith(f"{engine_id}|")
            ]
        engine_state.setdefault("emitted_cross_keys", [])
        if "last_filter_report" not in engine_state:
            legacy_report = state.get("last_filter_report", {})
            if isinstance(legacy_report, dict) and (
                f"engine-{engine_id}" in str(legacy_report.get("report_version", ""))
                or (engine_id == 1 and not str(legacy_report.get("report_version", "")).endswith("engine-2"))
            ):
                engine_state["last_filter_report"] = legacy_report
        if "last_gate_report" not in engine_state and engine_id == 1:
            engine_state["last_gate_report"] = state.get("last_gate_report", {})
        engine_state.setdefault("excluded_symbols", state.get("excluded_symbols", []))
        engines[key] = engine_state
    state["engines"] = engines

    if manual_report or daily_report:
        selected_engines = (1, 2) if daily_report else (int(manual_engine),)
        all_delivered = True
        for selected_engine in selected_engines:
            engine_state = engines[str(selected_engine)]
            # Shared basket display fields are read-only context for manual reports.
            report_state = dict(engine_state)
            for shared_key in ("last_baskets", "last_basket", "last_basket_direction",
                               "last_basket_cross_time_ms", "basket_entries", "no_window_scan"):
                if shared_key in state:
                    report_state[shared_key] = state[shared_key]
            cycle_id=datetime.now(REPORT_TZ).strftime("%Y%m%dT%H%M%S_%f")+f"-{os.getpid()}-engine-{selected_engine}"
            archive_dir=Path(__file__).resolve().parent/"reports"/f"engine-{selected_engine}"/datetime.now(REPORT_TZ).strftime("%Y/%m/%d")/cycle_id
            archive_dir.mkdir(parents=True,exist_ok=True)
            report_text=build_message([],report_state,tickers,True,engine_id=selected_engine)
            report_type="daily_aggregate" if daily_report else "manual"
            report_number=next_auto_report_number() if daily_report else None
            report_text=report_heading(report_type,selected_engine,report_number)+"\n"+report_text
            report_file="daily-aggregate.txt" if daily_report else "manual-report.txt"
            (archive_dir/report_file).write_text(report_text+"\n",encoding="utf-8")
            today=datetime.now(REPORT_TZ).date()
            todays_signals=[]
            for item in engine_state.get("daily_signal_history",[]):
                try:
                    if datetime.fromtimestamp(int(item["signal_time_ms"])/1000,tz=timezone.utc).astimezone(REPORT_TZ).date()==today:
                        todays_signals.append(item)
                except Exception:
                    continue
            metadata={"cycle_id":cycle_id,"report_type":report_type,"engine_id":selected_engine,
                      "report_number":report_number,"created_at_tehran":datetime.now(REPORT_TZ).isoformat(),
                      "symbols":["PF_XBTUSD","PF_XAUTUSD"],"signal_count":len(todays_signals),
                      "signals":todays_signals}
            (archive_dir/"metadata.json").write_text(json.dumps(metadata,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
            update_daily_package(archive_dir,cycle_id,report_type,metadata,engine_state)
            delivered=send_text(report_text)
            all_delivered=all_delivered and delivered
            if not delivered:
                LOG.error("%s report delivery failed for engine %s",report_type,selected_engine)
        state["engines"] = engines
        save_state(state)
        return 0 if all_delivered else 1

    # Retry each engine's own pending Telegram report without mixing identities.
    for engine_id in (1, 2):
        engine_state = engines[str(engine_id)]
        pending = engine_state.get("pending_signal_report", [])
        if isinstance(pending, list) and pending:
            retry_text = build_message(pending, engine_state, tickers, engine_id=engine_id)
            if not send_text(report_heading("pending",engine_id)+"\n"+retry_text):
                LOG.error("Pending signal report delivery still failing for engine %s", engine_id)
                return -1
            engine_state.pop("pending_signal_report", None)

    import scanner5_engine_1 as engine_module_1
    import scanner5_engine_2 as engine_module_2
    from scanner5_engine_1 import run_engine_cycle as run_engine_cycle_1, ENGINE_VERSION as ENGINE_VERSION_1
    from scanner5_engine_2 import run_engine_cycle as run_engine_cycle_2, ENGINE_VERSION as ENGINE_VERSION_2

    # Basket lifecycle is the first market-processing stage. Both directions
    # must be ready before either signal engine is allowed to scan.
    try:
        shared_cache, directional_baskets = ensure_shared_directional_baskets(
            engine_module_1, state, tickers
        )
    except Exception as exc:
        LOG.exception("Shared directional basket is not ready; withholding market scan")
        state["basket_readiness_error"] = str(exc)
        _write_scan_diagnostics({
            "schema_version": 1, "cycle_status": "basket_build_error",
            "tickers_available": bool(tickers),
            "basket": {"cache_complete": False, "error": str(exc),
                       "incomplete_sources": list(state.get("directional_baskets_incomplete", []) or [])},
            "engines": {
                "1": {"status": "not_started", "reason": "shared basket build failed"},
                "2": {"status": "not_started", "reason": "shared basket build failed"},
            },
        })
        save_state(state)
        return 1
    state.pop("basket_readiness_error", None)
    # Independent hourly archive: only recommended symbols, timestamp, last price
    # and compact entry setup. Motor state/filter data is deliberately excluded.
    try:
        from scanner5_archive import archive_recommendations_hourly
        archive_result = archive_recommendations_hourly(directional_baskets, tickers)
        if archive_result and archive_result.get("status") == "saved":
            LOG.info("Hourly recommendation archive saved: %s (%s recommendations)",
                     archive_result["path"], archive_result["recommendation_count"])
        elif archive_result and archive_result.get("status") == "deferred":
            LOG.warning("Hourly recommendation archive deferred: %s",
                        archive_result.get("reason", "recommendation data incomplete"))
    except Exception:
        LOG.exception("Hourly recommendation archive failed; scanner cycle continues")
    # A no-window session is exclusive with both normal BTC windows.
    no_window_scan = state.get("no_window_scan", {})
    if isinstance(no_window_scan, dict) and no_window_scan.get("status") == "active":
        now_ms = int(time.time() * 1000)
        active_windows = []
        for engine_id, lifecycle_key in ((1, "btc_scan_lifecycle"), (2, "btc_scan_lifecycle_30m")):
            engine_state = engines.get(str(engine_id), {})
            lifecycle = engine_state.get(lifecycle_key, {}) if isinstance(engine_state, dict) else {}
            if not isinstance(lifecycle, dict):
                lifecycle = {}
            lifecycle_status = lifecycle.get("status")
            end_ms = int(lifecycle.get("end_ms", 0) or 0)
            if lifecycle_status in ("active", "start_pending", "end_pending") and (
                lifecycle_status != "active" or end_ms > now_ms
            ):
                active_windows.append(f"موتور {engine_id}:{lifecycle_status}")
        if active_windows:
            no_window_scan = dict(no_window_scan)
            no_window_scan.update({"status": "cancelled", "active": False,
                                   "cancelled_at_ms": now_ms,
                                   "cancel_reason": "normal BTC window became active"})
            state["no_window_scan"] = no_window_scan
            send_text("⛔ اسکن بی‌پنجره متوقف شد؛ پنجره عادی باز/در حال شروع است: " + "، ".join(active_windows))
        elif now_ms >= int(no_window_scan.get("end_ms", 0) or 0):
            no_window_scan = dict(no_window_scan)
            no_window_scan.update({"status": "expired", "active": False, "expired_at_ms": now_ms})
            state["no_window_scan"] = no_window_scan
            send_text("⌛ مهلت ۶۰ دقیقه‌ای اسکن بی‌پنجره پایان یافت.")
    shared_basket = {
        "six_hour_universe_cache": shared_cache,
        "directional_baskets": directional_baskets,
        "no_window_scan": dict(no_window_scan) if isinstance(no_window_scan, dict) else {},
        "basket_snapshot_at_ms": int(
            state.get("directional_baskets_snapshot_at_ms")
            or state.get("directional_baskets_bucket_start_ms")
            or time.time() * 1000
        ),
        "basket_refresh_done": True,
    }

    engine_runners = {1: run_engine_cycle_1, 2: run_engine_cycle_2}
    engine_states = {}
    for engine_id in (1, 2):
        engine_state = copy.deepcopy(engines[str(engine_id)])
        engine_state["excluded_symbols"] = list(state.get("excluded_symbols", []))
        engine_state["basket_exclusions"] = copy.deepcopy(state.get("basket_exclusions", {}))
        engine_states[str(engine_id)] = engine_state

    cycle_outputs = run_engine_cycles_concurrently(
        engine_runners, engine_states, tickers, shared_basket
    )
    per_engine = {}
    for engine_id in (1, 2):
        key = str(engine_id)
        output = cycle_outputs.get(key, {})
        if "result" not in output:
            error_value = output.get("error")
            per_engine[key] = {
                "error": str(error_value) if error_value is not None else "cycle_failed",
                "signals": [], "basket": [],
            }
            continue
        result_state, raw_signals, engine_basket, filter_report, gate_report = output["result"]
        result_state["engine_id"] = engine_id
        for signal in raw_signals:
            signal["engine_id"] = engine_id
        per_engine[key] = {
            "state": result_state, "signals": raw_signals, "basket": engine_basket,
            "filter_report": filter_report, "gate_report": gate_report,
        }
        engines[key] = result_state

    state["six_hour_universe_cache"] = shared_cache
    for mirror_key in ("1", "2"):
        mirror_state = engines.get(mirror_key, {})
        if isinstance(mirror_state, dict) and isinstance(mirror_state.get("basket_entries"), dict):
            state["basket_entries"] = copy.deepcopy(mirror_state["basket_entries"])
            break
    # Keep one shared basket snapshot for Telegram basket controls; engines retain
    # their own lifecycle, funnel, dedupe and signal history.
    available_baskets = [v.get("basket", []) for v in per_engine.values() if v.get("basket")]
    if available_baskets:
        state["last_basket"] = available_baskets[0]
    # Keep the shared two-direction basket snapshot; motor-local last_baskets
    # remain isolated inside each engine state for its own signal history.
    state["engines"] = engines
    latest_state=load_state()
    excluded=set(state.get("excluded_symbols",[])) | set(latest_state.get("excluded_symbols",[]))
    state["excluded_symbols"]=sorted(excluded)

    total_new_signals = 0
    for engine_id in (1, 2):
        key = str(engine_id)
        result = per_engine.get(key, {})
        if "state" not in result:
            continue
        engine_state = result["state"]
        raw_signals = [item for item in result["signals"] if item.get("symbol") not in excluded]
        history = engine_state.get("daily_signal_history", [])
        history = history if isinstance(history, list) else []
        emitted = set(engine_state.get("emitted_cross_keys", []))
        signals = []
        gate_report=result.get("gate_report",{}) if isinstance(result.get("gate_report"),dict) else {}
        scan_ends_ms=int(gate_report.get("scan_ends_ms") or 0)
        for raw in raw_signals:
            engine_version=raw.get("engine_version") or (ENGINE_VERSION_1 if engine_id==1 else ENGINE_VERSION_2)
            identity=f"{engine_id}|{raw['symbol']}|{raw['direction']}|{raw.get('basket_entered_at_ms')}|{raw.get('cross_time_ms')}|{engine_version}"
            if identity in emitted:
                continue
            signal_time_ms=int(raw.get("signal_time_ms") or time.time()*1000)
            item={
                "symbol":raw["symbol"],"direction":raw["direction"],
                "signal_time_ms":signal_time_ms,
                "window_remaining_ms":max(0,scan_ends_ms-signal_time_ms) if scan_ends_ms else None,
                "window_active_ms":raw.get("window_active_ms"),
                "signal_price":raw.get("signal_price"),"signal_price_last_time":raw.get("signal_price_last_time"),
                "cross_time_ms":raw.get("cross_time_ms"),"basket_entered_at_ms":raw.get("basket_entered_at_ms"),
                "btc_cross_confirmed_ms":raw.get("btc_cross_confirmed_ms"),
                "filter_trace":raw.get("filter_trace",{}),
                "technical_rating_4h_at_signal":signal_timeframe_rating(raw["symbol"],raw.get("signal_time_ms")),
                "engine_id":engine_id,"engine_version":engine_version,
                "six_hour_change":raw.get("six_hour_change"),"adx":raw.get("adx"),
                "er":raw.get("er"),"adx_er_score":raw.get("adx_er_score"),
                "basket_sources":raw.get("basket_sources",[]),
            }
            signals.append(item)
            history.append(item)
            emitted.add(identity)
        engine_state.update({
            "daily_signal_history":history,
            "daily_signal_history_date_tehran":datetime.now(REPORT_TZ).date().isoformat(),
            "emitted_cross_keys":list(emitted)[-5000:],
            "last_signals_count":len(signals),
            "last_cycle_at_ms":int(time.time()*1000),
            "last_filter_report":result.get("filter_report",{}),
            "last_gate_report":result.get("gate_report",{}),
        })
        engines[key] = engine_state
        total_new_signals += len(signals)

        if signals or status_report:
            cycle_id=datetime.now(REPORT_TZ).strftime("%Y%m%dT%H%M%S_%f")+f"-{os.getpid()}-engine-{engine_id}"
            archive_dir=Path(__file__).resolve().parent/"reports"/f"engine-{engine_id}"/datetime.now(REPORT_TZ).strftime("%Y/%m/%d")/cycle_id
            archive_dir.mkdir(parents=True,exist_ok=True)
            report_symbols=["PF_XBTUSD","PF_XAUTUSD"]+[x["symbol"] for x in signals]
            try:
                from scanner5_display import send_signal_charts
                send_signal_charts(report_symbols,signals,archive_dir=str(archive_dir))
            except Exception as exc:
                LOG.warning("Charts unavailable for engine %s; text report continues: %s",engine_id,exc)
            report_number=next_auto_report_number()
            report_text=build_message(signals,engine_state,tickers,False,result.get("basket",[]),engine_id=engine_id)
            report_text=report_heading("automatic",engine_id,report_number)+"\n"+report_text
            (archive_dir/"automatic-report.txt").write_text(report_text+"\n",encoding="utf-8")
            metadata={"cycle_id":cycle_id,"report_type":"automatic","engine_id":engine_id,
                      "engine_version":ENGINE_VERSION_1 if engine_id==1 else ENGINE_VERSION_2,
                      "report_number":report_number,"created_at_tehran":datetime.now(REPORT_TZ).isoformat(),
                      "symbols":report_symbols,"signal_count":len(signals),"signals":signals,
                      "basket":result.get("basket",[]),"filter_report":result.get("filter_report",{}),
                      "gate_report":result.get("gate_report",{})}
            (archive_dir/"metadata.json").write_text(json.dumps(metadata,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
            update_daily_package(archive_dir,cycle_id,"automatic",metadata,engine_state)
            if not send_text(report_text):
                if signals:
                    engine_state["pending_signal_report"]=signals
                LOG.error("Telegram automatic report delivery failed for engine %s",engine_id)

    state["engines"] = engines
    # Legacy top-level mirrors are intentionally omitted: all future signal
    # reads and writes are engine-scoped. Shared basket data remains at root.
    state["last_engine_cycle_status"] = {
        key: ("ok" if "state" in value else "error") for key,value in per_engine.items()
    }
    diagnostics = _build_scan_diagnostics(
        state, shared_cache, directional_baskets, per_engine,
        tickers_available=bool(tickers),
        target_size=getattr(engine_module_1, "BASKET_SIZE", 10),
    )
    _write_scan_diagnostics(diagnostics)
    state=save_state(state)
    return total_new_signals

if __name__=="__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL","INFO"),format="%(asctime)s %(levelname)s %(message)s")
    p=argparse.ArgumentParser();p.add_argument("--manual-report",action="store_true");p.add_argument("--manual-engine",type=int,choices=(1,2),default=1);p.add_argument("--daily-report",action="store_true");p.add_argument("--status-report",action="store_true");p.add_argument("--recommended-report",action="store_true");p.add_argument("--live-status-report",action="store_true");a=p.parse_args()
    try:raise SystemExit(0 if run(a.manual_report,a.status_report,a.manual_engine,a.daily_report,a.recommended_report,a.live_status_report)>=0 else 1)
    except Exception:LOG.exception("Scanner 5 cycle failed");raise SystemExit(1)
