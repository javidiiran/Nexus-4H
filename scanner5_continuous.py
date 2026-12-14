#!/usr/bin/env python3
"""Scanner 5 Telegram controls and independent scan/report scheduler."""
from __future__ import annotations
import json, logging, os, queue, signal, subprocess, sys, threading, time, tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import requests

ROOT=Path(__file__).resolve().parent
CONTROL=ROOT/"scan_control.json"
STATE=ROOT/"state.json"
DAILY_STATE=ROOT/"daily_report_state.json"
KEY="scanner5_v1"
SCANNER=ROOT/"scanner.py"
LOG=logging.getLogger("scanner5-continuous")
SESSION_MINUTES=340
SCAN_INTERVAL_SECONDS=15
STATE_PERSIST_INTERVAL_SECONDS=300
_LAST_STATE_PUSH_AT=0.0
_LAST_BASKET_SIGNATURE=None
TEHRAN=ZoneInfo("Asia/Tehran")
HEARTBEAT_INTERVAL_SECONDS=60


class RuntimeHeartbeat:
    """Publish runner liveness to a dedicated GitHub issue without touching scanner state."""
    def __init__(self):
        self.token=os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN","")
        self.repo=os.getenv("GITHUB_REPOSITORY","")
        self.issue=os.getenv("GITHUB_ISSUE_NUMBER","")
        self.run_id=os.getenv("GITHUB_RUN_ID","")
        self.run_attempt=os.getenv("GITHUB_RUN_ATTEMPT","")
        self.lock=threading.Lock()
        self.stop_event=threading.Event()
        self.fields={"status":"starting","scan_process":"not_started","scan_pid":None,
                     "scan_started_epoch":None,"session_started_epoch":int(time.time()),"last_cycle_exit":None}
        self.thread=None
        self.last_success_epoch=None

    def update(self, **fields):
        with self.lock:
            self.fields.update(fields)

    def publish(self):
        if not (self.token and self.repo and self.issue and self.run_id):
            LOG.error("Runtime heartbeat disabled: GitHub token/repository/issue/run metadata missing")
            return False
        with self.lock:
            payload=dict(self.fields)
        now=time.time()
        payload.update({
            "service":"scanner5",
            "run_id":self.run_id,
            "run_attempt":self.run_attempt,
            "heartbeat_epoch":int(now),
            "heartbeat_at":datetime.now(timezone.utc).isoformat(),
        })
        try:
            response=requests.patch(
                f"https://api.github.com/repos/{self.repo}/issues/{self.issue}",
                headers={"Authorization":f"Bearer {self.token}",
                         "Accept":"application/vnd.github+json",
                         "X-GitHub-Api-Version":"2022-11-28"},
                json={"body":json.dumps(payload,ensure_ascii=False,indent=2)},
                timeout=20,
            )
            response.raise_for_status()
            self.last_success_epoch=int(now)
            return True
        except Exception:
            LOG.exception("Runtime heartbeat publish failed")
            return False

    def loop(self):
        while not self.stop_event.is_set():
            self.publish()
            self.stop_event.wait(HEARTBEAT_INTERVAL_SECONDS)

    def start(self):
        self.publish()
        self.thread=threading.Thread(target=self.loop,name="scanner5-heartbeat",daemon=True)
        self.thread.start()

    def close(self):
        self.update(status="stopping")
        self.publish()
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)




def read_control():
    try:
        data=json.loads(CONTROL.read_text())
        return data if isinstance(data,dict) else {"scan_enabled":True}
    except Exception:
        return {"scan_enabled":True}


def write_control(data):
    tmp=CONTROL.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n")
    tmp.replace(CONTROL)


def _basket_detail_lines(symbol, cache):
    """Return one-line multi-period price changes and six independent TR dots."""
    if symbol in cache:
        return cache[symbol]
    from scanner import fetch_candles, calculate_technical_rating

    def pct(closes, bars):
        if len(closes) <= bars or not closes[-1-bars]:
            return "N/A"
        value = (closes[-1] / closes[-1-bars] - 1.0) * 100.0
        return f"{value:+.2f}%"

    try:
        hourly = fetch_candles(symbol, "1h")
        closes = [float(c.close) for c in hourly]
        changes = (
            f"هفتگی {pct(closes,168)} | روزانه {pct(closes,24)} | "
            f"۶ساعته {pct(closes,6)} | ساعتی {pct(closes,1)}"
        )
    except Exception as exc:
        LOG.warning("Basket price changes unavailable for %s: %s", symbol, exc)
        changes = "هفتگی N/A | روزانه N/A | ۶ساعته N/A | ساعتی N/A"

    timeframes = ("5m", "15m", "30m", "1h", "4h", "1d")
    icons = {"BUY": "🟢", "SELL": "🔴", "NEUTRAL": "⚪", "N/A": "⚪"}
    ratings = []
    for timeframe in timeframes:
        try:
            candles = fetch_candles(symbol, timeframe)
            rating = calculate_technical_rating(candles) if len(candles) >= 260 else "N/A"
        except Exception as exc:
            LOG.warning("Basket Technical Rating unavailable for %s %s: %s", symbol, timeframe, exc)
            rating = "N/A"
        ratings.append(f"{timeframe} {icons.get(rating, '⚪')}")
    result = (changes, "Technical Rating: " + " | ".join(ratings))
    cache[symbol] = result
    return result


