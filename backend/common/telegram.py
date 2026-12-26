"""Send operational messages to the Telegram chat chosen in the application settings."""

import logging

import requests

from backend.common import app_settings
from backend.common.data_providers import require
from backend.common.redaction import redact_sensitive_text

log = logging.getLogger(__name__)


def send(root, message):
    """Send one message to the home_all chat; True when Telegram accepted it."""
    try:
        config = app_settings.environment(root)
        token = config.get("TELEGRAM_BOT_TOKEN")
        chat_id = config.get("TELEGRAM_HOME_ALL_CHAT_ID")
        if not token or not chat_id:
            log.warning(
                "Alert unavailable: Telegram bot token or home_all chat is not configured"
            )
            return False
        require("telegram")
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": redact_sensitive_text(message, (token,))},
            timeout=5,
            allow_redirects=False,
        )
        result = response.json() if response.status_code == 200 else {}
        if not isinstance(result, dict) or result.get("ok") is not True:
            log.warning(
                "Telegram rejected the alert (HTTP %s)",
                response.status_code,
            )
            return False
        return True
    except (OSError, ValueError) as error:
        # Request exceptions can include the bot token in the URL.
        log.warning("Could not send the alert (%s)", type(error).__name__)
        return False
