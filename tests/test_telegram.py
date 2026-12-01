import requests
import pytest

from src.notifications.telegram import TelegramNotifier


class FakeResponse:
    def raise_for_status(self):
        pass

    def json(self):
        return {"ok": True}


class FakeSession:
    def post(self, url, **kwargs):
        self.url = url
        self.kwargs = kwargs
        return FakeResponse()


def test_telegram_notifier_sends_message():
    session = FakeSession()
    result = TelegramNotifier("token", "chat", session).send("hello")

    assert result["ok"] is True
    assert session.url.endswith("/sendMessage")
    assert session.kwargs["json"] == {"chat_id": "chat", "text": "hello"}


class RejectedResponse(FakeResponse):
    def json(self):
        return {"ok": False, "description": "chat not found"}


class RejectedSession(FakeSession):
    def post(self, url, **kwargs):
        return RejectedResponse()


def test_telegram_notifier_raises_when_api_rejects_message():
    with pytest.raises(RuntimeError, match="chat not found"):
        TelegramNotifier("token", "chat", RejectedSession()).send("hello")


class FailedResponse(FakeResponse):
    def raise_for_status(self):
        raise requests.HTTPError("403 for url https://api.telegram.org/botsecret/sendMessage")


class FailedSession(FakeSession):
    def post(self, url, **kwargs):
        return FailedResponse()


def test_telegram_transport_errors_do_not_expose_bot_token():
    with pytest.raises(RuntimeError, match="HTTPError") as error:
        TelegramNotifier("secret", "chat", FailedSession()).send("hello")

    assert "secret" not in str(error.value)