class TelegramControl:
    def __init__(self):
        self.token=os.getenv("TELEGRAM_BOT_TOKEN","").strip()
        self.chat=str(os.getenv("TELEGRAM_CHAT_ID","")).strip()
        self.base=f"https://api.telegram.org/bot{self.token}"
        self.enabled=bool(read_control().get("scan_enabled",True))
        self.offset=0
        self.stop=threading.Event()
        self.manual=threading.Event()
        self.manual_requests=queue.Queue()
        self.recommendations=threading.Event()
        self.live_status=threading.Event()
        self.status=threading.Event()
        self.status.set()
        self.state_dirty=threading.Event()
        self.thread=None
        self.callback_pool=ThreadPoolExecutor(max_workers=4,thread_name_prefix="scanner5-telegram-callback")

    def api(self,method,params=None,files=None):
        response=requests.post(f"{self.base}/{method}",data=params or {},files=files,timeout=90 if files else 35)
        response.raise_for_status()
        payload=response.json()
        if not payload.get("ok"):
            raise RuntimeError(f"Telegram {method} returned ok=false")
        return payload

    def panel(self):
        keyboard={"inline_keyboard":[
            [{"text":"▶ START BOTH MOTORS","callback_data":"s5_start"},
             {"text":"■ STOP BOTH MOTORS","callback_data":"s5_stop"}],
            [{"text":"📋 MANUAL REPORT — MOTOR 1","callback_data":"s5_manual:1"},
             {"text":"📋 MANUAL REPORT — MOTOR 2","callback_data":"s5_manual:2"}],
            [{"text":"📚 SHOW BOTH DIRECTIONAL BASKETS","callback_data":"s5_baskets"}],
            [{"text":"🔎 اسکن بی‌پنجره — ۶۰ دقیقه (فقط با بسته بودن پنجره‌ها)","callback_data":"s5_no_window"}],
            [{"text":"🪟 گزارش پنجره‌ها + نمودار BTC و آخرین باکس SMC","callback_data":"s5_windows"}],
            [{"text":"📈 SHOW 6H MOVERS — BUY + SELL","callback_data":"s5_movers"}],
            [{"text":"📅 SHOW 24H MOVERS — BUY + SELL","callback_data":"s5_daily_movers"}],
            [{"text":"📊 SHOW 6H ADX+ER — BUY + SELL","callback_data":"s5_adxer"}],
            [{"text":"📚 گزارش دستی همه ارزهای پیشنهادی گذشته","callback_data":"s5_recs"}],
            [{"text":"📊 گزارش لحظه‌ای دو موتور","callback_data":"s5_live_status"}]
        ]}
        self.api("sendMessage",{"chat_id":self.chat,
            "text":f"Scanner 5 control panel — scan status: {'ENABLED' if self.enabled else 'DISABLED'}",
            "reply_markup":json.dumps(keyboard,ensure_ascii=False)})


    def send_window_report(self):
        from scanner import read_state_document, fetch_candles
        from scanner5_display import make_btc_window_chart
        document = read_state_document()
        state = document.get(KEY, {}) if isinstance(document, dict) else {}
        engines = state.get("engines", {}) if isinstance(state, dict) else {}
        now_ms = int(time.time() * 1000)
        lines = [
            "🪟 گزارش وضعیت پنجره‌های Scanner 5",
            f"زمان گزارش: {datetime.now(TEHRAN):%Y-%m-%d %H:%M:%S} تهران",
            f"وضعیت فرمان اسکن: {'فعال' if self.enabled else 'متوقف'}",
            ""
        ]
        no_window = state.get("no_window_scan", {}) if isinstance(state, dict) else {}
        if isinstance(no_window, dict) and no_window.get("status") == "active":
            no_start = int(no_window.get("start_ms", 0) or 0)
            no_end = int(no_window.get("end_ms", 0) or 0)
            no_remaining = max(0, no_end-now_ms)
            no_start_text = (datetime.fromtimestamp(no_start/1000, tz=timezone.utc)
                             .astimezone(TEHRAN).strftime("%Y-%m-%d %H:%M:%S")
                             if no_start else "نامشخص")
            lines.extend([
                "━━ اسکن بی‌پنجره ━━",
                f"وضعیت: فعال | شروع: {no_start_text} تهران",
                f"زمان باقی‌مانده: {no_remaining//60000} دقیقه و {(no_remaining%60000)//1000} ثانیه",
                ""
            ])
        for engine_id, tf, life_key in (
            ("1", "1h", "btc_scan_lifecycle"),
            ("2", "30m", "btc_scan_lifecycle_30m"),
        ):
            engine = engines.get(engine_id, {}) if isinstance(engines, dict) else {}
            if not isinstance(engine, dict):
                engine = {}
            life = engine.get(life_key, {}) or state.get(life_key, {}) or {}
            report = engine.get("last_filter_report", {}) or {}
            gate = report.get("gate", {}) if isinstance(report, dict) else {}
            cross_ms = int(life.get("cross_time_ms", 0) or 0)
            direction = str(life.get("direction", "نامشخص"))
            status = str(life.get("status", "نامشخص"))
            reason = str(gate.get("reason", "اطلاعات دروازه در state موجود نیست"))
            try:
                candles = fetch_candles("PF_XBTUSD", tf)
                count = sum(1 for c in candles if cross_ms and c.time > cross_ms)
            except Exception as exc:
                count = None
                LOG.warning("Window candle count unavailable for motor %s: %s", engine_id, exc)
            if cross_ms:
                cross_text = datetime.fromtimestamp(cross_ms/1000, tz=timezone.utc).astimezone(TEHRAN).strftime("%Y-%m-%d %H:%M:%S")
            else:
                cross_text = "ثبت نشده"
            confirmed_ms = int(life.get("cross_confirmed_ms", 0) or 0)
            confirmed_text = (datetime.fromtimestamp(confirmed_ms/1000, tz=timezone.utc)
                              .astimezone(TEHRAN).strftime("%Y-%m-%d %H:%M:%S")
                              if confirmed_ms else "هنوز تأیید نشده")
            deadline_ms = int(life.get("confirmation_deadline_ms", 0) or 0)
            confirmation_remaining = max(0, deadline_ms-now_ms) if deadline_ms else None
            confirmation_remaining_text = (f"{confirmation_remaining//60000} دقیقه"
                                           if confirmation_remaining is not None else "نامشخص")
            window_start_ms = int(life.get("start_ms", 0) or 0)
            window_end_ms = int(life.get("end_ms", 0) or 0)
            window_start_text = (datetime.fromtimestamp(window_start_ms/1000, tz=timezone.utc)
                                 .astimezone(TEHRAN).strftime("%Y-%m-%d %H:%M:%S")
                                 if window_start_ms else "ثبت نشده")
            window_remaining = max(0, window_end_ms-now_ms) if window_end_ms else 0
            window_remaining_text = (f"{window_remaining//60000} دقیقه و {(window_remaining%60000)//1000} ثانیه"
                                     if status == "active" and window_end_ms > now_ms else "۰؛ پنجره فعال نیست")
            active = bool(gate.get("active", False))
            lines.extend([
                f"━━ موتور {engine_id} | پنجره BTC {tf} ━━",
                f"وضعیت پنجره: {status} | دروازه اسکن: {'فعال' if active else 'غیرفعال'}",
                f"زمان شروع پنجره: {window_start_text} تهران",
                f"زمان باقی‌مانده پنجره: {window_remaining_text}",
                f"جهت آخرین تقاطع: {direction}",
                f"زمان آخرین تقاطع: {cross_text} تهران",
                f"تعداد کندل‌های بسته‌شده بعد از تقاطع ({tf}): {count if count is not None else 'N/A'}",
                f"زمان تأیید تقاطع: {confirmed_text} تهران",
                f"مهلت تأیید اولیه تقاطع: {confirmation_remaining_text}",
                f"وضعیت/علت فعلی: {reason}",
                f"ارزهای بررسی‌شده در آخرین چرخه: {int(engine.get('last_symbols_scanned', 0) or 0)}",
                f"سیگنال آخرین چرخه: {int(engine.get('last_signals_count', 0) or 0)}",
                ""
            ])
        try:
            with tempfile.TemporaryDirectory() as tmp:
                chart_path = str(Path(tmp) / "scanner5_btc_windows.png")
                box = make_btc_window_chart(chart_path)
                if box:
                    bias = "صعودی" if box["bias"] == 1 else "نزولی"
                    created = datetime.fromtimestamp(box["created_time"]/1000, tz=timezone.utc).astimezone(TEHRAN).strftime("%Y-%m-%d %H:%M:%S")
                    lines.extend([
                        "━━ آخرین باکس فعال و تأییدشده SMC در BTC 15m ━━",
                        f"نوع: {box['kind']} | جهت: {bias}",
                        f"محدوده قیمت: {box['low']:.10g} تا {box['high']:.10g}",
                        f"زمان تشکیل: {created} تهران",
                    ])
                else:
                    lines.extend(["━━ آخرین باکس فعال و تأییدشده SMC در BTC 15m ━━",
                                  "در داده‌های بسته‌شده، باکس فعال تأییدشده‌ای پیدا نشد."])
                caption = "\n".join(lines)
                if len(caption) > 1000:
                    caption = caption[:990] + "…"
                with open(chart_path, "rb") as photo:
                    self.api("sendPhoto", {"chat_id":self.chat, "caption":caption}, files={"photo":photo})
        except Exception as exc:
            LOG.exception("Window report/chart failed")
            self.api("sendMessage", {"chat_id":self.chat,
                "text":"گزارش پنجره‌ها ساخته شد، اما دریافت/ارسال نمودار BTC یا محاسبه SMC ناموفق بود: " + str(exc)[:700]})
    # Signal history is permanent; no Telegram action can delete it.

    def handle(self,update,acknowledged=False):
        callback=update.get("callback_query") or {}
        message=callback.get("message") or {}
        if str((message.get("chat") or {}).get("id"))!=self.chat:
            return
        action=callback.get("data","")
        # Direct callers are acknowledged here. The poller acknowledges before
        # dispatching callbacks to workers so slow reports never block updates.
        if callback.get("id") and not acknowledged:
            try:
                self.api("answerCallbackQuery",{"callback_query_id":callback["id"]})
            except Exception as exc:
                LOG.warning("Telegram callback acknowledgement failed: %s",exc)
        if action.startswith("s5_remove:"):
            # Callback identity is scoped to one basket and one direction:
            # s5_remove:<source>:<direction>:<symbol>
            parts=action.split(":",3)
            if len(parts)==4:
                _,basket_source,direction,symbol=parts
                basket_source=basket_source.strip().upper()
                direction=direction.strip().upper()
                symbol=symbol.strip().upper()
                if (basket_source in ("6H_MOVERS","6H_ADX_ER","24H_MOVERS")
                        and direction in ("BUY","SELL") and symbol):
                    from scanner import update_state_document
                    from scanner5_engine import remove_from_basket
                    update_state_document(
                        lambda state: remove_from_basket(
                            state,symbol,basket_source,direction
                        )
                    )
                    self.state_dirty.set()
                    self.api("sendMessage",{"chat_id":self.chat,
                        "text":f"{symbol} از سبد مشترک هر دو موتور در جهت {direction} حذف شد؛ رتبه بعدی همان سبد و همان جهت جایگزین می‌شود. سبد دیگر و جهت مخالف تغییر نمی‌کنند."})
        elif action=="s5_start":
            was_enabled=self.enabled
            self.enabled=True
            write_control({"scan_enabled":True})
            self.state_dirty.set()
            if not was_enabled:
                self.status.set()
                response="هر دو موتور ۱ و ۲ فعال شدند؛ گزارش وضعیت آغاز کار هر دو موتور در چرخه بعدی ارسال می‌شود."
            else:
                response="هر دو موتور ۱ و ۲ از قبل فعال هستند؛ گزارش شروع تکراری ارسال نمی‌شود."
            self.api("sendMessage",{"chat_id":self.chat,"text":response})
        elif action=="s5_stop":
            self.enabled=False
            write_control({"scan_enabled":False})
            self.state_dirty.set()
            self.api("sendMessage",{"chat_id":self.chat,"text":"دستور توقف برای هر دو موتور ۱ و ۲ اعمال شد؛ چرخه اسکن متوقف می‌شود."})
        elif action=="s5_no_window":
            from scanner import update_state_document
            now_ms=int(time.time()*1000)
            outcome={"started":False,"reason":""}
            def activate_no_window(state):
                engines=state.get("engines",{})
                if not isinstance(engines,dict): engines={}
                active_windows=[]
                for engine_id,lifecycle_key in (("1","btc_scan_lifecycle"),("2","btc_scan_lifecycle_30m")):
                    engine=engines.get(engine_id,{})
                    if not isinstance(engine,dict): engine={}
                    lifecycle=engine.get(lifecycle_key,{}) or {}
                    if not lifecycle and isinstance(state.get(lifecycle_key),dict):
                        lifecycle=state.get(lifecycle_key,{})
                    if not isinstance(lifecycle,dict): lifecycle={}
                    lifecycle_status=str(lifecycle.get("status",""))
                    end_ms=int(lifecycle.get("end_ms",0) or 0)
                    if lifecycle_status in ("active","start_pending","end_pending") and (
                        lifecycle_status!="active" or end_ms>now_ms
                    ):
                        active_windows.append(f"موتور {engine_id}:{lifecycle_status}")
                current=state.get("no_window_scan",{})
                if active_windows:
                    outcome["reason"]="پنجره عادی باز یا در حال شروع است: "+", ".join(active_windows)
                elif isinstance(current,dict) and current.get("status")=="active" and int(current.get("end_ms",0) or 0)>now_ms:
                    outcome["reason"]="اسکن بی‌پنجره از قبل فعال است و زمان آن از نو تنظیم نشد."
                else:
                    state["no_window_scan"]={
                        "status":"active","active":True,
                        "start_ms":now_ms,"end_ms":now_ms+60*60*1000,
                        "started_at_utc":datetime.fromtimestamp(now_ms/1000,tz=timezone.utc).isoformat(),
                        "duration_ms":60*60*1000,
                    }
                    outcome["started"]=True
                return state
            update_state_document(activate_no_window)
            if outcome["started"]:
                self.enabled=True
                control_state=read_control()
                control_state["scan_enabled"]=True
                write_control(control_state)
                self.status.set()
                self.state_dirty.set()
                response="🔎 اسکن بی‌پنجره برای ۶۰ دقیقه فعال شد. موتور ۱ از آخرین تقاطع ۱ساعته BTC و موتور ۲ از آخرین تقاطع ۳۰دقیقه‌ای BTC جهت می‌گیرند؛ هر موتور فقط سبد هم‌جهت خود را اسکن می‌کند."
            else:
                response="⛔ اسکن بی‌پنجره شروع نشد: "+outcome["reason"]
            self.api("sendMessage",{"chat_id":self.chat,"text":response})
        elif action in ("s5_manual:1","s5_manual:2"):
            requested_engine=int(action[-1])
            self.manual_requests.put(requested_engine)
            self.manual.set()
            self.api("sendMessage",{"chat_id":self.chat,"text":f"گزارش دستی موتور {requested_engine} در صف قرار گرفت."})
        elif action=="s5_live_status":
            self.live_status.set()
            self.api("sendMessage",{"chat_id":self.chat,
                "text":"📊 گزارش لحظه‌ای مستقل موتورهای ۱ و ۲ در صف اجرا قرار گرفت؛ وضعیت تازه BTC و XAUT، اندیکاتورها و نمودارها ارسال می‌شود."})
        elif action=="s5_recs":
            self.recommendations.set()
            self.api("sendMessage",{"chat_id":self.chat,
                "text":"گزارش تاریخچه پیشنهادها در صف ساخت قرار گرفت؛ قیمت کشف، قیمت فعلی، تغییر از زمان کشف، تغییر روزانه و ساعتی محاسبه می‌شود."})
        elif action=="s5_windows":
            self.send_window_report()
        elif action in ("s5_baskets","s5_movers","s5_adxer","s5_daily_movers"):
            from scanner import read_state_document
            document=read_state_document()
            state=document.get(KEY,{}) if isinstance(document,dict) else {}
            snapshot=state.get("last_baskets",{}) if isinstance(state,dict) else {}
            directions=snapshot.get("directions",{}) if isinstance(snapshot,dict) else {}
            if not isinstance(directions,dict) or not directions:
                self.api("sendMessage",{"chat_id":self.chat,
                    "text":"هنوز snapshot دوطرفه معتبر ثبت نشده است؛ چرخه اول باید هر دو سبد BUY و SELL را کامل آماده کند."})
            else:
                refresh_ms=int(snapshot.get("refresh_bucket_start_ms",0) or 0)
                refresh_text=(datetime.fromtimestamp(refresh_ms/1000,tz=timezone.utc)
                              .astimezone(TEHRAN).strftime("%Y-%m-%d %H:%M:%S")
                              if refresh_ms else "نامشخص")
                groups=(
                    ("movers","سبد رشد/افت شش‌ساعته","مرتب‌سازی: BUY از بیشترین رشد، SELL از بیشترین افت"),
                    ("daily_movers","سبد رشد/افت روزانه ۲۴ساعته","مرتب‌سازی: BUY از بیشترین رشد روزانه، SELL از بیشترین افت روزانه"),
                    ("adx_er","سبد ADX+ER شش‌ساعته","مرتب‌سازی: امتیاز ADX × |ER| از بیشترین به کمترین"),
                )
                selected_groups=tuple(
                    group for group in groups
                    if action=="s5_baskets"
                    or (action=="s5_movers" and group[0]=="movers")
                    or (action=="s5_daily_movers" and group[0]=="daily_movers")
                    or (action=="s5_adxer" and group[0]=="adx_er")
                )
                detail_cache={}
                for direction in ("BUY","SELL"):
                    side=directions.get(direction,{})
                    if not isinstance(side,dict): side={}
                    for key,title,sort_note in selected_groups:
                        rows=side.get(key,[])
                        rows=rows if isinstance(rows,list) else []
                        direction_icon="🟢" if direction=="BUY" else "🔴"
                        lines=[
                            f"━━ {title} | {direction_icon} {direction} ━━",
                            f"زمان آخرین نوسازی UTC: {refresh_text}",
                            "رتبه‌ها به ترتیب سبد هستند؛ هر ارز از خط جدید آغاز می‌شود.",
                            sort_note,
                            f"تعداد: {len(rows)}",
                            "تغییر قیمت: هفتگی | روزانه | ۶ساعته | ساعتی",
                            "TR مستقل: 5m | 15m | 30m | 1h | 4h | 1d",
                            "",
                        ]
                        keyboard=[]
                        for position,row in enumerate(rows,1):
                            if not isinstance(row,dict): continue
                            symbol=str(row.get("symbol","N/A")).upper()
                            adx=row.get("adx")
                            er=row.get("er")
                            score=row.get("adx_er_score")
                            pdi=row.get("plus_di")
                            mdi=row.get("minus_di")
                            adx_text=f"{float(adx):.1f}" if adx is not None else "N/A"
                            er_text=f"{float(er):+.3f}" if er is not None else "N/A"
                            score_text=f"{float(score):.2f}" if score is not None else "N/A"
                            di_text=f"{float(pdi):.1f}/{float(mdi):.1f}" if pdi is not None and mdi is not None else "N/A"
                            rank=int(row.get("rank",position) or position)
                            changes,rating_line=_basket_detail_lines(symbol,detail_cache)
                            lines.append(f"{rank}. {symbol} {direction_icon} {direction}")
                            lines.append(f"   {changes}")
                            lines.append(f"   {rating_line}")
                            if key=="daily_movers":
                                daily_change=row.get("daily_change")
                                daily_text=f"{float(daily_change):+.2f}%" if daily_change is not None else "N/A"
                                lines.append(f"   تغییر ۲۴ساعته: {daily_text}")
                            if key=="adx_er":
                                lines.append(f"   ADX {adx_text} | ER {er_text} | امتیاز {score_text} | +DI/-DI {di_text}")
                            lines.append("")
                            source_id={"movers":"6H_MOVERS","adx_er":"6H_ADX_ER",
                                       "daily_movers":"24H_MOVERS"}[key]
                            keyboard.append([{"text":f"✖ حذف {symbol} از سبد {direction}",
                                              "callback_data":f"s5_remove:{source_id}:{direction}:{symbol}"}])
                        if not rows:
                            lines.append("در این سبد ارزی واجد شرایط وجود ندارد.")
                        payload={"chat_id":self.chat,"text":"\n".join(lines)}
                        if keyboard:
                            payload["reply_markup"]=json.dumps({"inline_keyboard":keyboard},ensure_ascii=False)
                        self.api("sendMessage",payload)
        # Signal-history deletion callbacks are intentionally unsupported.

    def poll(self):
        if not self.token or not self.chat:
            return
        try:
            response=requests.get(f"{self.base}/getUpdates",
                params={"offset":self.offset,"timeout":20,
                        "allowed_updates":json.dumps(["callback_query"])},timeout=35)
            response.raise_for_status()
            payload=response.json()
            if not payload.get("ok"):
                raise RuntimeError("Telegram getUpdates returned ok=false")
            for update in payload.get("result",[]):
                self.offset=max(self.offset,int(update.get("update_id",0))+1)
                callback=update.get("callback_query") or {}
                message=callback.get("message") or {}
                if str((message.get("chat") or {}).get("id"))!=self.chat:
                    continue
                # Acknowledge synchronously before handing work to a worker.
                if callback.get("id"):
                    try:
                        self.api("answerCallbackQuery",{"callback_query_id":callback["id"]})
                    except Exception as exc:
                        LOG.warning("Telegram callback acknowledgement failed: %s",exc)
                self.callback_pool.submit(self._safe_handle,update)
        except Exception as exc:
            LOG.warning("Telegram polling: %s",exc)
            self.stop.wait(2)

    def _safe_handle(self,update):
        try:
            self.handle(update,acknowledged=True)
        except Exception as exc:
            # One failed report/action must not kill polling or other callbacks.
            LOG.exception("Telegram callback processing failed; polling continues")
            try:
                self.api("sendMessage",{"chat_id":self.chat,
                    "text":"❌ اجرای دکمه ناموفق بود: "+str(exc)[:700]})
            except Exception:
                LOG.exception("Could not deliver callback failure to Telegram")

    def loop(self):
        while not self.stop.is_set():
            self.poll()

    def start(self):
        if not self.token or not self.chat:
            LOG.warning("Telegram credentials are missing; control panel is disabled")
            return
        # This controller uses long polling. Telegram rejects getUpdates while a
        # webhook is configured, which makes every inline button appear dead.
        try:
            info=self.api("getWebhookInfo",{})
            webhook_url=str((info.get("result") or {}).get("url","") or "")
            if webhook_url:
                self.api("deleteWebhook",{"drop_pending_updates":"false"})
                LOG.warning("Removed conflicting Telegram webhook; callback long-polling enabled")
            me=self.api("getMe",{})
            LOG.info("Telegram control connected as @%s; chat_id=%s",
                     (me.get("result") or {}).get("username","unknown"),self.chat)
        except Exception:
            LOG.exception("Telegram control startup validation failed")
            try:
                self.api("sendMessage",{"chat_id":self.chat,
                    "text":"⚠️ اتصال کنترل تلگرام یا تنظیم webhook مشکل دارد؛ جزئیات در لاگ اجرای GitHub ثبت شد."})
            except Exception:
                LOG.exception("Telegram startup diagnostic could not be delivered")
        self.thread=threading.Thread(target=self.loop,daemon=True)
        self.thread.start()
        for attempt in range(5):
            try:
                self.panel()
                return
            except Exception as exc:
                LOG.warning("Control panel delivery attempt %d/5 failed: %s",attempt+1,exc)
                if attempt<4:time.sleep(5)
        LOG.error("Scanner 5 control panel could not be delivered after five attempts")


