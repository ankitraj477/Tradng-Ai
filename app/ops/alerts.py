import json
import os
import time
import urllib.request
from datetime import datetime, timezone


class AlertSink:
    def send(self, alert):
        raise NotImplementedError


class MemoryAlertSink(AlertSink):
    """In-memory alert sink for test verification and dashboard diagnostics."""
    def __init__(self):
        self.alerts = []

    def send(self, alert):
        self.alerts.append(alert)


class WebhookAlertSink(AlertSink):
    """Dispatches alerts to an out-of-band HTTP JSON webhook (Slack/Discord/custom)."""
    def __init__(self, webhook_url, timeout=3.0):
        self.webhook_url = str(webhook_url).strip()
        self.timeout = float(timeout)

    def send(self, alert):
        if not self.webhook_url:
            return
        payload = {
            "text": f"[{alert['level']}] {alert['category']}: {alert['message']}",
            **alert,
        }
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.webhook_url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout):
            pass


class TelegramAlertSink(AlertSink):
    """Dispatches critical alerts via Telegram Bot API."""
    def __init__(self, bot_token, chat_id, timeout=3.0):
        self.bot_token = str(bot_token).strip()
        self.chat_id = str(chat_id).strip()
        self.timeout = float(timeout)

    def send(self, alert):
        if not (self.bot_token and self.chat_id):
            return
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": f"[{alert['level']}] {alert['category']}\n{alert['message']}",
        }
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout):
            pass


def build_alert_manager(cfg=None):
    """Construct an AlertManager wired with MemoryAlertSink and configured out-of-band sinks."""
    cfg = cfg or {}
    alerts_cfg = cfg.get("alerts") or {}
    throttle_sec = int(alerts_cfg.get("throttle_seconds", 900))
    sinks = [MemoryAlertSink()]

    webhook_url = alerts_cfg.get("webhook_url") or os.getenv("TRADING_AI_ALERT_WEBHOOK_URL", "")
    if webhook_url:
        sinks.append(WebhookAlertSink(webhook_url))

    tg_token = alerts_cfg.get("telegram_bot_token") or os.getenv("TRADING_AI_TELEGRAM_BOT_TOKEN", "")
    tg_chat = alerts_cfg.get("telegram_chat_id") or os.getenv("TRADING_AI_TELEGRAM_CHAT_ID", "")
    if tg_token and tg_chat:
        sinks.append(TelegramAlertSink(tg_token, tg_chat))

    return AlertManager(sinks=sinks, throttle_seconds=throttle_sec)


class AlertManager:
    """
    Central operational alert manager.
    Dispatches alerts on data outages, kill switch triggers, and drawdown breaches.
    Enforces alert throttling to prevent notification storms.
    """
    def __init__(self, sinks=None, throttle_seconds=900):
        self.sinks = list(sinks or [MemoryAlertSink()])
        self.throttle_sec = int(throttle_seconds)
        self._last_sent = {}

    def emit(self, level, category, message, details=None):
        now = time.time()
        key = f"{level}:{category}"
        if now - self._last_sent.get(key, 0) < self.throttle_sec:
            return False  # Throttled

        self._last_sent[key] = now
        alert = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": level.upper(),  # INFO, WARN, CRITICAL
            "category": category.upper(),  # DATA_OUTAGE, KILL_SWITCH, DRAWDOWN
            "message": message,
            "details": details or {}
        }

        for s in self.sinks:
            try:
                s.send(alert)
            except Exception:
                pass
        return True

    def get_alerts(self):
        for s in self.sinks:
            if isinstance(s, MemoryAlertSink):
                return s.alerts
        return []
