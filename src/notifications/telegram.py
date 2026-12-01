import requests


import requests


class TelegramNotifier:
    def __init__(self, bot_token, chat_id, session=None):
        if not bot_token or not chat_id:
            raise ValueError("Telegram bot token and chat ID are required")
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.session = session or requests.Session()

    def send(self, message):
        try:
            response = self.session.post(
                f"https://api.telegram.org/bot{self.bot_token}/sendMessage",
                json={"chat_id": self.chat_id, "text": message},
                timeout=20,
            )
            response.raise_for_status()
        except requests.RequestException as error:
            status = getattr(getattr(error, "response", None), "status_code", None)
            detail = f"HTTP {status}" if status is not None else type(error).__name__
            raise RuntimeError(f"Telegram delivery failed ({detail})") from None
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            description = payload.get("description", "Telegram returned an invalid success response") if isinstance(payload, dict) else "Telegram returned an invalid response"
            raise RuntimeError(f"Telegram rejected the message: {description}")
        return payload