def daily_report_sent(day):
    try:
        data=json.loads(DAILY_STATE.read_text())
        return data.get("last_auto_daily_report")==day
    except Exception:
        return False


def due_daily(now=None):
    now=now or datetime.now(TEHRAN)
    day=now.date().isoformat()
    return now.hour==23 and now.minute>=50 and not daily_report_sent(day)


def mark_daily(day=None):
    day=day or datetime.now(TEHRAN).date().isoformat()
    try:
        data=json.loads(DAILY_STATE.read_text())
        if not isinstance(data,dict):data={}
    except Exception:
        data={}
    data["last_auto_daily_report"]=day
    tmp=DAILY_STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n")
    tmp.replace(DAILY_STATE)


def _basket_signature():
    try:
        from scanner import read_state_document
        data=read_state_document()
        state=data.get(KEY,{}) if isinstance(data,dict) else {}
        entries=state.get("basket_entries",{}) if isinstance(state,dict) else {}
        return tuple(sorted((str(symbol),int(value.get("entered_at_ms",0)),str(value.get("direction","")))
                            for symbol,value in entries.items() if isinstance(value,dict)))
    except Exception:
        return ()


def persist_runtime_state(force=False):
    """Persist runtime state and retry any previously committed but unpushed state."""
    global _LAST_STATE_PUSH_AT, _LAST_BASKET_SIGNATURE
    if os.getenv("GITHUB_ACTIONS","").lower()!="true":
        return
    try:
        basket_signature=_basket_signature()
        basket_changed=basket_signature!=_LAST_BASKET_SIGNATURE
        state_dirty=subprocess.run(["git","diff","--quiet","--","state.json"],
            cwd=ROOT,check=False).returncode!=0
        control_dirty=subprocess.run(["git","diff","--quiet","--","scan_control.json"],
            cwd=ROOT,check=False).returncode!=0
        daily_dirty=subprocess.run(["git","diff","--quiet","--","daily_report_state.json"],
            cwd=ROOT,check=False).returncode!=0
        archive_status=subprocess.run(["git","status","--porcelain","--","reports"],
            cwd=ROOT,check=True,capture_output=True,text=True)
        archive_dirty=bool(archive_status.stdout.strip())

        # A failed push/rebase leaves a local commit while the working tree is
        # clean. Detect that commit explicitly so the next cycle retries it.
        ahead_check=subprocess.run(["git","rev-list","--count","origin/main..HEAD"],
            cwd=ROOT,check=False,capture_output=True,text=True)
        if ahead_check.returncode!=0:
            subprocess.run(["git","fetch","origin","main"],cwd=ROOT,check=True,timeout=60)
            ahead_check=subprocess.run(["git","rev-list","--count","origin/main..HEAD"],
                cwd=ROOT,check=True,capture_output=True,text=True)
        has_unpushed=int(ahead_check.stdout.strip() or "0")>0

        if not force and not state_dirty and not control_dirty and not daily_dirty and not archive_dirty and not has_unpushed:
            return
        if (not force and state_dirty and not control_dirty and not daily_dirty
                and not archive_dirty and not basket_changed and not has_unpushed
                and time.monotonic()-_LAST_STATE_PUSH_AT<STATE_PERSIST_INTERVAL_SECONDS):
            return

        subprocess.run(["git","config","user.name","github-actions[bot]"],cwd=ROOT,check=True)
        subprocess.run(["git","config","user.email","41898282+github-actions[bot]@users.noreply.github.com"],cwd=ROOT,check=True)
        add_paths=["state.json","scan_control.json","daily_report_state.json"]
        if (ROOT/"reports").exists():
            add_paths.append("reports")
        subprocess.run(["git","add",*add_paths],cwd=ROOT,check=True)
        staged=subprocess.run(["git","diff","--cached","--quiet"],cwd=ROOT,check=False)
        if staged.returncode!=0:
            subprocess.run(["git","commit","-m","Persist Scanner 5 runtime state"],cwd=ROOT,check=True,timeout=60)

        subprocess.run(["git","fetch","origin","main"],cwd=ROOT,check=True,timeout=60)
        rebase=subprocess.run(["git","rebase","origin/main"],cwd=ROOT,check=False,timeout=120)
        if rebase.returncode:
            subprocess.run(["git","rebase","--abort"],cwd=ROOT,check=False)
            LOG.error("Scanner 5 state rebase failed; pending local commit retained for retry")
            return

        ahead_check=subprocess.run(["git","rev-list","--count","origin/main..HEAD"],
            cwd=ROOT,check=True,capture_output=True,text=True)
        if int(ahead_check.stdout.strip() or "0")>0:
            pushed=subprocess.run(["git","push","origin","HEAD:main"],cwd=ROOT,check=False,timeout=120)
            if pushed.returncode:
                LOG.error("Scanner 5 runtime state push failed; next cycle will retry the unpushed commit")
                return
            subprocess.run(["git","fetch","origin","main"],cwd=ROOT,check=True,timeout=60)
        _LAST_STATE_PUSH_AT=time.monotonic()
        _LAST_BASKET_SIGNATURE=basket_signature
    except Exception:
        LOG.exception("Scanner 5 state persistence failed; pending changes will be retried")

def _launch(args):
    return subprocess.Popen([sys.executable,"-u",str(SCANNER)]+args,cwd=ROOT)


def _stop_process(process,label):
    if process is None or process.poll() is not None:
        return
    LOG.info("Stopping %s process",label)
    process.terminate()
    try:process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def run_session():
    control=TelegramControl()
    heartbeat=RuntimeHeartbeat()
    heartbeat.start()
    previous_sigterm=signal.getsignal(signal.SIGTERM)
    previous_sigint=signal.getsignal(signal.SIGINT)
    def request_shutdown(signum, frame):
        LOG.warning("Received shutdown signal %s; stopping Scanner 5 cleanly",signum)
        control.stop.set()
    signal.signal(signal.SIGTERM,request_shutdown)
    signal.signal(signal.SIGINT,request_shutdown)
    control.start()
    heartbeat.update(status="running" if control.enabled else "disabled_by_control")
    deadline=time.monotonic()+SESSION_MINUTES*60
    scan_process=None
    manual_processes={}
    manual_pending=set()
    recommendation_process=None
    live_status_process=None
    daily_process=None
    daily_process_day=None
    daily_retry_after=0.0
    scan_retry_after=0.0
    try:
        while time.monotonic()<deadline and not control.stop.is_set():
            if control.state_dirty.is_set():
                control.state_dirty.clear()
                persist_runtime_state(force=True)

            if control.manual.is_set():
                control.manual.clear()
                while True:
                    try:
                        manual_pending.add(int(control.manual_requests.get_nowait()))
                    except queue.Empty:
                        break
            for requested_engine in sorted(tuple(manual_pending)):
                active=manual_processes.get(requested_engine)
                if active is None or active.poll() is not None:
                    manual_processes[requested_engine]=_launch(
                        ["--manual-report","--manual-engine",str(requested_engine)]
                    )
                    manual_pending.discard(requested_engine)
                    LOG.info("Independent manual report for motor %s started",requested_engine)

            if control.live_status.is_set():
                control.live_status.clear()
                if live_status_process is None or live_status_process.poll() is not None:
                    live_status_process=_launch(["--live-status-report"])
                    LOG.info("Independent live status report for both engines started")
                else:
                    LOG.info("Independent live status report is already running")

            if control.recommendations.is_set():
                control.recommendations.clear()
                if recommendation_process is None or recommendation_process.poll() is not None:
                    recommendation_process=_launch(["--recommended-report"])
                    LOG.info("Independent manual recommendation history report started")
                else:
                    LOG.info("Manual recommendation history report is already running")

            if recommendation_process is not None and recommendation_process.poll() is not None:
                code=recommendation_process.returncode
                LOG.info("Manual recommendation history report finished with exit code %s",code)
                persist_runtime_state(force=True)
                recommendation_process=None

            now=datetime.now(TEHRAN)
            today=now.date().isoformat()
            if daily_process is None and time.monotonic()>=daily_retry_after and due_daily(now):
                daily_process_day=today
                daily_process=_launch(["--daily-report"])
                LOG.info("Separate 23:50 Tehran aggregate reports for both engines started for %s",today)

            for completed_engine,process in list(manual_processes.items()):
                if process.poll() is not None:
                    LOG.info("Manual report for motor %s finished with exit code %s",
                             completed_engine,process.returncode)
                    persist_runtime_state(force=True)
                    manual_processes.pop(completed_engine,None)

            if daily_process is not None and daily_process.poll() is not None:
                code=daily_process.returncode
                LOG.info("23:50 two-engine daily aggregate finished with exit code %s",code)
                if code==0:
                    mark_daily(daily_process_day)
                    persist_runtime_state(force=True)
                    daily_retry_after=0.0
                else:
                    daily_retry_after=time.monotonic()+60
                    LOG.error("Daily report failed; retrying in 60 seconds")
                daily_process=None
                daily_process_day=None

            if control.enabled and scan_process is None and time.monotonic()>=scan_retry_after:
                args=["--status-report"] if control.status.is_set() else []
                if args:control.status.clear()
                scan_process=_launch(args)
                heartbeat.update(status="running",scan_process="running",scan_pid=scan_process.pid,
                                 scan_started_epoch=int(time.time()),scan_mode="status" if args else "automatic")
                LOG.info("Market scan cycle started%s", " with status report" if args else "")
            elif not control.enabled and scan_process is not None:
                _stop_process(scan_process,"market scan")
                scan_process=None
                heartbeat.update(status="disabled_by_control",scan_process="stopped",scan_pid=None)
                persist_runtime_state(force=True)

            if scan_process is not None and scan_process.poll() is not None:
                code=scan_process.returncode
                LOG.info("Market scan cycle finished with exit code %s",code)
                scan_process=None
                heartbeat.update(scan_process="idle",scan_pid=None,last_cycle_exit=code,
                                 last_cycle_finished_epoch=int(time.time()))
                if code!=0:
                    control.status.set()
                    scan_retry_after=time.monotonic()+30
                    LOG.error("Scan cycle failed; retrying with a status report in 30 seconds")
                else:
                    scan_retry_after=time.monotonic()+SCAN_INTERVAL_SECONDS
                persist_runtime_state(force=False)

            time.sleep(1)

        return 0
    finally:
        _stop_process(scan_process,"market scan")
        for completed_engine,process in list(manual_processes.items()):
            _stop_process(process,f"manual report engine {completed_engine}")
        _stop_process(daily_process,"daily report")
        _stop_process(recommendation_process,"manual recommendation history report")
        _stop_process(live_status_process,"independent live status report")
        control.stop.set()
        if control.thread:
            control.thread.join(timeout=3)
        control.callback_pool.shutdown(wait=False,cancel_futures=True)
        persist_runtime_state(force=True)
        heartbeat.update(status="session_ended",scan_process="stopped",scan_pid=None)
        heartbeat.close()
        signal.signal(signal.SIGTERM,previous_sigterm)
        signal.signal(signal.SIGINT,previous_sigint)


if __name__=="__main__":
    logging.basicConfig(level=os.getenv("LOG_LEVEL","INFO"),
        format="%(asctime)s %(levelname)s %(message)s")
    raise SystemExit(run_session())
